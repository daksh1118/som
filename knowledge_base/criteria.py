"""Typed logic for ``kb.criteria_rule.logic_json`` (C08–C13), validated at KB import.

Each criteria set accepts specific logic types. A rule whose logic doesn't validate, or
that references unknown ingredients, fails the release's integrity check, so a malformed
criterion can never be loaded. The JSON Schema
(``knowledge_base/rules/schemas/criteria_logic.schema.json``) is generated from these models.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from knowledge_base.domain import CriteriaSet


class _L(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CodeRef(_L):
    """A condition code; ICD-10 rules match by prefix (category), SNOMED exactly (policy)."""

    system: str
    code: str


class IngredientInOlderAdult(_L):
    """Potentially inappropriate in older adults (Beers / STOPP)."""

    type: Literal["ingredient_in_older_adult"]
    ingredient_ids: tuple[str, ...] = Field(min_length=1)
    rationale: str = ""


class DuplicateClass(_L):
    """Two or more current medicines in one ATC level-4 class (STOPP)."""

    type: Literal["duplicate_class"]
    atc_level4: str = Field(pattern=r"^[A-Z]\d{2}[A-Z]{2}$")


class DrugWithCondition(_L):
    """Drug given with a condition (drug–disease criterion within an explicit criteria set)."""

    type: Literal["drug_with_condition"]
    ingredient_ids: tuple[str, ...] = Field(min_length=1)
    conditions: tuple[CodeRef, ...] = Field(min_length=1)


class DrugWithEgfrBelow(_L):
    """Drug given when eGFR is below a value (mL/min/1.73 m²)."""

    type: Literal["drug_with_egfr_below"]
    ingredient_ids: tuple[str, ...] = Field(min_length=1)
    egfr_below: Decimal = Field(gt=0)


class ConditionWithoutDrug(_L):
    """START-style potential omission: condition present, none of the listed drugs current."""

    type: Literal["condition_without_drug"]
    conditions: tuple[CodeRef, ...] = Field(min_length=1)
    any_of_ingredient_ids: tuple[str, ...] = Field(min_length=1)


class IngredientScore(_L):
    """ACB score of one ingredient."""

    type: Literal["ingredient_score"]
    ingredient_id: str
    score: int = Field(ge=0, le=3)


class QtCategory(_L):
    """CredibleMeds-style QT category."""

    type: Literal["qt_category"]
    ingredient_id: str
    category: Literal["known_risk", "possible_risk", "conditional_risk"]


class AwareCategory(_L):
    """WHO AWaRe category of an antibiotic."""

    type: Literal["aware_category"]
    ingredient_id: str
    category: Literal["access", "watch", "reserve", "not_recommended"]


class PregnancyCategory(_L):
    """Pregnancy / lactation flag for an ingredient."""

    type: Literal["pregnancy_category"]
    ingredient_id: str
    category: Literal["avoid", "caution"]
    note: str = ""


class LabThreshold(_L):
    """Lab–drug: drug current and the latest lab result crosses a threshold (C11)."""

    type: Literal["lab_threshold"]
    ingredient_ids: tuple[str, ...] = Field(min_length=1)
    loinc: tuple[str, ...] = Field(min_length=1)
    comparator: Literal["gt", "lt"]
    threshold: Decimal
    unit: str
    max_age_days: int = Field(ge=1, le=3650)


class LabMissing(_L):
    """Lab–drug: drug current but no monitoring result within ``max_age_days`` (C11)."""

    type: Literal["lab_missing"]
    ingredient_ids: tuple[str, ...] = Field(min_length=1)
    loinc: tuple[str, ...] = Field(min_length=1)
    max_age_days: int = Field(ge=1, le=3650)


Logic = Annotated[
    IngredientInOlderAdult | DuplicateClass | DrugWithCondition | DrugWithEgfrBelow | ConditionWithoutDrug
    | IngredientScore | QtCategory | AwareCategory | PregnancyCategory | LabThreshold | LabMissing,
    Field(discriminator="type"),
]
LOGIC_ADAPTER: TypeAdapter[Logic] = TypeAdapter(Logic)

#: Which logic types each criteria set may use.
ALLOWED: dict[CriteriaSet, frozenset[str]] = {
    CriteriaSet.BEERS_2023: frozenset({"ingredient_in_older_adult", "drug_with_condition", "drug_with_egfr_below"}),
    CriteriaSet.STOPP_V3: frozenset({"ingredient_in_older_adult", "duplicate_class", "drug_with_condition",
                                     "drug_with_egfr_below"}),
    CriteriaSet.START_V3: frozenset({"condition_without_drug"}),
    CriteriaSet.ACB: frozenset({"ingredient_score"}),
    CriteriaSet.QT: frozenset({"qt_category"}),
    CriteriaSet.AWARE: frozenset({"aware_category"}),
    CriteriaSet.PREGNANCY: frozenset({"pregnancy_category"}),
    CriteriaSet.LACTATION: frozenset({"pregnancy_category"}),
    CriteriaSet.LAB_DRUG: frozenset({"lab_threshold", "lab_missing", "drug_with_egfr_below"}),
}


def parse_logic(criteria_set: CriteriaSet, logic: dict[str, object]) -> Logic:
    """Validate ``logic`` for ``criteria_set``.

    Raises:
        ValueError: invalid shape or a type not allowed for the set.
    """
    parsed = LOGIC_ADAPTER.validate_python(logic)
    if parsed.type not in ALLOWED[criteria_set]:
        raise ValueError(f"logic type {parsed.type!r} not allowed for {criteria_set.value}")
    return parsed


def referenced_ingredients(logic: Logic) -> tuple[str, ...]:
    """Ingredient ids a rule refers to (for referential integrity)."""
    ids = getattr(logic, "ingredient_ids", None) or getattr(logic, "any_of_ingredient_ids", None)
    if ids:
        return tuple(ids)
    single = getattr(logic, "ingredient_id", None)
    return (single,) if single else ()


CRITERIA_SCHEMA_PATH = Path(__file__).resolve().parent / "rules" / "schemas" / "criteria_logic.schema.json"


def render_logic_schema() -> str:
    """Deterministic JSON Schema text for ``logic_json`` (generated from the models above)."""
    schema = LOGIC_ADAPTER.json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://som.health/schemas/criteria_logic.schema.json"
    allowed = json.dumps({k.value: sorted(v) for k, v in ALLOWED.items()})
    schema["description"] = (
        "Generated from knowledge_base/criteria.py — regenerate with: som-kb schema --write. "
        f"Allowed types per criteria set: {allowed}"
    )
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
