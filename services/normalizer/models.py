"""Normaliser I/O models (also the ``/v1/normalize`` response shape)."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from services.normalizer.units import Quantity


class ResolutionStatus(StrEnum):
    """Outcome of normalising one medicine."""

    RESOLVED = "resolved"
    NEEDS_CLINICIAN_SELECTION = "needs_clinician_selection"
    UNRESOLVED = "unresolved"


class ResolutionMethod(StrEnum):
    """Which step of the S4 resolution order produced the result."""

    SNOMED_CODE = "snomed_code"
    KB_PRODUCT_ID = "kb_product_id"
    BRAND_EXACT = "brand_exact"
    INGREDIENT_EXACT = "ingredient_exact"
    FUZZY = "fuzzy"
    RANKER = "ranker"
    NONE = "none"


class Candidate(BaseModel):
    """A KB-supplied candidate the clinician (or, in Phase 5, the LLM) can choose from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: str | None = None
    ingredient_id: str | None = None
    label: str
    score: Decimal


class Component(BaseModel):
    """One active ingredient of a resolved medicine.

    ``strength`` is per unit of presentation (tablet, capsule, mL…) in UCUM **base**
    units (e.g. 0.5 g, 50 g/L). ``strength_original`` keeps the KB/source spelling for display.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ingredient_id: str
    strength: Quantity | None = None
    strength_original: Quantity | None = None


class NormalisationResult(BaseModel):
    """Result of resolving product text/code to KB product + ingredients."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: ResolutionStatus
    method: ResolutionMethod
    confidence: Decimal = Field(ge=0, le=1)
    product_id: str | None = None
    components: tuple[Component, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def resolved(self) -> bool:
        """True when components are usable by the rule engine."""
        return self.status is ResolutionStatus.RESOLVED
