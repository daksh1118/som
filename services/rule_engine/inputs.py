"""Rule-engine inputs: normalised medicines + patient context (all immutable).

The context service (Phase 3) builds these from FHIR, and the normaliser (S4) fills in
``components``. Checks treat every field as possibly missing and must report a missing
field as ``NOT_PERFORMED`` / ``PARTIAL`` with a reason, never silently skip it.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from services.normalizer.models import Component, ResolutionStatus
from services.normalizer.units import Quantity


class _In(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ActivityLabel(StrEnum):
    """Reconciliation label (S5), plus ``draft`` for orders being written now."""

    DRAFT = "draft"
    CONFIRMED_ACTIVE = "confirmed_active"
    LIKELY_ACTIVE = "likely_active"
    HISTORICAL = "historical"
    UNKNOWN = "unknown"


class EvidenceSource(StrEnum):
    """What a reconciliation label rests on."""

    PRESCRIBED = "prescribed"
    DISPENSED = "dispensed"
    REPORTED = "reported"


class Timing(_In):
    """FHIR-style repeat: ``frequency`` administrations every ``period`` ``period_unit``."""

    frequency: int = Field(ge=1)
    period: Decimal = Field(gt=0)
    period_unit: str = "d"


class DoseInstruction(_In):
    """One dosage instruction.

    ``dose`` is per administration: a count of presentation units (``{tablet}``, ``1``),
    a volume (``mL``) or a mass (``mg``). ``max_administrations_per_day`` is required to
    compute a daily total for PRN orders.
    """

    dose: Quantity | None = None
    timing: Timing | None = None
    as_needed: bool = False
    max_administrations_per_day: Decimal | None = Field(default=None, gt=0)


class MedicationEntry(_In):
    """One medicine in the check: a draft order or an item from the patient's record."""

    entry_id: str = Field(min_length=1, max_length=256)
    display: str = Field(max_length=512)
    activity: ActivityLabel
    evidence: frozenset[EvidenceSource] = frozenset()
    resolution: ResolutionStatus
    product_id: str | None = None
    components: tuple[Component, ...] = ()
    route: str = "oral"
    dosage: DoseInstruction = DoseInstruction()
    #: Entry id of the record this order renews/replaces (not a duplicate of it).
    replaces: str | None = None
    indication_codes: tuple[str, ...] = ()
    _ingredient_ids: tuple[str, ...] = PrivateAttr(default=())

    def model_post_init(self, _context: object) -> None:
        """Cache the sorted ingredient ids (hot path in pairwise checks)."""
        self._ingredient_ids = tuple(sorted({c.ingredient_id for c in self.components}))

    @property
    def ingredient_ids(self) -> tuple[str, ...]:
        """Distinct ingredient ids, sorted."""
        return self._ingredient_ids


class Sex(StrEnum):
    """Administrative gender (FHIR). Formulas that need sex require male or female."""

    MALE = "male"
    FEMALE = "female"
    OTHER = "other"
    UNKNOWN = "unknown"


class AllergyVerification(StrEnum):
    """FHIR AllergyIntolerance.verificationStatus."""

    UNCONFIRMED = "unconfirmed"
    PRESUMED = "presumed"
    CONFIRMED = "confirmed"
    REFUTED = "refuted"
    ENTERED_IN_ERROR = "entered-in-error"


class AllergyCriticality(StrEnum):
    """FHIR AllergyIntolerance.criticality."""

    LOW = "low"
    HIGH = "high"
    UNABLE_TO_ASSESS = "unable-to-assess"


class Allergy(_In):
    """An allergy/intolerance mapped (where possible) to a KB ingredient or allergy class."""

    record_id: str
    ingredient_id: str | None = None
    allergy_class_code: str | None = None
    display: str = ""
    clinical_status: str = "active"
    verification: AllergyVerification = AllergyVerification.UNCONFIRMED
    criticality: AllergyCriticality | None = None

    @property
    def mapped(self) -> bool:
        """True if the allergen maps to the KB."""
        return self.ingredient_id is not None or self.allergy_class_code is not None


class AllergyHistory(StrEnum):
    """Whether allergy data is available."""

    AVAILABLE = "available"          # fetched; list may be empty
    NO_KNOWN_ALLERGIES = "no_known"  # explicit "no known allergies" assertion
    UNAVAILABLE = "unavailable"      # could not be fetched


class Observation(_In):
    """A lab or vital-sign result (LOINC-coded)."""

    code: str
    value: Quantity
    effective: dt.datetime
    status: str = "final"

    @field_validator("effective")
    @classmethod
    def _aware(cls, v: dt.datetime) -> dt.datetime:
        if v.tzinfo is None:
            raise ValueError("observation time must be timezone-aware")
        return v


class Hierarchy(StrEnum):
    """How a SNOMED condition code's ancestors were obtained (terminology service, S4)."""

    #: No terminology service configured: exact code matching only (the pre-Phase-8 behaviour).
    NOT_USED = "not_used"
    EXPANDED = "expanded"
    #: Terminology service down; a cached ancestor map was used.
    CACHED = "cached"
    #: Terminology service down and no cached map: exact code matching only.
    UNAVAILABLE = "unavailable"


class Condition(_In):
    """A coded condition (C04, C06, C08). ``ancestors``: SNOMED supertypes (not including the code itself)."""

    system: str
    code: str
    clinical_status: str = "active"
    ancestors: tuple[str, ...] = ()
    hierarchy: Hierarchy = Hierarchy.NOT_USED


class PatientContext(_In):
    """Patient facts available to the checks. ``None`` means unknown."""

    age_years: Decimal | None = Field(default=None, ge=0, le=150)
    sex: Sex = Sex.UNKNOWN
    allergy_history: AllergyHistory = AllergyHistory.UNAVAILABLE
    allergies: tuple[Allergy, ...] = ()
    conditions: tuple[Condition, ...] = ()
    observations: tuple[Observation, ...] = ()
    pregnant: bool | None = None
    lactating: bool | None = None
    #: False when stored patient history could not be fetched (FHIR down): only drafts are present.
    history_available: bool = True
    #: False when laboratory/vital-sign results could not be fetched (distinct from "none on file").
    labs_available: bool = True
    #: False when Condition resources could not be fetched (distinct from "no conditions").
    conditions_available: bool = True


class EngineInput(_In):
    """Everything a check may read. Its canonical hash is the reproducibility key."""

    as_of: dt.datetime
    medications: tuple[MedicationEntry, ...]
    patient: PatientContext

    @field_validator("as_of")
    @classmethod
    def _aware(cls, v: dt.datetime) -> dt.datetime:
        if v.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return v
