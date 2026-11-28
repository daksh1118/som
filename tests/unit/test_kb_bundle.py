from __future__ import annotations

from decimal import Decimal

import pytest

from knowledge_base.bundle import (
    build_bundle,
    compute_checksum,
    integrity_problems,
    is_supported_ucum,
    verify_bundle,
)
from knowledge_base.domain import (
    Interaction,
    KBBundle,
    KBContent,
    Product,
    ProductIngredient,
    ReleaseManifest,
    RenalMetric,
    RenalRule,
    Route,
    RuleAction,
    Severity,
)
from services.common.errors import KBIntegrityError


def _with(bundle: KBBundle, **tables: object) -> KBContent:
    return bundle.content.model_copy(update=tables)


def test_fixture_bundle_is_clean(bundle: KBBundle) -> None:
    assert integrity_problems(bundle.manifest, bundle.content) == []
    verify_bundle(bundle)


def test_checksum_independent_of_row_order_and_decimal_spelling(bundle: KBBundle) -> None:
    c = bundle.content
    shuffled = _with(
        bundle,
        ingredients=tuple(reversed(c.ingredients)),
        product_ingredients=tuple(
            pi.model_copy(update={"strength_value": Decimal(str(pi.strength_value)) * Decimal("1.000")})
            for pi in reversed(c.product_ingredients)
        ),
    )
    assert compute_checksum(bundle.manifest, shuffled) == bundle.checksum


def test_checksum_changes_on_any_content_change(bundle: KBBundle) -> None:
    ix = bundle.content.interactions[0].model_copy(update={"severity": Severity.MINOR})
    changed = _with(bundle, interactions=(ix, *bundle.content.interactions[1:]))
    assert compute_checksum(bundle.manifest, changed) != bundle.checksum
    manifest2 = bundle.manifest.model_copy(update={"version": "0.1.1-synthetic"})
    assert compute_checksum(manifest2, bundle.content) != bundle.checksum


def test_verify_detects_tampering(bundle: KBBundle) -> None:
    ix = bundle.content.interactions[0].model_copy(update={"severity": Severity.MINOR})
    tampered = bundle.model_copy(update={"content": _with(bundle, interactions=(ix, *bundle.content.interactions[1:]))})
    with pytest.raises(KBIntegrityError, match="checksum mismatch"):
        verify_bundle(tampered)


def test_duplicate_keys_and_dangling_references(bundle: KBBundle) -> None:
    c = bundle.content
    bad = _with(
        bundle,
        ingredients=(*c.ingredients, c.ingredients[0]),
        interactions=(*c.interactions, Interaction.model_validate({
            **c.interactions[0].model_dump(), "id": "ddi.new", "ingredient_b": "ing.ghost"})),
    )
    problems = integrity_problems(bundle.manifest, bad)
    assert "ingredients: duplicate key ing.paracetamol" in problems
    assert "ingredients: duplicate snomed_substance_id SYN-SUB-0001" in problems
    assert "interactions: unknown ingredient_b ing.ghost" in problems


def test_fdc_flag_consistency(bundle: KBBundle) -> None:
    c = bundle.content
    lonely = Product(id="prd.empty", brand_name="Empty", dose_form="tablet", route=Route.ORAL, is_fdc=False)
    wrong_flag = c.products[0].model_copy(update={"is_fdc": True})  # Synthamol 500: one ingredient
    bad = _with(bundle, products=(wrong_flag, *c.products[1:], lonely))
    problems = integrity_problems(bundle.manifest, bad)
    assert "products: prd.empty has no ingredients" in problems
    assert "products: prd.synthamol-500 is_fdc=True but has 1 ingredient(s)" in problems


def test_unknown_product_and_unit(bundle: KBBundle) -> None:
    c = bundle.content
    bad_pi = ProductIngredient(product_id="prd.ghost", ingredient_id="ing.paracetamol",
                               strength_value=Decimal(1), strength_unit_ucum="spoon")
    problems = integrity_problems(bundle.manifest, _with(bundle, product_ingredients=(*c.product_ingredients, bad_pi)))
    assert "product_ingredients: unknown product_id prd.ghost" in problems
    assert any("unsupported UCUM unit 'spoon'" in p for p in problems)


def test_bad_dose_limit_unit(bundle: KBBundle) -> None:
    dl = bundle.content.dose_limits[0].model_copy(update={"unit_ucum": "tsp"})
    problems = integrity_problems(bundle.manifest, _with(bundle, dose_limits=(dl, *bundle.content.dose_limits[1:])))
    assert any("dose_limits: unsupported UCUM unit 'tsp'" in p for p in problems)


def test_overlapping_renal_ranges(bundle: KBBundle) -> None:
    overlap = RenalRule(ingredient_id="ing.metformin", metric=RenalMetric.EGFR, min=Decimal(40), max=Decimal(60),
                        action=RuleAction.MONITOR, note="n", source_ref="SYNTHETIC-x")
    problems = integrity_problems(bundle.manifest, _with(bundle, renal_rules=(*bundle.content.renal_rules, overlap)))
    assert "renal_rules: overlapping egfr ranges for ing.metformin" in problems


def test_synthetic_release_cannot_cite_real_sources(bundle: KBBundle) -> None:
    ix = bundle.content.interactions[0].model_copy(update={"source_ref": "Vendor monograph 12"})
    problems = integrity_problems(bundle.manifest, _with(bundle, interactions=(ix, *bundle.content.interactions[1:])))
    assert any("non-synthetic source" in p for p in problems)


def test_non_synthetic_release_skips_synthetic_source_rule(bundle: KBBundle) -> None:
    manifest = ReleaseManifest(version="1.0.0", source_name="v", source_version="1", synthetic=False, label="Vendor")
    ix = bundle.content.interactions[0].model_copy(update={"source_ref": "Vendor monograph 12"})
    assert integrity_problems(manifest, _with(bundle, interactions=(ix, *bundle.content.interactions[1:]))) == []


def test_build_bundle_raises_with_all_problems(bundle: KBBundle) -> None:
    c = bundle.content
    with pytest.raises(KBIntegrityError) as exc:
        build_bundle(bundle.manifest, _with(bundle, ingredients=c.ingredients[1:]))
    assert len(exc.value.problems) > 1


@pytest.mark.parametrize(("unit", "ok"), [
    ("mg", True), ("ug", True), ("[iU]", True), ("mg/mL", True), ("mg/5.mL", True),
    ("mcg", False), ("mg/x.mL", False), ("mg/tsp", False), ("tsp/mL", False), ("", False),
])
def test_ucum_support(unit: str, ok: bool) -> None:
    assert is_supported_ucum(unit) is ok
