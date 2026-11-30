"""Unit tests for Phase 6 building blocks not fully exercised by the golden suites."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal as D
from pathlib import Path

import pytest

from knowledge_base.criteria import CRITERIA_SCHEMA_PATH, parse_logic, referenced_ingredients, render_logic_schema
from knowledge_base.domain import ChildPughClass, CriteriaSet, Severity
from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.memory import InMemoryKB
from knowledge_base.registry import KBRegistry
from services.common.errors import KBIntegrityError
from services.context.mapping import pregnancy_status
from services.normalizer.normaliser import Normaliser
from services.rule_engine.checks.c06_hepatic import child_pugh_class, points
from services.rule_engine.engine import evaluate
from services.rule_engine.golden import parse_quantity, parse_timing
from services.rule_engine.inputs import (
    ActivityLabel,
    DoseInstruction,
    EngineInput,
    MedicationEntry,
    PatientContext,
)
from services.rule_engine.policy import load_policy, observation_codes
from services.rule_engine.prioritise import Tier, prioritise
from services.rule_engine.results import CheckCode, CheckStatus

POLICY = load_policy()
AS_OF = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)


def test_logic_validation_and_set_restrictions() -> None:
    ok = parse_logic(CriteriaSet.ACB, {"type": "ingredient_score", "ingredient_id": "i", "score": 2})
    assert referenced_ingredients(ok) == ("i",)
    with pytest.raises(ValueError, match="not allowed"):
        parse_logic(CriteriaSet.ACB, {"type": "qt_category", "ingredient_id": "i", "category": "known_risk"})
    with pytest.raises(ValueError):
        parse_logic(CriteriaSet.ACB, {"type": "ingredient_score", "ingredient_id": "i", "score": 7})
    dup = parse_logic(CriteriaSet.STOPP_V3, {"type": "duplicate_class", "atc_level4": "A02BC"})
    assert referenced_ingredients(dup) == ()
    assert CRITERIA_SCHEMA_PATH.read_text(encoding="utf-8") == render_logic_schema()


def test_bundle_rejects_bad_criteria(bundle_copy: Path) -> None:
    with (bundle_copy / "criteria_rules.yaml").open("a", encoding="utf-8") as fh:
        fh.write('- {id: x1, criteria_set: qt, severity: minor, citation: "SYNTHETIC-x",'
                 ' logic_json: {type: qt_category, ingredient_id: ing.ghost, category: known_risk}}\n')
        fh.write('- {id: x2, criteria_set: aware, severity: minor, citation: "SYNTHETIC-x",'
                 ' logic_json: {type: ingredient_score, ingredient_id: ing.warfarin, score: 1}}\n')
    with pytest.raises(KBIntegrityError) as exc:
        load_bundle_from_directory(bundle_copy)
    text = "\n".join(exc.value.problems)
    assert "x1 references unknown ingredient ing.ghost" in text
    assert "x2 has invalid logic" in text


@pytest.mark.parametrize(("value", "bands", "pts"), [
    (D("1.99"), "bilirubin_bands_mg_dl", 1), (D("2"), "bilirubin_bands_mg_dl", 2), (D("3"), "bilirubin_bands_mg_dl", 2),
    (D("3.01"), "bilirubin_bands_mg_dl", 3), (D("3.6"), "albumin_bands_g_dl", 1), (D("3.5"), "albumin_bands_g_dl", 2),
    (D("2.8"), "albumin_bands_g_dl", 2), (D("2.79"), "albumin_bands_g_dl", 3), (D("1.69"), "inr_bands", 1),
    (D("2.3"), "inr_bands", 2), (D("2.31"), "inr_bands", 3),
])
def test_child_pugh_points(value: D, bands: str, pts: int) -> None:
    assert points(value, getattr(POLICY.policy.hepatic, bands)) == pts


@pytest.mark.parametrize(("score", "cls"), [(5, "A"), (6, "A"), (7, "B"), (9, "B"), (10, "C"), (15, "C")])
def test_child_pugh_class(score: int, cls: str) -> None:
    assert child_pugh_class(score, 7, 10) is ChildPughClass(cls)


def test_pregnancy_status_mapping() -> None:
    def ob(code: str, days: int, status: str = "final") -> dict[str, object]:
        return {"status": status, "code": {"coding": [{"system": "http://loinc.org", "code": "82810-3"}]},
                "effectiveDateTime": (AS_OF - dt.timedelta(days=days)).isoformat(),
                "valueCodeableConcept": {"coding": [{"system": "http://snomed.info/sct", "code": code}]}}
    assert pregnancy_status([ob("60001007", 30), ob("77386006", 2)], AS_OF) is True
    assert pregnancy_status([ob("77386006", 30), ob("60001007", 2)], AS_OF) is False
    assert pregnancy_status([ob("77386006", 2, "preliminary")], AS_OF) is None
    assert pregnancy_status([ob("12345", 2)], AS_OF) is None
    assert pregnancy_status([ob("77386006", -1)], AS_OF) is None
    assert pregnancy_status([], AS_OF) is None


def test_observation_codes_include_kb_lab_rules(fixture_dir: Path) -> None:
    reg = KBRegistry(allow_synthetic=True)
    assert "2823-3" not in observation_codes(POLICY, reg)  # KB not loaded: policy codes only
    reg.load_directory(fixture_dir)
    codes = observation_codes(POLICY, reg)
    assert {"2160-0", "1975-2", "8636-3", "82810-3", "2823-3", "6301-6"} <= set(codes)


def _entry(norm: Normaliser, i: str, text: str, label: ActivityLabel = ActivityLabel.DRAFT) -> MedicationEntry:
    r = norm.resolve(text)
    return MedicationEntry(entry_id=i, display=text, activity=label, resolution=r.status, product_id=r.product_id,
                           components=r.components,
                           dosage=DoseInstruction(dose=parse_quantity("1 {tablet}"), timing=parse_timing("1/d")))


def test_c14_is_always_info_tier(kb: InMemoryKB) -> None:
    norm = Normaliser(kb)
    names = ["Synthamol 500", "Synfarin 5", "Synformin 500", "Synpril 10", "Synvastin 20"]
    inp = EngineInput(as_of=AS_OF, medications=tuple(_entry(norm, f"m{i}", n) for i, n in enumerate(names)),
                      patient=PatientContext())
    res = evaluate(inp, kb, POLICY)
    poly = res.check(CheckCode.C14).findings[0]
    forced = poly.model_copy(update={"severity": Severity.MAJOR})  # even if a policy made it major
    alerts = {a.finding_id: a for a in prioritise(res.model_copy(update={"checks": tuple(
        c.model_copy(update={"findings": (forced,)}) if c.code is CheckCode.C14 else c for c in res.checks)}),
        inp, POLICY.policy)}
    assert alerts[poly.id].tier is Tier.INFO


def test_c13_reports_kb_gap_for_unclassified_antibiotic(bundle_copy: Path) -> None:
    with (bundle_copy / "criteria_rules.yaml").open("w", encoding="utf-8") as fh:
        fh.write("[]\n")  # no AWaRe categories at all
    kb = InMemoryKB.from_bundle(load_bundle_from_directory(bundle_copy), "gap")
    norm = Normaliser(kb)
    m = _entry(norm, "m1", "Synamox 500").model_copy(update={"indication_codes": ("J18.9",)})
    res = evaluate(EngineInput(as_of=AS_OF, medications=(m,), patient=PatientContext()), kb, POLICY)
    c13 = res.check(CheckCode.C13)
    assert c13.status is CheckStatus.PARTIAL
    assert "no AWaRe category in the knowledge base" in c13.reasons[0]
