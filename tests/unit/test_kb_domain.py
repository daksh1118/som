from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from knowledge_base.domain import (
    DoseLimit,
    Ingredient,
    Interaction,
    ReleaseManifest,
    RenalRule,
    Severity,
    pair_key,
)

_IX = {"id": "x", "ingredient_a": "a", "ingredient_b": "b", "severity": "major", "mechanism": "m",
       "management": "g", "evidence_level": "probable", "source_ref": "SYNTHETIC"}


def test_severity_rank_orders_most_severe_first() -> None:
    assert sorted(Severity, key=lambda s: s.rank) == [
        Severity.CONTRAINDICATED, Severity.MAJOR, Severity.MODERATE, Severity.MINOR]


def test_pair_key_symmetric() -> None:
    assert pair_key("b", "a") == pair_key("a", "b") == ("a", "b")


def test_interaction_requires_distinct_ingredients() -> None:
    with pytest.raises(ValidationError, match="distinct"):
        Interaction.model_validate({**_IX, "ingredient_b": "a"})
    assert Interaction.model_validate({**_IX, "ingredient_a": "z"}).pair == ("b", "z")


@pytest.mark.parametrize(("atc", "level4"), [("A02BC01", "A02BC"), ("A02BC", "A02BC"), ("A02B", None), (None, None)])
def test_atc_level4(atc: str | None, level4: str | None) -> None:
    assert Ingredient(id="i", name="n", atc_code=atc).atc_level4 == level4


@pytest.mark.parametrize("bad", ["a02bc01", "A2BC01", "A02BC0", "A02BC012"])
def test_atc_format_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        Ingredient(id="i", name="n", atc_code=bad)


def test_records_are_frozen() -> None:
    ing = Ingredient(id="i", name="n")
    with pytest.raises(ValidationError):
        ing.name = "other"  # type: ignore[misc]


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        Ingredient.model_validate({"id": "i", "name": "n", "colour": "red"})


@pytest.mark.parametrize(("kwargs", "msg"), [
    ({}, "at least one bound"),
    ({"min": Decimal(50), "max": Decimal(30)}, "min must be < max"),
])
def test_renal_rule_bounds(kwargs: dict[str, Decimal], msg: str) -> None:
    with pytest.raises(ValidationError, match=msg):
        RenalRule(ingredient_id="i", metric="egfr", action="avoid", note="n", source_ref="s", **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(("kwargs", "msg"), [
    ({}, "max_single and/or max_daily"),
    ({"max_single": Decimal(10), "max_daily": Decimal(5)}, "cannot exceed"),
])
def test_dose_limit_validation(kwargs: dict[str, Decimal], msg: str) -> None:
    with pytest.raises(ValidationError, match=msg):
        DoseLimit(ingredient_id="i", route="oral", age_group="adult", unit_ucum="mg", source_ref="s", **kwargs)  # type: ignore[arg-type]


def test_synthetic_manifest_must_be_labelled() -> None:
    base = {"version": "1.0.0", "source_name": "s", "source_version": "1", "synthetic": True}
    with pytest.raises(ValidationError, match="SYNTHETIC"):
        ReleaseManifest.model_validate({**base, "label": "dev data"})
    ReleaseManifest.model_validate({**base, "label": "SYNTHETIC — NOT FOR CLINICAL USE"})
    ReleaseManifest.model_validate({**base, "synthetic": False, "label": "Vendor 2026.1"})


def test_version_must_be_semver() -> None:
    with pytest.raises(ValidationError):
        ReleaseManifest(version="v1", source_name="s", source_version="1", synthetic=False, label="x")
