"""Validation-study export: nothing identifying leaves; metrics are computed as defined."""

from __future__ import annotations

import csv
import datetime as dt
import json
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from knowledge_base.memory import InMemoryKB
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import (
    ActivityLabel,
    Allergy,
    AllergyHistory,
    Condition,
    DoseInstruction,
    EngineInput,
    MedicationEntry,
    Observation,
    PatientContext,
    Sex,
    Timing,
)
from services.rule_engine.policy import load_policy
from services.validation import cli
from services.validation.study import (
    CohortTooSmallError,
    FindingRecord,
    RunRecord,
    deidentify,
    review_rows,
    score,
    study_id,
)

CANARY = "ZZCANARYZZ"
AS_OF = dt.datetime(2026, 3, 14, 10, 30, tzinfo=dt.UTC)


def _run(kb: InMemoryKB, i: int, *, age: int = 72, day: int = 0) -> tuple[RunRecord, list[FindingRecord]]:
    norm = Normaliser(kb)
    meds = []
    for j, text in enumerate(("Synfarin 5", "Synbrufen 400")):
        r = norm.resolve(text=text)
        meds.append(MedicationEntry(
            entry_id=f"MedicationRequest/{CANARY}-{i}-{j}", display=f"{text} {CANARY} take with food",
            activity=ActivityLabel.CONFIRMED_ACTIVE, resolution=r.status, product_id=r.product_id,
            components=r.components,
            dosage=DoseInstruction(dose=Quantity(value=D(1), unit="{tablet}"), timing=Timing(frequency=2, period=D(1))),
        ))
    as_of = AS_OF + dt.timedelta(days=day)
    patient = PatientContext(
        age_years=D(age), sex=Sex.FEMALE, allergy_history=AllergyHistory.AVAILABLE,
        allergies=(Allergy(record_id=f"AllergyIntolerance/{CANARY}", ingredient_id="ing.ibuprofen",
                           display=f"rash after {CANARY}"),),
        conditions=(Condition(system="http://hl7.org/fhir/sid/icd-10", code="K25"),),
        observations=(Observation(code="2160-0", value=Quantity(value=D("1.9"), unit="mg/dL"),
                                  effective=as_of - dt.timedelta(days=3)),),
    )
    inp = EngineInput(as_of=as_of, medications=tuple(meds), patient=patient)
    res = evaluate(inp, kb, load_policy())
    result = {"may_state_no_problems": res.may_state_no_problems,
              "checks": [{"code": c.code.value, "status": c.status.value} for c in res.checks]}
    run = RunRecord(
        id=f"run-{i}-{day}", patient_ref=f"Patient/{CANARY}-{i}", started_at=as_of, status="incomplete",
        engine_version=res.engine_version, kb_version="0.1.0-synthetic", policy_version=res.policy_version,
        input_snapshot=inp.model_dump(mode="json"), result=result,
    )
    findings = [
        FindingRecord(finding_key=f.id, payload=f.model_dump(mode="json"), tier="interruptive",
                      final_severity=f.severity.value, actions=(("override", "benefit-outweighs-risk"),))
        for f in res.findings
    ]
    return run, findings


@pytest.fixture
def cohort(kb: InMemoryKB) -> list[tuple[RunRecord, list[FindingRecord]]]:
    runs = [_run(kb, i, age=95 if i == 0 else 60 + i) for i in range(3)]
    runs.append(_run(kb, 1, day=40))  # second check for patient 1
    return runs


def test_nothing_identifying_is_exported(cohort: list[tuple[RunRecord, list[FindingRecord]]]) -> None:
    cases = deidentify("t1", cohort, b"k" * 32, min_patients=3)
    text = json.dumps(cases)
    assert CANARY not in text
    assert "2026-" not in text and "T10:30" not in text  # no calendar dates or times
    assert "take with food" not in text and "rash" not in text
    assert len(cases) == 4 and len({c["patient"] for c in cases}) == 3
    first = cases[0]
    assert first["patient_context"]["labs"][0] == {"loinc": "2160-0", "value": {"value": 1.9, "unit": "mg/dL"},
                                                    "days_before_check": 3}
    assert {m["m"] for m in first["medicines"]} == {"m1", "m2"}
    assert any(f["check"] == "C02" for f in first["findings"])
    assert all(set(f["medicines"]) <= {"m1", "m2"} for c in cases for f in c["findings"])
    assert all(a == {"action": "override", "override_reason": "benefit-outweighs-risk"}
               for c in cases for f in c["findings"] for a in f["actions"])


def test_age_cap_relative_days_and_stable_pseudonyms(cohort: list[tuple[RunRecord, list[FindingRecord]]]) -> None:
    cases = deidentify("t1", cohort, b"k" * 32, min_patients=3)
    assert {c["patient_context"]["age"] for c in cases} >= {"90+"}
    repeat = [c for c in cases if c["patient"] == study_id(b"k" * 32, "t1", f"Patient/{CANARY}-1")]
    assert [c["day"] for c in repeat] == [0, 40] and [c["case"][-2:] for c in repeat] == ["C1", "C2"]
    other_key = deidentify("t1", cohort, b"x" * 32, min_patients=3)
    assert {c["patient"] for c in other_key}.isdisjoint({c["patient"] for c in cases})


def test_small_cohort_refused(cohort: list[tuple[RunRecord, list[FindingRecord]]]) -> None:
    with pytest.raises(CohortTooSmallError):
        deidentify("t1", cohort, b"k" * 32)  # default minimum 20


def test_details_allow_list() -> None:
    run = RunRecord(id="r", patient_ref="Patient/p", started_at=AS_OF, status="complete", engine_version="e",
                    kb_version="k", policy_version="p",
                    input_snapshot={"as_of": AS_OF.isoformat(), "medications": [{"entry_id": "x"}], "patient": {}},
                    result={})
    f = FindingRecord(finding_key="f1", tier=None, final_severity=None, payload={
        "check_code": "C05", "kind": "renal", "severity": "major", "medicines": [{"entry_id": "x"}],
        "details": {"egfr": 23.5, "metric": "egfr", "note": "KB note", "rationale": "x", "who": "Dr Asha Rao",
                    "flag": True, "nan": float("nan")},
    })
    (case,) = deidentify("t", [(run, [f])], b"k", min_patients=1)
    assert case["findings"][0]["details"] == {"egfr": 23.5, "metric": "egfr"}
    assert case["findings"][0]["medicines"] == ["m1"]


def test_score_definitions() -> None:
    review = [
        {"case": "c1", "finding": "a", "check": "C02", "reviewer_a": "TP", "reviewer_b": "tp", "adjudicated": "", "minutes_a": "2", "minutes_b": "4"},
        {"case": "c1", "finding": "b", "check": "C02", "reviewer_a": "TP", "reviewer_b": "FP", "adjudicated": "FP", "minutes_a": "1", "minutes_b": ""},
        {"case": "c2", "finding": "c", "check": "C05", "reviewer_a": "FP", "reviewer_b": "FP", "adjudicated": "", "minutes_a": "", "minutes_b": "3"},
        {"case": "c2", "finding": "d", "check": "C05", "reviewer_a": "TP", "reviewer_b": "FP", "adjudicated": "", "minutes_a": "", "minutes_b": ""},
    ]
    missed = [
        {"case": "c2", "reviewer": "a", "check": "C04", "severity": "major", "ingredients": "ing.b, ing.a", "note": ""},
        {"case": "c2", "reviewer": "b", "check": "C04", "severity": "major", "ingredients": "ing.a,ing.b", "note": ""},
        {"case": "c1", "reviewer": "a", "check": "C07", "severity": "moderate", "ingredients": "ing.c", "note": ""},
    ]
    m = score(review, missed, patients=2, cases=2)
    assert (m.true_positives, m.false_positives, m.unadjudicated) == (1, 2, 1)
    assert (m.missed, m.missed_major) == (2, 1)  # the duplicate across reviewers counts once
    assert m.ppv == round(1 / 3, 3) and m.sensitivity == round(1 / 3, 3)
    assert m.false_alerts_per_patient == 1.0
    assert m.median_review_minutes == 2.5
    assert m.kappa is not None and -1 <= m.kappa <= 1
    assert m.per_check["C04"]["missed"] == 1


def test_review_sheet_and_score_cli(tmp_path: Path, cohort: list[tuple[RunRecord, list[FindingRecord]]]) -> None:
    cases = deidentify("t1", cohort, b"k" * 32, min_patients=3)
    rows = review_rows(cases)
    assert rows and all(r["reviewer_a"] == "" for r in rows)
    for r in rows:
        r.update(reviewer_a="TP", reviewer_b="TP", minutes_a="1")
    with (tmp_path / "review.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (tmp_path / "missed.csv").write_text("case,reviewer,check,severity,ingredients,note\n", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps({"patients": 3, "cases": 4}), encoding="utf-8")
    assert cli.main(["score", "--out", str(tmp_path)]) == 0
    metrics: dict[str, Any] = json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["ppv"] == 1.0 and metrics["false_positives"] == 0 and metrics["kappa"] == 1.0
