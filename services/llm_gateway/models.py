"""Schemas for LLM outputs (guided decoding) and gateway results."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from services.normalizer.models import NormalisationResult


class Language(StrEnum):
    """Explanation languages."""

    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"


class _S(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Extraction (S2) ---


class ExtractedOrder(_S):
    """One medication order as written. Values must come from the text (the verifier enforces it)."""

    drug_text: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    strength_value: Decimal | None = None
    strength_unit: Annotated[str, StringConstraints(max_length=16)] | None = None
    dose_value: Decimal | None = None
    dose_unit: Annotated[str, StringConstraints(max_length=16)] | None = None
    frequency: int | None = Field(default=None, ge=1, le=24)
    period: Decimal | None = Field(default=None, gt=0)
    period_unit: Literal["h", "d", "wk"] | None = None
    as_needed: bool = False
    duration_days: int | None = Field(default=None, ge=1, le=365)
    route: Annotated[str, StringConstraints(max_length=32)] | None = None


class ExtractionOutput(_S):
    """LLM extraction output."""

    orders: list[ExtractedOrder] = Field(max_length=10)


class ExtractionSource(StrEnum):
    """Who produced the extraction."""

    LLM = "llm"
    RULE_BASED = "rule_based"


class DraftCandidate(_S):
    """An extracted order awaiting the doctor's confirmation, with its KB normalisation."""

    order: ExtractedOrder
    normalisation: NormalisationResult
    rejected_fields: tuple[str, ...] = ()


class ExtractionResult(_S):
    """``POST /v1/extract/medication-orders`` response. Always requires clinician confirmation."""

    requires_confirmation: Literal[True] = True
    source: ExtractionSource
    drafts: tuple[DraftCandidate, ...]
    rejected_orders: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


# --- Ranking (S4 step 4) ---


class RankingOutput(_S):
    """LLM choice: one candidate id from the supplied list, or "none"."""

    choice: Annotated[str, StringConstraints(max_length=160)]


# --- Explanations (S8) ---


class ExplanationOutput(_S):
    """LLM explanation of an existing finding."""

    summary: Annotated[str, StringConstraints(min_length=1, max_length=139)]
    rationale: Annotated[str, StringConstraints(min_length=1, max_length=800)]
    management: Annotated[str, StringConstraints(max_length=600)]
    language: Language


class ExplanationSource(StrEnum):
    """Who wrote the explanation."""

    LLM = "llm"
    TEMPLATE = "template"


class Explanation(_S):
    """One explanation event (SSE)."""

    finding_id: str
    source: ExplanationSource
    language: Language
    summary: str
    rationale: str
    management: str
    #: Why an LLM output was rejected (template used instead). Empty when the LLM output was accepted.
    verifier_rejections: tuple[str, ...] = ()
