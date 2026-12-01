"""Comparison report: statistics, small-cell suppression, sources and the CLI (ADR-0016)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from knowledge_base.memory import InMemoryKB
from services.risk_model import compare, synthetic
from services.risk_model.cli import main
from services.risk_model.compare import ComparisonDataError, Record, Source, auroc, build, read_outcomes, render
from services.rule_engine.policy import load_policy
from tests.unit.test_risk_model import hand_model, save

SRC = Source(kind="test", model_id="m@1#abc")


def recs(spec: list[tuple[float, str, bool, int]], times: int = 1) -> list[Record]:
    return [Record(p, b, w, y) for p, b, w, y in spec] * times


def test_auroc_handles_ties_and_one_class() -> None:
    assert auroc([0.1, 0.2, 0.3, 0.4], [0, 0, 1, 1]) == 1.0
    assert auroc([0.4, 0.3, 0.2, 0.1], [0, 0, 1, 1]) == 0.0
    assert auroc([0.5, 0.5, 0.5, 0.5], [0, 1, 0, 1]) == 0.5
    assert auroc([0.1, 0.2], [1, 1]) is None


def test_wilson_interval_contains_the_rate() -> None:
    lo, hi = compare.wilson(30, 100)
    assert 0.2 < lo < 0.3 < hi < 0.4
    assert compare.wilson(0, 10)[0] == 0.0


def test_report_counts_bands_alerts_and_agreement() -> None:
    records = recs([(0.05, "low", False, 0), (0.05, "low", True, 0), (0.2, "medium", False, 1),
                    (0.6, "high", True, 1), (0.6, "high", False, 1), (0.6, "high", True, 0)], times=10)
    r = build(records, SRC)
    assert r["cases"] == 60 and r["with_outcome"] == 30
    bands = {b["band"]: b for b in r["bands"]}
    assert bands["high"]["cases"] == 30 and bands["high"]["outcome_rate"]["value"] == pytest.approx(2 / 3, abs=1e-4)
    assert bands["low"]["outcome_rate"]["value"] == 0.0
    alerts = {a["name"]: a for a in r["alerts"]}
    rules = alerts["rules: major-or-worse finding"]
    assert rules["alerts"] == 30 and rules["sensitivity"]["value"] == pytest.approx(1 / 3, abs=1e-4)
    assert alerts["model: high band"]["ppv"]["value"] == pytest.approx(2 / 3, abs=1e-4)
    assert alerts["model: same number of alerts as the rules"]["alerts"] == 30
    cells = {(g["rules"], g["model"]): g for g in r["agreement"]}
    assert cells[("silent", "high")]["cases"] == 10 and cells[("silent", "high")]["outcome_rate"]["value"] == 1.0
    assert r["model"]["auroc"] is not None and len(r["model"]["calibration"]) == 10
    assert "Few cases" in r["warnings"][0]
    assert "Outcome rate per risk band" in render(r)


def test_small_cells_are_suppressed() -> None:
    records = recs([(0.05, "low", False, 0)], times=20) + recs([(0.6, "high", True, 1)], times=3)
    r = build(records, SRC)
    high = next(b for b in r["bands"] if b["band"] == "high")
    assert high["cases"] == "<5" and high["outcome_rate"] is None
    assert r["with_outcome"] == "<5"
    assert next(b for b in r["bands"] if b["band"] == "medium")["cases"] == 0  # zero reveals nobody
    text = json.dumps(r)
    assert '"cases": 3' not in text and '"alerts": 3' not in text
    with pytest.raises(ComparisonDataError):
        build([], SRC)


def test_warnings_for_synthetic_training_data_and_unmatched() -> None:
    src = Source(kind="t", model_id="m", synthetic=True, training_data=True, shadow_without_outcome=12,
                 outcomes_without_shadow=2)
    w = build(recs([(0.5, "high", True, 1), (0.1, "low", False, 0)], times=200), src)["warnings"]
    assert any("SYNTHETIC" in x for x in w) and any("trained on" in x for x in w)
    assert any("12 scored checks" in x for x in w) and any("<5 outcomes" in x for x in w)
    assert not any("Few cases" in x for x in w)


def test_read_outcomes_validates(tmp_path: Path) -> None:
    run = uuid.uuid4()
    good = tmp_path / "o.jsonl"
    good.write_text(f'{{"check_run_id": "{run}", "outcome": 1}}\n\n{{"check_run_id": "{run}", "outcome": 1}}\n')
    assert read_outcomes(good) == {run: 1}
    for bad in (f'{{"check_run_id": "{run}", "outcome": true}}', '{"check_run_id": "nope", "outcome": 0}',
                f'{{"check_run_id": "{run}", "outcome": 1}}\n{{"check_run_id": "{run}", "outcome": 0}}'):
        (tmp_path / "b.jsonl").write_text(bad)
        with pytest.raises(ComparisonDataError):
            read_outcomes(tmp_path / "b.jsonl")


def test_from_cases_runs_rules_and_model(tmp_path: Path, kb: InMemoryKB) -> None:
    data = tmp_path / "cases.jsonl"
    synthetic.write(kb, data, 60, 5)
    model = hand_model(rule_major_or_worse=1.5, n_medicines=0.3)
    records, src = compare.from_cases(data, model, kb, load_policy())
    assert len(records) == 60 and src.synthetic and not src.training_data
    assert any(r.rule_warned for r in records) and {r.band for r in records} <= set(compare.BANDS)


def test_cli_compare_from_cases(tmp_path: Path, kb: InMemoryKB, capsys: pytest.CaptureFixture[str]) -> None:
    data, out = tmp_path / "cases.jsonl", tmp_path / "report.json"
    synthetic.write(kb, data, 80, 3)
    model = save(hand_model(age_80_plus=1.0, rule_findings=0.5), tmp_path / "m.json")
    assert main(["compare", "--model", str(model), "--data", str(data), "--json-out", str(out)]) == 0
    assert "Comparison report" in capsys.readouterr().out
    (report,) = json.loads(out.read_text())
    assert report["report"] == "som-risk comparison/1" and report["cases"] == 80
    assert main(["compare", "--data", str(data)]) == 2  # needs --model
    assert main(["compare", "--from-db", "--tenant", "t"]) == 2  # needs --outcomes
    (tmp_path / "bad.jsonl").write_text("{}\n")
    assert main(["compare", "--model", str(model), "--data", str(tmp_path / "bad.jsonl")]) == 2
