from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.memory import InMemoryKB
from services.common.config import ClinicalThresholds
from services.normalizer.models import ResolutionMethod, ResolutionStatus
from services.normalizer.normaliser import Normaliser, NormaliserConfig
from services.normalizer.text import clean, numbers, parse_generic
from services.normalizer.trigram import TrigramIndex, similarity, trigrams
from services.normalizer.units import Quantity


@pytest.fixture(scope="module")
def norm(kb: InMemoryKB) -> Normaliser:
    return Normaliser(kb)


# ---------------------------------------------------------------- trigram (pg_trgm semantics)

def test_trigrams_match_pg_trgm_definition() -> None:
    # Matches pg_trgm show_trgm of the word cat: two-space prefix, one-space suffix.
    assert trigrams("cat") == frozenset({"  c", " ca", "cat", "at "})
    assert trigrams("Cat!") == trigrams("cat")
    assert trigrams("") == frozenset()


def test_similarity_values() -> None:
    assert similarity("word", "word") == D(1)
    assert similarity("abc", "") == D(0)
    # pg_trgm reference: similarity('word', 'two words') = 0.363636
    assert similarity("word", "two words") == D("0.3636")


def test_index_search_orders_and_limits() -> None:
    idx = TrigramIndex([("a", "Synthamol 500"), ("b", "Synthocold"), ("c", "Zzz")])
    hits = idx.search("synthamol", limit=2, min_score=D("0.1"))
    assert [h.key for h in hits] == ["a", "b"]
    assert idx.search("", limit=5, min_score=D(0)) == []
    assert idx.search("qqqq", limit=5, min_score=D(0)) == []


# ---------------------------------------------------------------- text

def test_clean_and_numbers() -> None:
    assert clean("  Tab.   Synthamol 500 ") == "synthamol 500"
    assert clean("Tablet") == "tablet"  # a bare prefix is kept
    assert numbers("Synthamol 500.0 / 5") == frozenset({D(500), D(5)})


@pytest.mark.parametrize(("text", "name", "value", "unit"), [
    ("paracetamol 650 mg", "paracetamol", D(650), "mg"),
    ("paracetamol 650mg", "paracetamol", D(650), "mg"),
    ("amoxicillin", "amoxicillin", None, None),
    ("500 mg", "500 mg", None, None),
])
def test_parse_generic(text: str, name: str, value: D | None, unit: str | None) -> None:
    p = parse_generic(text)
    assert (p.name, p.strength_value, p.strength_unit) == (name, value, unit)


# ---------------------------------------------------------------- resolution order

def test_exact_brand(norm: Normaliser) -> None:
    r = norm.resolve("Tab. SYNTHOCOLD")
    assert r.status is ResolutionStatus.RESOLVED
    assert r.method is ResolutionMethod.BRAND_EXACT
    assert r.confidence == 1
    assert [c.ingredient_id for c in r.components] == ["ing.chlorphenamine", "ing.paracetamol", "ing.phenylephrine"]
    para = next(c for c in r.components if c.ingredient_id == "ing.paracetamol")
    assert para.strength == Quantity(value=D("0.325"), unit="g")
    assert para.strength_original == Quantity(value=D(325), unit="mg")
    assert r.resolved


def test_suspension_strength_in_base_units(norm: Normaliser) -> None:
    (comp,) = norm.resolve("Synthamol Suspension").components
    assert comp.strength == Quantity(value=D(50), unit="g/L")


@pytest.mark.parametrize(("code", "method", "product"), [
    ("SYN-PRD-0002", ResolutionMethod.SNOMED_CODE, "prd.synthocold"),
    ("prd.synfarin-5", ResolutionMethod.KB_PRODUCT_ID, "prd.synfarin-5"),
])
def test_product_codes(norm: Normaliser, code: str, method: ResolutionMethod, product: str) -> None:
    r = norm.resolve(code=code, text="ignored text")
    assert (r.method, r.product_id) == (method, product)


@pytest.mark.parametrize(("code", "method"), [
    ("SYN-SUB-0006", ResolutionMethod.SNOMED_CODE), ("ing.warfarin", ResolutionMethod.KB_PRODUCT_ID)])
def test_substance_codes(norm: Normaliser, code: str, method: ResolutionMethod) -> None:
    r = norm.resolve(code=code, strength=Quantity(value=D(5), unit="mg"))
    assert r.method is method
    assert r.components[0].ingredient_id == "ing.warfarin"
    assert r.components[0].strength == Quantity(value=D("0.005"), unit="g")


def test_unknown_code_falls_back_to_text(norm: Normaliser) -> None:
    r = norm.resolve(code="SYN-PRD-9999", text="Synfarin 5")
    assert r.method is ResolutionMethod.BRAND_EXACT
    assert "code not found in KB release" in r.notes


def test_nothing_to_resolve(norm: Normaliser) -> None:
    r = norm.resolve(text="  ")
    assert r.status is ResolutionStatus.UNRESOLVED
    assert not r.resolved


def test_generic_with_text_and_structured_strength(norm: Normaliser) -> None:
    r = norm.resolve("Paracetamol 650 mg")
    assert r.method is ResolutionMethod.INGREDIENT_EXACT
    assert r.components[0].strength == Quantity(value=D("0.65"), unit="g")
    same = norm.resolve("Paracetamol 650 mg", strength=Quantity(value=D("0.65"), unit="g"))
    assert same.status is ResolutionStatus.RESOLVED
    conflict = norm.resolve("Paracetamol 650 mg", strength=Quantity(value=D(500), unit="mg"))
    assert conflict.status is ResolutionStatus.NEEDS_CLINICIAN_SELECTION
    assert "strength in text differs" in conflict.notes[0]


def test_generic_synonym_and_bad_unit(norm: Normaliser) -> None:
    r = norm.resolve("acetaminophen", strength=Quantity(value=D(1), unit="spoon"))
    assert r.components[0].ingredient_id == "ing.paracetamol"
    assert r.components[0].strength is None
    assert "strength unit not supported; strength ignored" in r.notes


def test_fuzzy_high_confidence_auto_resolves(kb: InMemoryKB) -> None:
    lenient = Normaliser(kb, NormaliserConfig(min_confidence=D("0.75")))
    r = lenient.resolve("Synprazol 20")
    assert r.status is ResolutionStatus.RESOLVED
    assert r.method is ResolutionMethod.FUZZY
    assert r.product_id == "prd.synprazole-20"


def test_fuzzy_strength_number_mismatch_never_auto_resolves(kb: InMemoryKB) -> None:
    lenient = Normaliser(kb, NormaliserConfig(min_confidence=D("0.1"), ambiguity_margin=D(0)))
    r = lenient.resolve("Synthamol 650")
    assert r.status is ResolutionStatus.NEEDS_CLINICIAN_SELECTION
    assert "numbers in text do not match the candidate's strength" in r.notes


def test_fuzzy_ambiguity_margin(kb: InMemoryKB) -> None:
    strict = Normaliser(kb, NormaliserConfig(min_confidence=D("0.1"), ambiguity_margin=D("0.9")))
    r = strict.resolve("synthamol")
    assert r.status is ResolutionStatus.NEEDS_CLINICIAN_SELECTION
    assert "runner-up candidate within ambiguity margin" in r.notes
    assert len(r.candidates) >= 2


def test_fuzzy_ingredient_candidate(kb: InMemoryKB) -> None:
    lenient = Normaliser(kb, NormaliserConfig(min_confidence=D("0.5"), ambiguity_margin=D(0)))
    r = lenient.resolve("paracetamool")
    assert r.status is ResolutionStatus.RESOLVED
    assert r.components[0].ingredient_id == "ing.paracetamol"
    assert r.product_id is None


def test_unresolvable(norm: Normaliser) -> None:
    r = norm.resolve("Qwertyx Forte")
    assert r.status is ResolutionStatus.UNRESOLVED
    assert r.candidates == ()


def test_duplicate_brand_names_need_selection(bundle_copy: Path) -> None:
    with (bundle_copy / "products.yaml").open("a", encoding="utf-8") as fh:
        fh.write("- {id: prd.dup, brand_name: Synfarin 5, dose_form: tablet, route: oral, is_fdc: false}\n")
    with (bundle_copy / "product_ingredients.yaml").open("a", encoding="utf-8") as fh:
        fh.write("- {product_id: prd.dup, ingredient_id: ing.warfarin, strength_value: 5, strength_unit_ucum: mg}\n")
    kb = InMemoryKB.from_bundle(load_bundle_from_directory(bundle_copy), "x")
    r = Normaliser(kb).resolve("Synfarin 5")
    assert r.status is ResolutionStatus.NEEDS_CLINICIAN_SELECTION
    assert {c.product_id for c in r.candidates} == {"prd.dup", "prd.synfarin-5"}


def test_ambiguous_ingredient_names_excluded(bundle_copy: Path) -> None:
    with (bundle_copy / "ingredients.yaml").open("a", encoding="utf-8") as fh:
        fh.write("- {id: ing.other, name: otherine, synonyms: [acetaminophen]}\n")
    kb = InMemoryKB.from_bundle(load_bundle_from_directory(bundle_copy), "x")
    assert Normaliser(kb).resolve("acetaminophen").method is not ResolutionMethod.INGREDIENT_EXACT


def test_config_from_thresholds() -> None:
    cfg = NormaliserConfig.from_thresholds(ClinicalThresholds())
    assert (cfg.min_confidence, cfg.ambiguity_margin) == (D("0.85"), D("0.05"))


def test_kb_property(norm: Normaliser, kb: InMemoryKB) -> None:
    assert norm.kb is kb
