"""Comparison report: does the risk score match what really happened, and how does it compare with
the rule warnings? (ADR-0016)

Two sources of cases:

* **Labelled cases** (``--data``, the same JSON Lines as training): the rule engine and the model run
  on each case now. Use a held-back set the model was not trained on.
* **Saved shadow scores** (``--from-db``) joined with an outcomes file, one line per check run:
  ``{"check_run_id": "<uuid>", "outcome": 0|1}``. This is what the model said at the time, for real
  checks. The hospital links check runs to outcomes inside its own systems; the file holds no patient
  identifiers.

The "rule warning" is a check with at least one finding of major severity or worse. The report has:

* outcome rate per risk band (is "high" really higher?);
* AUROC, Brier score and calibration;
* rules against the model, with the same number of alerts for both (sensitivity, specificity, PPV);
* a 2 x 2 agreement table (rules warned or silent, model high or not), with the outcome rate in each cell.

Pure Python: no ML library needed. To lower the re-identification risk, counts of 1-4 are shown as
"<5" and rates over fewer than 5 cases are left out. TODO(privacy): confirm the small-cell threshold
with the DPO.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from knowledge_base.memory import InMemoryKB
from services.agent_api import persistence
from services.agent_api.db_models import RiskShadowScoreRow
from services.risk_model.features import extract
from services.risk_model.model import RiskModel
from services.risk_model.train import read_cases
from services.rule_engine.engine import evaluate
from services.rule_engine.policy import LoadedPolicy

#: Counts below this are suppressed and rates over fewer cases are left out. TODO(privacy).
MIN_CELL: Final = 5
#: Below these the report still runs, but warns that the numbers are rough.
FEW_CASES: Final = 200
FEW_OUTCOMES: Final = 20
BANDS: Final = ("low", "medium", "high")


class ComparisonDataError(ValueError):
    """The outcomes or cases can't be used for a comparison."""


@dataclass(frozen=True)
class Record:
    """One check: what the model said, whether the rules warned, and what happened."""

    probability: float
    band: str
    rule_warned: bool
    outcome: int
    at: dt.datetime | None = None


@dataclass(frozen=True)
class Source:
    """Where the records came from, for the report header and warnings."""

    kind: str
    model_id: str
    synthetic: bool = False
    training_data: bool = False
    shadow_without_outcome: int = 0
    outcomes_without_shadow: int = 0


# --- sources ---

def from_cases(path: Path, model: RiskModel, kb: InMemoryKB, policy: LoadedPolicy) -> tuple[list[Record], Source]:
    """Run the rule engine and the model over labelled cases."""
    raw = path.read_bytes()
    records: list[Record] = []
    synthetic = model.training.synthetic
    for inp, outcome, synth in read_cases(raw):
        synthetic = synthetic or synth
        features = extract(inp, kb, policy.policy, evaluate(inp, kb, policy))
        s = model.score(features)
        records.append(Record(s.probability, s.band, features["rule_major_or_worse"] > 0, outcome))
    src = Source(kind="labelled cases", model_id=model.model_id, synthetic=synthetic,
                 training_data=hashlib.sha256(raw).hexdigest() == model.training.data_sha256)
    return records, src


def read_outcomes(path: Path) -> dict[uuid.UUID, int]:
    """Read ``{"check_run_id": ..., "outcome": 0|1}`` lines. Conflicting duplicates are refused."""
    out: dict[uuid.UUID, int] = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row: dict[str, Any] = json.loads(line)
            run = uuid.UUID(str(row["check_run_id"]))
            outcome = row["outcome"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ComparisonDataError(f"line {n}: not a valid outcome ({type(exc).__name__})") from exc
        if outcome not in (0, 1) or isinstance(outcome, bool):
            raise ComparisonDataError(f"line {n}: outcome must be 0 or 1")
        if out.setdefault(run, outcome) != outcome:
            raise ComparisonDataError(f"line {n}: check run listed twice with different outcomes")
    return out


async def from_shadow(
    factory: async_sessionmaker[AsyncSession],
    tenant: str,
    outcomes: Mapping[uuid.UUID, int],
    *,
    since: dt.datetime | None = None,
    until: dt.datetime | None = None,
) -> list[tuple[list[Record], Source]]:
    """Saved shadow scores joined with outcomes, one group per model (a new model is a new group)."""
    q = select(RiskShadowScoreRow.check_run_id, RiskShadowScoreRow.model_id, RiskShadowScoreRow.probability,
               RiskShadowScoreRow.band, RiskShadowScoreRow.features, RiskShadowScoreRow.created_at)
    if since is not None:
        q = q.where(RiskShadowScoreRow.created_at >= since)
    if until is not None:
        q = q.where(RiskShadowScoreRow.created_at < until)
    async with factory() as session, session.begin():
        await persistence.set_tenant(session, tenant)
        rows = (await session.execute(q.order_by(RiskShadowScoreRow.created_at))).all()
    groups: dict[str, list[Record]] = {}
    missing: dict[str, int] = {}
    seen: set[uuid.UUID] = set()
    for run, model_id, p, band, features, at in rows:
        seen.add(run)
        if run not in outcomes:
            missing[model_id] = missing.get(model_id, 0) + 1
            continue
        warned = float(features.get("rule_major_or_worse", 0.0)) > 0
        groups.setdefault(model_id, []).append(Record(p, band, warned, outcomes[run], at))
    unscored = sum(1 for run in outcomes if run not in seen)
    return [
        (recs, Source(kind="saved shadow scores", model_id=m, shadow_without_outcome=missing.get(m, 0),
                      outcomes_without_shadow=unscored))
        for m, recs in sorted(groups.items())
    ]


# --- statistics (pure Python) ---

def auroc(scores: Sequence[float], labels: Sequence[int]) -> float | None:
    """Area under the ROC curve (rank method, ties averaged). None if one class is absent."""
    pos = sum(labels)
    neg = len(labels) - pos
    if pos == 0 or neg == 0:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    rank_sum = sum(r for r, y in zip(ranks, labels, strict=True) if y)
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def wilson(k: int, n: int) -> tuple[float, float]:
    """95 % Wilson interval for a proportion."""
    z = 1.959964
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def _count(n: int) -> int | str:
    return "<5" if 0 < n < MIN_CELL else n


def _rate(k: int, n: int) -> dict[str, Any] | None:
    if n < MIN_CELL:
        return None
    lo, hi = wilson(k, n)
    return {"value": round(k / n, 4), "ci95": [round(lo, 4), round(hi, 4)]}


def _alert(name: str, flags: Sequence[bool], labels: Sequence[int]) -> dict[str, Any]:
    tp = sum(1 for f, y in zip(flags, labels, strict=True) if f and y)
    fp = sum(1 for f, y in zip(flags, labels, strict=True) if f and not y)
    pos = sum(labels)
    neg = len(labels) - pos
    return {
        "name": name, "alerts": _count(tp + fp),
        "sensitivity": _rate(tp, pos), "specificity": _rate(neg - fp, neg), "ppv": _rate(tp, tp + fp),
    }


# --- report ---

def build(records: Sequence[Record], source: Source) -> dict[str, Any]:
    """The comparison report as JSON-ready data (small cells already suppressed)."""
    if not records:
        raise ComparisonDataError("no cases with an outcome to compare")
    y = [r.outcome for r in records]
    p = [r.probability for r in records]
    n, pos = len(y), sum(y)
    warned = [r.rule_warned for r in records]
    high = [r.band == "high" for r in records]

    calibration = []
    order = sorted(range(n), key=lambda i: p[i])
    groups = 10 if n >= 10 * MIN_CELL else max(1, n // MIN_CELL)
    for g in range(groups):
        idx = order[g * n // groups:(g + 1) * n // groups]
        if idx:
            calibration.append({
                "cases": _count(len(idx)), "mean_predicted": round(sum(p[i] for i in idx) / len(idx), 4),
                "observed": None if len(idx) < MIN_CELL else round(sum(y[i] for i in idx) / len(idx), 4),
            })

    bands = []
    for b in BANDS:
        sel = [r for r in records if r.band == b]
        k = sum(r.outcome for r in sel)
        bands.append({
            "band": b, "cases": _count(len(sel)), "outcome_rate": _rate(k, len(sel)),
            "rules_warned_share": _rate(sum(r.rule_warned for r in sel), len(sel)),
        })

    alerts = [_alert("rules: major-or-worse finding", warned, y), _alert("model: high band", high, y)]
    k_rules = sum(warned)
    if 0 < k_rules < n:  # the model allowed exactly as many alerts as the rules gave
        top = set(sorted(range(n), key=lambda i: -p[i])[:k_rules])
        alerts.append(_alert("model: same number of alerts as the rules", [i in top for i in range(n)], y))

    agreement = []
    for rw in (True, False):
        for mh in (True, False):
            sel = [r for r in records if r.rule_warned is rw and (r.band == "high") is mh]
            agreement.append({
                "rules": "warned" if rw else "silent", "model": "high" if mh else "not high",
                "cases": _count(len(sel)), "outcome_rate": _rate(sum(r.outcome for r in sel), len(sel)),
            })

    times = [r.at for r in records if r.at is not None]
    a = auroc(p, y)
    return {
        "report": "som-risk comparison/1",
        "source": source.kind,
        "model_id": source.model_id,
        "period": {"from": min(times).isoformat(), "to": max(times).isoformat()} if times else None,
        "cases": _count(n),
        "with_outcome": _count(pos),
        "outcome_rate": _rate(pos, n),
        "model": {
            "auroc": None if a is None else round(a, 4),
            "brier": round(sum((pi - yi) ** 2 for pi, yi in zip(p, y, strict=True)) / n, 4),
            "calibration": calibration,
        },
        "bands": bands,
        "alerts": alerts,
        "agreement": agreement,
        "warnings": _warnings(n, pos, source),
    }


def _warnings(n: int, pos: int, source: Source) -> list[str]:
    w = []
    if source.synthetic:
        w.append("SYNTHETIC DATA: these numbers say nothing about real patients.")
    if source.training_data:
        w.append("These are the cases the model was trained on, so the numbers look better than they are.")
    if n < FEW_CASES or min(pos, n - pos) < FEW_OUTCOMES:
        w.append(f"Few cases ({_count(n)}, {_count(pos)} with the outcome): treat every number as rough.")
    if source.shadow_without_outcome:
        w.append(f"{_count(source.shadow_without_outcome)} scored checks had no outcome and were left out.")
    if source.outcomes_without_shadow:
        w.append(f"{_count(source.outcomes_without_shadow)} outcomes matched no saved score (any model) "
                 "and were left out.")
    return w


def _fmt(rate: dict[str, Any] | None) -> str:
    if rate is None:
        return "n/a"
    lo, hi = rate["ci95"]
    return f"{rate['value']:.1%} ({lo:.0%}-{hi:.0%})"


def render(report: Mapping[str, Any]) -> str:
    """Plain-text report for reviewers. Rates show a 95 % range in brackets."""
    m = report["model"]
    lines: list[str] = [
        f"Comparison report - {report['model_id']} - {report['source']}",
        *(f"!! {w}" for w in report["warnings"]),
        *([f"Period:  {report['period']['from'][:10]} to {report['period']['to'][:10]}"] if report["period"] else []),
        f"Cases:   {report['cases']}, {report['with_outcome']} with the outcome ({_fmt(report['outcome_rate'])})",
        f"Model:   AUROC {m['auroc'] if m['auroc'] is not None else 'n/a'}   Brier {m['brier']}",
        "",
        "Outcome rate per risk band (does 'high' really mean higher?)",
        *(f"  {b['band']:<8} {b['cases']!s:>7} cases   outcome {_fmt(b['outcome_rate']):<20}"
          f" rules warned {_fmt(b['rules_warned_share'])}" for b in report["bands"]),
        "",
        "Rules against the model (sensitivity = share of harmed patients flagged; PPV = share of flags harmed)",
        *(f"  {a['name']:<44} alerts {a['alerts']!s:>6}   sens {_fmt(a['sensitivity']):<20}"
          f" spec {_fmt(a['specificity']):<20} PPV {_fmt(a['ppv'])}" for a in report["alerts"]),
        "",
        "Agreement (outcome rate in each group)",
        *(f"  rules {g['rules']:<7} model {g['model']:<9} {g['cases']!s:>7} cases   outcome {_fmt(g['outcome_rate'])}"
          for g in report["agreement"]),
        "",
        "Calibration (predicted vs observed, by tenth of the score)",
        *(f"  {c['mean_predicted']:.3f} -> {'n/a' if c['observed'] is None else format(c['observed'], '.3f')}"
          f"   ({c['cases']} cases)" for c in m["calibration"]),
    ]
    return "\n".join(lines)


def render_all(reports: Iterable[Mapping[str, Any]]) -> str:
    """Several reports (one per model) separated by a blank line."""
    return "\n\n".join(render(r) for r in reports)
