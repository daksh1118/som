from __future__ import annotations

import pytest

from knowledge_base.domain import AgeGroup, CriteriaSet, Route, Severity
from knowledge_base.memory import InMemoryKB, normalise_brand


def test_release_info(kb: InMemoryKB) -> None:
    assert kb.info.release_id == "test-release"
    assert kb.info.synthetic is True
    assert kb.info.version == "0.1.0-synthetic"
    assert kb.stats["ingredients"] == len(kb.ingredients)


def test_interaction_lookup_is_symmetric(kb: InMemoryKB) -> None:
    ab = kb.interactions("ing.warfarin", "ing.aspirin")
    ba = kb.interactions("ing.aspirin", "ing.warfarin")
    assert ab == ba
    assert ab[0].severity is Severity.MAJOR


def test_no_interaction_returns_empty(kb: InMemoryKB) -> None:
    assert kb.interactions("ing.paracetamol", "ing.metformin") == ()


def test_fdc_composition(kb: InMemoryKB) -> None:
    ids = {pi.ingredient_id for pi in kb.product_ingredients("prd.synthocold")}
    assert ids == {"ing.paracetamol", "ing.phenylephrine", "ing.chlorphenamine"}
    assert kb.products["prd.synthocold"].is_fdc
    assert kb.product_ingredients("prd.ghost") == ()


@pytest.mark.parametrize("text", ["Synthamol 500", "  synthamol   500 ", "SYNTHAMOL 500"])
def test_exact_brand_lookup_normalised(kb: InMemoryKB, text: str) -> None:
    (product,) = kb.products_for_brand(text)
    assert product.id == "prd.synthamol-500"


def test_normalise_brand() -> None:
    assert normalise_brand(" Synmet-G1\t") == "synmet-g1"


def test_atc4_class_members(kb: InMemoryKB) -> None:
    assert {i.id for i in kb.same_atc4("ing.omeprazole")} == {"ing.omeprazole", "ing.pantoprazole"}
    assert {i.id for i in kb.same_atc4("ing.ibuprofen")} == {"ing.ibuprofen", "ing.naproxen"}
    assert kb.same_atc4("ing.ghost") == ()


def test_snomed_indexes(kb: InMemoryKB) -> None:
    assert kb.ingredients_by_snomed["SYN-SUB-0006"].id == "ing.warfarin"
    assert kb.products_by_snomed["SYN-PRD-0002"].id == "prd.synthocold"
    assert kb.crosswalk_by_snomed["SYN-SUB-0001"].atc_code == "N02BE01"


def test_allergy_class_indexes(kb: InMemoryKB) -> None:
    rows = kb.ingredients_by_allergy_class["cls.penicillins"]
    members = {a.ingredient_id: a.cross_reactivity_level.value for a in rows}
    assert members == {"ing.amoxicillin": "primary", "ing.cefalexin": "cross"}
    assert len(kb.allergy_classes_by_ingredient["ing.cefalexin"]) == 2


def test_rule_indexes(kb: InMemoryKB) -> None:
    assert len(kb.renal_rules_by_ingredient["ing.metformin"]) == 2
    assert len(kb.hepatic_rules_by_ingredient["ing.paracetamol"]) == 2
    assert kb.drug_disease_by_ingredient["ing.ibuprofen"][0].condition_code == "K25"
    assert {r.id for r in kb.criteria_by_set[CriteriaSet.AWARE]} == {
        "crit.syn.aware.0001", "crit.syn.aware.0002", "crit.syn.aware.0003", "crit.syn.aware.0004"}


def test_has_ingredient(kb: InMemoryKB) -> None:
    assert kb.has_ingredient("ing.warfarin")
    assert not kb.has_ingredient("ing.unknown")


@pytest.mark.parametrize(("ingredient", "route", "age", "expected_ref"), [
    ("ing.paracetamol", Route.ORAL, AgeGroup.ADULT, "SYNTHETIC-FIXTURE#dose-0001"),
    ("ing.paracetamol", Route.ORAL, AgeGroup.OLDER_ADULT, "SYNTHETIC-FIXTURE#dose-0002"),
    ("ing.metformin", Route.ORAL, AgeGroup.OLDER_ADULT, "SYNTHETIC-FIXTURE#dose-0004"),  # (route, any)
    ("ing.chlorphenamine", Route.ORAL, AgeGroup.ADULT, "SYNTHETIC-FIXTURE#dose-0006"),   # (any, age)
    ("ing.paracetamol", Route.INTRAVENOUS, AgeGroup.ADULT, None),
    ("ing.paracetamol", Route.ORAL, AgeGroup.PAEDIATRIC, None),
])
def test_dose_limit_specificity(
    kb: InMemoryKB, ingredient: str, route: Route, age: AgeGroup, expected_ref: str | None
) -> None:
    hit = kb.dose_limit(ingredient, route, age)
    assert (hit.source_ref if hit else None) == expected_ref


def test_indexes_are_read_only(kb: InMemoryKB) -> None:
    with pytest.raises(TypeError):
        kb.ingredients["x"] = kb.ingredients["ing.warfarin"]  # type: ignore[index]
