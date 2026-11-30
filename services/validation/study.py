"""De-identified export of check runs for a dual-clinician reference review, and its scoring.

Specification §QUALITY: "export de-identified check runs + findings for a dual-clinician
reference review (sensitivity, PPV, false alerts per patient, missed major problems, review time)".

De-identification is **allow-list** based: every exported field is built explicitly from coded
or numeric data. Nothing is copied through wholesale, so free text (medicine display strings,
finding summaries, override comments, allergy descriptions), record ids, clinician ids and
absolute dates cannot leak through a new field.

* Patients → ``SP-…`` study ids: HMAC-SHA256 under a per-export key that is generated, used and
  discarded (not linkable back unless the operator keeps ``--key-file``).
* Times → days relative to the check (``days_before_check``); checks per patient are ordered
  by ``day`` since that patient's first exported check. No calendar dates.
* Age → whole years, capped at 90 (``"90+"``). Sex, pregnancy and lactation kept (clinically needed).
* Medicines → KB ingredient ids, strengths, dose, frequency, route, evidence label. Record ids
  become ``m1…``. Conditions → codes. Labs → LOINC, value, unit, age of result in days.
* Findings → check code, kind, severities, tier, ingredients, medicine indices, rule and source
  references, and only those ``details`` values that are numbers or short codes.
* Clinician actions → action and coded override reason only (no comment, no user).
* A minimum cohort size is enforced (default 20 patients).

TODO(privacy-review): the de-identification standard (and any ethics-committee requirements)
must be confirmed for the study before data leaves the hospital.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

AGE_CAP = 90
_CODE = re.compile(r"^[A-Za-z0-9._:/|\-]{1,64}$")
#: Free-text-bearing detail keys never exported, even if their value looks like a code.
_DETAIL_DENY = frozenset({"note", "rationale", "display", "text", "summary", "comment", "management"})
#: Detail keys naming patient records or references (e.g. ``allergy_record_id``) are never exported.
_DETAIL_DENY_PARTS = ("record", "ref", "patient", "user", "encounter")
#: A FHIR reference ``Type/id`` (record ids from the patient's chart).
_FHIR_REF = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64}")
MAJOR = frozenset({"major", "contraindicated"})


class CohortTooSmallError(ValueError):
    """Fewer patients than the minimum cohort size: the export is refused."""


@dataclass(frozen=True, slots=True)
class RunRecord:
    """A stored check run, as read from ``app.check_run``."""

    id: str
    patient_ref: str
    started_at: dt.datetime
    status: str
    engine_version: str
    kb_version: str
    policy_version: str
    input_snapshot: Mapping[str, Any]
    result: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class FindingRecord:
    """A stored finding (``app.finding``) with its clinician actions."""

    finding_key: str
    payload: Mapping[str, Any]
    tier: str | None
    final_severity: str | None
    actions: tuple[tuple[str, str | None], ...] = ()  # (action, override_reason_code)


def study_id(key: bytes, tenant_id: str, patient_ref: str) -> str:
    """Pseudonymous study patient id (not reversible without ``key``)."""
    digest = hmac.new(key, f"{tenant_id}\x1f{patient_ref}".encode(), hashlib.sha256).hexdigest()
    return "SP-" + digest[:12]


def _num(v: object) -> float | int | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _qty(q: object) -> dict[str, Any] | None:
    if not isinstance(q, Mapping):
        return None
    value, unit = _num(q.get("value")), q.get("unit")
    if value is None or not isinstance(unit, str) or not _CODE.match(unit):
        return None
    return {"value": value, "unit": unit}


def _code(v: object) -> str | None:
    return v if isinstance(v, str) and _CODE.match(v) and not _FHIR_REF.search(v) else None


def _citation(v: object) -> str:
    """KB rule/source reference with any patient record reference removed."""
    return _FHIR_REF.sub("<record>", str(v or ""))[:200]


def _days_before(as_of: dt.datetime, when: object) -> int | None:
    if not isinstance(when, str):
        return None
    try:
        t = dt.datetime.fromisoformat(when)
    except ValueError:
        return None
    if t.tzinfo is None:
        return None
    return (as_of - t).days


def _age(v: object) -> int | str | None:
    n = _num(v)
    if n is None:
        return None
    return f"{AGE_CAP}+" if n >= AGE_CAP else int(n)


def _medicine(m: Mapping[str, Any], idx: int) -> dict[str, Any]:
    dosage = m.get("dosage") or {}
    timing = dosage.get("timing") or {}
    return {
        "m": f"m{idx}",
        "activity": _code(m.get("activity")),
        "resolution": _code(m.get("resolution")),
        "route": _code(m.get("route")),
        "ingredients": [
            {"ingredient_id": _code(c.get("ingredient_id")), "strength": _qty(c.get("strength"))}
            for c in m.get("components", ())
            if isinstance(c, Mapping)
        ],
        "dose": _qty(dosage.get("dose")),
        "frequency": _num(timing.get("frequency")),
        "period": _num(timing.get("period")),
        "period_unit": _code(timing.get("period_unit")),
        "as_needed": bool(dosage.get("as_needed", False)),
    }


def _patient(p: Mapping[str, Any], as_of: dt.datetime) -> dict[str, Any]:
    return {
        "age": _age(p.get("age_years")),
        "sex": _code(p.get("sex")),
        "pregnant": p.get("pregnant") if isinstance(p.get("pregnant"), bool) else None,
        "lactating": p.get("lactating") if isinstance(p.get("lactating"), bool) else None,
        "history_available": bool(p.get("history_available", True)),
        "labs_available": bool(p.get("labs_available", True)),
        "conditions_available": bool(p.get("conditions_available", True)),
        "allergy_history": _code(p.get("allergy_history")),
        "allergies": [
            {
                "ingredient_id": _code(a.get("ingredient_id")),
                "allergy_class_code": _code(a.get("allergy_class_code")),
                "verification": _code(a.get("verification")),
                "criticality": _code(a.get("criticality")),
                "clinical_status": _code(a.get("clinical_status")),
            }
            for a in p.get("allergies", ())
            if isinstance(a, Mapping)
        ],
        "conditions": [
            {"system": _code(c.get("system")), "code": _code(c.get("code")), "status": _code(c.get("clinical_status"))}
            for c in p.get("conditions", ())
            if isinstance(c, Mapping)
        ],
        "labs": [
            {
                "loinc": _code(o.get("code")),
                "value": _qty(o.get("value")),
                "days_before_check": _days_before(as_of, o.get("effective")),
            }
            for o in p.get("observations", ())
            if isinstance(o, Mapping)
        ],
    }


def _details(d: object) -> dict[str, Any]:
    if not isinstance(d, Mapping):
        return {}
    out: dict[str, Any] = {}
    for k, v in d.items():
        if not isinstance(k, str) or k.lower() in _DETAIL_DENY or any(x in k.lower() for x in _DETAIL_DENY_PARTS):
            continue
        n = _num(v) if not isinstance(v, str) else None
        if n is not None:
            out[k] = n
        elif _code(v) is not None:
            out[k] = v
    return out


def _finding(f: FindingRecord, med_index: Mapping[str, str]) -> dict[str, Any]:
    p = f.payload
    return {
        "finding": hashlib.sha256(f.finding_key.encode()).hexdigest()[:12],
        "check": _code(p.get("check_code")),
        "kind": _code(p.get("kind")),
        "severity": _code(p.get("severity")),
        "final_severity": _code(f.final_severity),
        "tier": _code(f.tier),
        "ingredients": [i for i in (_code(x) for x in p.get("ingredient_ids", ())) if i],
        "medicines": [
            med_index[str(m.get("entry_id"))]
            for m in p.get("medicines", ())
            if isinstance(m, Mapping) and str(m.get("entry_id")) in med_index
        ],
        # Rule and source references are KB citations, but some embed a record reference (C03): scrubbed.
        "rule_ref": _citation(p.get("rule_ref")),
        "source_ref": _citation(p.get("source_ref")),
        "details": _details(p.get("details")),
        "actions": [{"action": _code(a), "override_reason": _code(r)} for a, r in f.actions],
    }


def deidentify(
    tenant_id: str,
    runs: Sequence[tuple[RunRecord, Sequence[FindingRecord]]],
    key: bytes,
    *,
    min_patients: int = 20,
) -> list[dict[str, Any]]:
    """Cases for review, one per check run, in study order (by patient, then day).

    Raises:
        CohortTooSmallError: fewer than ``min_patients`` distinct patients.
    """
    by_patient: dict[str, list[tuple[RunRecord, Sequence[FindingRecord]]]] = defaultdict(list)
    for run, findings in runs:
        by_patient[study_id(key, tenant_id, run.patient_ref)].append((run, findings))
    if len(by_patient) < min_patients:
        raise CohortTooSmallError(f"{len(by_patient)} patients < minimum cohort {min_patients}")
    cases: list[dict[str, Any]] = []
    for sp in sorted(by_patient):
        items = sorted(by_patient[sp], key=lambda rf: rf[0].started_at)
        first = items[0][0].started_at
        for seq, (run, findings) in enumerate(items, start=1):
            snap = run.input_snapshot
            as_of = dt.datetime.fromisoformat(str(snap.get("as_of"))) if snap.get("as_of") else run.started_at
            meds = [m for m in snap.get("medications", ()) if isinstance(m, Mapping)]
            med_index = {str(m.get("entry_id")): f"m{i}" for i, m in enumerate(meds, start=1)}
            checks = run.result.get("checks", ())
            cases.append(
                {
                    "case": f"{sp}-C{seq}",
                    "patient": sp,
                    "day": (run.started_at - first).days,
                    "versions": {"engine": run.engine_version, "kb": run.kb_version, "policy": run.policy_version},
                    "status": _code(run.status),
                    "may_state_no_problems": bool(run.result.get("may_state_no_problems", False)),
                    "checks": [
                        {"check": _code(c.get("code")), "status": _code(c.get("status"))}
                        for c in checks
                        if isinstance(c, Mapping)
                    ],
                    "patient_context": _patient(snap.get("patient") or {}, as_of),
                    "medicines": [_medicine(m, i) for i, m in enumerate(meds, start=1)],
                    "findings": [_finding(f, med_index) for f in findings],
                }
            )
    return cases


# --------------------------------------------------------------------------- scoring

REVIEW_COLUMNS = (
    "case", "finding", "check", "severity", "reviewer_a", "reviewer_b", "adjudicated", "minutes_a", "minutes_b",
)
MISSED_COLUMNS = ("case", "reviewer", "check", "severity", "ingredients", "note")
VERDICTS = frozenset({"TP", "FP"})


def review_rows(cases: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Blank review sheet: one row per finding (reviewers fill TP/FP and minutes)."""
    blank = dict.fromkeys(REVIEW_COLUMNS, "")
    return [
        blank | {"case": c["case"], "finding": f["finding"], "check": f["check"] or "", "severity": f["severity"] or ""}
        for c in cases
        for f in c["findings"]
    ]


@dataclass(frozen=True, slots=True)
class StudyMetrics:
    """Reference-review outcomes (definitions in ``score``)."""

    patients: int
    cases: int
    findings: int
    true_positives: int
    false_positives: int
    missed: int
    missed_major: int
    ppv: float | None
    sensitivity: float | None
    false_alerts_per_patient: float | None
    kappa: float | None
    median_review_minutes: float | None
    unadjudicated: int
    per_check: dict[str, dict[str, int]] = field(default_factory=dict)


def _kappa(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Cohen's kappa for two reviewers' TP/FP labels."""
    n = len(pairs)
    if n == 0:
        return None
    agree = sum(a == b for a, b in pairs) / n
    pa = sum(a == "TP" for a, _ in pairs) / n
    pb = sum(b == "TP" for _, b in pairs) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if expected == 1 else round((agree - expected) / (1 - expected), 3)


def score(
    review: Iterable[Mapping[str, str]], missed: Iterable[Mapping[str, str]], *, patients: int, cases: int
) -> StudyMetrics:
    """Compute study metrics from completed review sheets.

    * A finding's truth is ``adjudicated`` if filled, else the reviewers' common verdict; findings
      where reviewers disagree and no adjudication exists are counted as ``unadjudicated`` and excluded.
    * Missed problems are rows in the missed sheet, de-duplicated per (case, check, ingredients)
      across reviewers (both reviewers listing the same problem counts once).
    * PPV = TP / (TP + FP); sensitivity = TP / (TP + missed); false alerts per patient = FP / patients.
    """
    tp = fp = unadjudicated = 0
    pairs: list[tuple[str, str]] = []
    minutes: list[float] = []
    per_check: dict[str, dict[str, int]] = defaultdict(lambda: {"TP": 0, "FP": 0, "missed": 0})
    n_findings = 0
    for r in review:
        n_findings += 1
        a, b, adj = (r.get(k, "").strip().upper() for k in ("reviewer_a", "reviewer_b", "adjudicated"))
        if a in VERDICTS and b in VERDICTS:
            pairs.append((a, b))
        for k in ("minutes_a", "minutes_b"):
            v = _num(r.get(k) or None)
            if v is not None:
                minutes.append(float(v))
        truth = adj if adj in VERDICTS else (a if a == b and a in VERDICTS else "")
        if not truth:
            unadjudicated += 1
            continue
        per_check[r.get("check", "")][truth] += 1
        if truth == "TP":
            tp += 1
        else:
            fp += 1
    seen: set[tuple[str, str, str]] = set()
    n_missed = n_major = 0
    for m in missed:
        ingredients = ",".join(sorted(x.strip() for x in m.get("ingredients", "").split(",")))
        key = (m.get("case", ""), m.get("check", ""), ingredients)
        if key in seen:
            continue
        seen.add(key)
        n_missed += 1
        per_check[m.get("check", "")]["missed"] += 1
        if m.get("severity", "").strip().lower() in MAJOR:
            n_major += 1
    minutes.sort()
    median = None
    if minutes:
        mid = len(minutes) // 2
        median = minutes[mid] if len(minutes) % 2 else (minutes[mid - 1] + minutes[mid]) / 2
    return StudyMetrics(
        patients=patients,
        cases=cases,
        findings=n_findings,
        true_positives=tp,
        false_positives=fp,
        missed=n_missed,
        missed_major=n_major,
        ppv=round(tp / (tp + fp), 3) if tp + fp else None,
        sensitivity=round(tp / (tp + n_missed), 3) if tp + n_missed else None,
        false_alerts_per_patient=round(fp / patients, 3) if patients else None,
        kappa=_kappa(pairs),
        median_review_minutes=median,
        unadjudicated=unadjudicated,
        per_check=dict(per_check),
    )
