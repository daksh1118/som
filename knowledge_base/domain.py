"""Knowledge-base record types (immutable, validated).

These mirror the ``kb`` schema in the specification. One :class:`KBBundle` is the complete
content of one release. Records are frozen Pydantic models, so a loaded release can't be
mutated in memory.

Identifiers:
    ``id`` fields are KB-internal stable identifiers. ``snomed_*`` fields hold SNOMED CT
    (India Drug Extension) concept ids when known. Synthetic fixtures use ``SYN-...``
    placeholders that can never collide with real SNOMED ids.

Units:
    Every strength or limit is a ``Decimal`` paired with a UCUM unit string.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:\-]+$")]
UcumUnit = Annotated[str, StringConstraints(min_length=1, max_length=64)]
# ATC: full 7-char code (e.g. N02BE01) or a class prefix (levels 1–4) for class-level data.
AtcCode = Annotated[str, StringConstraints(pattern=r"^[A-Z](\d{2}([A-Z]([A-Z](\d{2})?)?)?)?$")]
SourceRef = Annotated[str, StringConstraints(min_length=1, max_length=512)]
NonEmptyText = Annotated[str, StringConstraints(min_length=1, max_length=4000)]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


# --------------------------------------------------------------------------- enums


class ReleaseStatus(StrEnum):
    """KB release lifecycle state. Transitions: draft → active → retired (and draft → retired)."""

    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class Severity(StrEnum):
    """Base severity of a KB rule, most to least severe."""

    CONTRAINDICATED = "contraindicated"
    MAJOR = "major"
    MODERATE = "moderate"
    MINOR = "minor"

    @property
    def rank(self) -> int:
        """0 = most severe. Use for ordering, never for arithmetic."""
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {Severity.CONTRAINDICATED: 0, Severity.MAJOR: 1, Severity.MODERATE: 2, Severity.MINOR: 3}


class EvidenceLevel(StrEnum):
    """Strength of evidence behind an interaction record (source-defined scale, normalised)."""

    ESTABLISHED = "established"
    PROBABLE = "probable"
    SUSPECTED = "suspected"
    THEORETICAL = "theoretical"
    UNKNOWN = "unknown"


class CrossReactivity(StrEnum):
    """Allergy-class membership strength.

    ``primary``: the ingredient defines the class (a direct allergy match is contraindicated).
    ``cross``: the ingredient may cross-react; the result is a warning, not a contraindication.
    """

    PRIMARY = "primary"
    CROSS = "cross"


class RenalMetric(StrEnum):
    """Renal-function metric that a renal rule is expressed in."""

    CRCL = "crcl"  # Cockcroft-Gault, mL/min
    EGFR = "egfr"  # CKD-EPI 2021, mL/min/1.73 m2


class RuleAction(StrEnum):
    """What a renal/hepatic rule advises the clinician to consider."""

    AVOID = "avoid"
    REDUCE = "reduce"
    MONITOR = "monitor"


class ChildPughClass(StrEnum):
    """Child-Pugh class."""

    A = "A"
    B = "B"
    C = "C"


class Route(StrEnum):
    """Administration route (internal vocabulary; FHIR/SNOMED mapping in the normaliser)."""

    ORAL = "oral"
    INTRAVENOUS = "intravenous"
    INTRAMUSCULAR = "intramuscular"
    SUBCUTANEOUS = "subcutaneous"
    TOPICAL = "topical"
    INHALATION = "inhalation"
    RECTAL = "rectal"
    SUBLINGUAL = "sublingual"
    TRANSDERMAL = "transdermal"
    OPHTHALMIC = "ophthalmic"
    OTIC = "otic"
    NASAL = "nasal"
    VAGINAL = "vaginal"
    ANY = "any"


class AgeGroup(StrEnum):
    """Age group for dose limits. Boundaries are configuration (``ClinicalThresholds``)."""

    ANY = "any"
    PAEDIATRIC = "paediatric"
    ADULT = "adult"
    OLDER_ADULT = "older_adult"


class CriteriaSet(StrEnum):
    """Explicit criteria sets encoded as data rules."""

    BEERS_2023 = "beers2023"
    STOPP_V3 = "stopp_v3"
    START_V3 = "start_v3"
    ACB = "acb"
    QT = "qt"
    AWARE = "aware"
    PREGNANCY = "pregnancy"
    LACTATION = "lactation"
    LAB_DRUG = "lab_drug"


class ConditionCodeSystem(StrEnum):
    """Code systems accepted for drug–disease rules."""

    ICD10 = "http://hl7.org/fhir/sid/icd-10"
    SNOMED = "http://snomed.info/sct"


# --------------------------------------------------------------------------- records


class ReleaseManifest(_Record):
    """Release metadata (``kb.release`` without the lifecycle columns)."""

    version: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.\-]+)?$")]
    source_name: NonEmptyText
    source_version: NonEmptyText
    synthetic: bool
    label: NonEmptyText
    description: str = ""

    @model_validator(mode="after")
    def _synthetic_label(self) -> ReleaseManifest:
        if self.synthetic and "SYNTHETIC" not in self.label.upper():
            raise ValueError("synthetic releases must carry a 'SYNTHETIC — NOT FOR CLINICAL USE' label")
        return self


class Ingredient(_Record):
    """An active ingredient (substance)."""

    id: Identifier
    snomed_substance_id: Identifier | None = None
    atc_code: AtcCode | None = None
    name: NonEmptyText
    synonyms: tuple[NonEmptyText, ...] = ()

    @property
    def atc_level4(self) -> str | None:
        """ATC level-4 (chemical subgroup, 5 chars, e.g. ``A02BC``), or None if not known that deep."""
        if self.atc_code is None or len(self.atc_code) < 5:
            return None
        return self.atc_code[:5]


class Product(_Record):
    """A marketed product (brand), possibly a fixed-dose combination."""

    id: Identifier
    snomed_product_id: Identifier | None = None
    brand_name: NonEmptyText
    manufacturer: NonEmptyText | None = None
    dose_form: NonEmptyText
    route: Route
    is_fdc: bool


class ProductIngredient(_Record):
    """Ingredient content of a product, per unit of dose form."""

    product_id: Identifier
    ingredient_id: Identifier
    strength_value: Annotated[Decimal, Field(gt=0)]
    strength_unit_ucum: UcumUnit


class Interaction(_Record):
    """Drug–drug interaction at ingredient level (symmetric)."""

    id: Identifier
    ingredient_a: Identifier
    ingredient_b: Identifier
    severity: Severity
    mechanism: NonEmptyText
    management: NonEmptyText
    evidence_level: EvidenceLevel
    source_ref: SourceRef

    @model_validator(mode="after")
    def _distinct(self) -> Interaction:
        if self.ingredient_a == self.ingredient_b:
            raise ValueError("an interaction needs two distinct ingredients")
        return self

    @property
    def pair(self) -> tuple[str, str]:
        """Order-independent key."""
        return pair_key(self.ingredient_a, self.ingredient_b)


class AllergyClass(_Record):
    """Membership of an ingredient in an allergy / cross-sensitivity class."""

    ingredient_id: Identifier
    allergy_class_code: Identifier
    cross_reactivity_level: CrossReactivity


class DrugDisease(_Record):
    """Drug–disease contraindication/caution rule."""

    ingredient_id: Identifier
    condition_code_system: ConditionCodeSystem
    condition_code: Identifier
    severity: Severity
    note: NonEmptyText
    source_ref: SourceRef


class RenalRule(_Record):
    """Renal rule: applies when ``min <= metric < max`` (either bound may be open)."""

    ingredient_id: Identifier
    metric: RenalMetric
    min: Annotated[Decimal, Field(ge=0)] | None = None
    max: Annotated[Decimal, Field(gt=0)] | None = None
    action: RuleAction
    note: NonEmptyText
    source_ref: SourceRef

    @model_validator(mode="after")
    def _bounds(self) -> RenalRule:
        if self.min is None and self.max is None:
            raise ValueError("renal rule needs at least one bound")
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError("renal rule min must be < max")
        return self


class HepaticRule(_Record):
    """Hepatic rule keyed by Child-Pugh class."""

    ingredient_id: Identifier
    child_pugh_class: ChildPughClass
    action: RuleAction
    note: NonEmptyText
    source_ref: SourceRef


class DoseLimit(_Record):
    """Maximum single and daily dose for an ingredient by route and age group."""

    ingredient_id: Identifier
    route: Route
    age_group: AgeGroup
    max_single: Annotated[Decimal, Field(gt=0)] | None = None
    max_daily: Annotated[Decimal, Field(gt=0)] | None = None
    unit_ucum: UcumUnit
    source_ref: SourceRef

    @model_validator(mode="after")
    def _some_limit(self) -> DoseLimit:
        if self.max_single is None and self.max_daily is None:
            raise ValueError("dose limit needs max_single and/or max_daily")
        if (
            self.max_single is not None
            and self.max_daily is not None
            and self.max_single > self.max_daily
        ):
            raise ValueError("max_single cannot exceed max_daily")
        return self


class CriteriaRule(_Record):
    """An explicit-criteria rule (Beers, STOPP/START, ACB, QT, AWaRe) as data.

    ``logic_json`` is interpreted by the rule engine (Phase 6). Its shape is validated
    per ``criteria_set`` by ``knowledge_base/rules/schemas/criteria_logic.schema.json``.
    """

    id: Identifier
    criteria_set: CriteriaSet
    logic_json: dict[str, Any]
    severity: Severity
    citation: SourceRef


class Crosswalk(_Record):
    """Mapping between SNOMED, ATC and an external KB's identifiers."""

    snomed_id: Identifier
    atc_code: AtcCode | None = None
    external_kb_id: Identifier | None = None
    mapped_by: NonEmptyText
    verified_by: NonEmptyText | None = None
    verified_at: dt.datetime | None = None


class KBContent(_Record):
    """All content tables of one release (excluding the manifest)."""

    ingredients: tuple[Ingredient, ...]
    products: tuple[Product, ...] = ()
    product_ingredients: tuple[ProductIngredient, ...] = ()
    interactions: tuple[Interaction, ...] = ()
    allergy_classes: tuple[AllergyClass, ...] = ()
    drug_disease: tuple[DrugDisease, ...] = ()
    renal_rules: tuple[RenalRule, ...] = ()
    hepatic_rules: tuple[HepaticRule, ...] = ()
    dose_limits: tuple[DoseLimit, ...] = ()
    criteria_rules: tuple[CriteriaRule, ...] = ()
    crosswalk: tuple[Crosswalk, ...] = ()


#: The bundle file name for each content table, in a fixed order.
CONTENT_TABLES: tuple[str, ...] = tuple(KBContent.model_fields)


class KBBundle(_Record):
    """A complete, validated KB release plus its checksum."""

    manifest: ReleaseManifest
    content: KBContent
    checksum: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


def pair_key(a: str, b: str) -> tuple[str, str]:
    """Return the order-independent key for an ingredient pair (A–B == B–A)."""
    return (a, b) if a <= b else (b, a)
