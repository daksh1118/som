"""Public API models for ``/v1`` (OpenAPI 3.1 is generated from these)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from services.llm_gateway.models import ExtractionResult
from services.normalizer.models import Candidate, ResolutionMethod, ResolutionStatus
from services.normalizer.units import Quantity
from services.rule_engine.inputs import ActivityLabel, EvidenceSource, Timing
from services.rule_engine.prioritise import Alert
from services.rule_engine.results import CheckResult, Finding

PatientRef = Annotated[str, StringConstraints(pattern=r"^Patient/[A-Za-z0-9\-.]{1,64}$")]
ClientId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9\-._:]{1,64}$")]


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DraftOrder(_M):
    """A medication order being written (structured; free-text extraction is Phase 5)."""

    id: ClientId
    text: Annotated[str, StringConstraints(max_length=256)] | None = None
    code: Annotated[str, StringConstraints(max_length=128)] | None = None
    strength: Quantity | None = None
    dose: Quantity | None = None
    timing: Timing | None = None
    as_needed: bool = False
    max_administrations_per_day: Decimal | None = Field(default=None, gt=0, le=48)
    route: Annotated[str, StringConstraints(max_length=64)] | None = None
    #: FHIR reference of the active record this order renews (not counted as a duplicate).
    replaces: Annotated[str, StringConstraints(max_length=256)] | None = None
    #: Indication codes (ICD-10 / SNOMED) linked to the order (C13 antimicrobial stewardship).
    indication_codes: tuple[Annotated[str, StringConstraints(max_length=64)], ...] = Field(default=(), max_length=10)


class CheckOptions(_M):
    """Request options."""

    include_history: bool = True
    #: Evaluation time; defaults to now. Re-running a past check passes the stored ``as_of``.
    as_of: dt.datetime | None = None


class CheckRequest(_M):
    """``POST /v1/checks`` body."""

    patient_ref: PatientRef
    draft_orders: tuple[DraftOrder, ...] = Field(default=(), max_length=50)
    options: CheckOptions = CheckOptions()


class DraftNormalisation(_M):
    """How each draft order was mapped to the KB (S4); candidates are offered for selection."""

    draft_id: str
    status: ResolutionStatus
    method: ResolutionMethod
    confidence: Decimal
    product_id: str | None
    ingredient_ids: tuple[str, ...]
    candidates: tuple[Candidate, ...]
    notes: tuple[str, ...]


class MedicineView(_M):
    """A medicine as evaluated, with its reconciliation label and evidence."""

    entry_id: str
    display: str
    activity: ActivityLabel
    evidence: tuple[EvidenceSource, ...]
    resolution: ResolutionStatus
    ingredient_ids: tuple[str, ...]


class KBStamp(_M):
    """KB release identity."""

    release_id: str
    version: str
    checksum: str
    synthetic: bool


class StepTrace(_M):
    """Workflow step timing (no PHI)."""

    step: str
    ms: float
    outcome: str


class CheckResponse(_M):
    """Full result of a check, including every NOT_PERFORMED check and its reasons."""

    id: str
    status: str
    may_state_no_problems: bool
    banners: tuple[str, ...]
    as_of: dt.datetime
    input_hash: str
    engine_version: str
    policy_version: str
    policy_checksum: str
    kb: KBStamp
    normalisation: tuple[DraftNormalisation, ...]
    medications: tuple[MedicineView, ...]
    checks: tuple[CheckResult, ...]
    findings: tuple[Finding, ...]
    #: S7 prioritisation per finding (tier, final severity, de-duplication group, suppression).
    alerts: tuple[Alert, ...] = ()
    persisted: bool
    replayed: bool = False
    workflow: tuple[StepTrace, ...] = ()


class NormalizeRequest(_M):
    """``POST /v1/normalize`` body."""

    text: Annotated[str, StringConstraints(max_length=256)] | None = None
    code: Annotated[str, StringConstraints(max_length=128)] | None = None
    strength: Quantity | None = None


class ReadinessReport(_M):
    """``/health/ready`` body."""

    ready: bool
    components: dict[str, Any]


class ExtractRequest(_M):
    """``POST /v1/extract/medication-orders`` body (free text or ASR transcript)."""

    text: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]


class DictationResult(_M):
    """``POST /v1/extract/medication-orders/audio`` response: the transcript (for the doctor to
    read and correct) and the draft orders extracted from it. Drafts always need confirmation."""

    transcript: str
    extraction: ExtractionResult
