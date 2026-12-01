"""``/v1`` routes that serve the SMART app (Phase 7): caller identity, UI configuration and
the patient medication timeline.

The timeline shows S5 reconciliation exactly as a check would compute it: the same grouping,
labels and grace period, plus the dated source records each label rests on. Reading it is a
read of patient data, so it requires a verified care relationship (fail closed) and is audited.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, ConfigDict

from services.agent_api import audit, persistence
from services.agent_api.deps import CurrentPrincipal
from services.agent_api.workflow import AppState
from services.common.auth import CLINICAL_ROLES, can_access_patient, require_any_role
from services.common.errors import AuthorizationError, DependencyUnavailableError, NotFoundError
from services.context.fhir_client import FHIRNotFoundError
from services.context.mapping import map_dispenses, map_requests, map_statements
from services.context.reconciliation import timeline
from services.llm_gateway.models import Language
from services.normalizer.models import ResolutionStatus
from services.rule_engine.inputs import ActivityLabel, EvidenceSource
from services.rule_engine.results import CHECK_NAMES
from services.rule_engine.version import ENGINE_VERSION

BANNER_TIMELINE_PARTIAL = "Some medication sources could not be fetched — the timeline may be incomplete."


class _M(BaseModel):
    model_config = ConfigDict(frozen=True)


class Me(_M):
    """``GET /v1/me``: the verified caller (from the access token; the server remains authoritative)."""

    user_id: str
    tenant_id: str
    roles: list[str]
    fhir_user: str | None
    department: str | None


class OverrideReason(_M):
    """A coded override reason (policy ``prioritisation.override_reasons``)."""

    code: str
    display: str
    requires_comment: bool


class CheckInfo(_M):
    """A catalogue check."""

    code: str
    name: str


class UIConfig(_M):
    """``GET /v1/config/ui``: non-PHI configuration the app needs."""

    engine_version: str
    policy_version: str
    override_reasons: list[OverrideReason]
    checks: list[CheckInfo]
    languages: list[str]
    #: True when this site has the self-hosted speech server configured (shows the record button).
    dictation: bool = False


class TimelineRecordView(_M):
    """One prescription / dispense / patient statement and how S5 classified it."""

    source: Literal["request", "dispense", "statement"]
    reference: str
    status: str
    date: dt.datetime | None
    validity_end: dt.datetime | None
    days_supply: Decimal | None
    covered_until: dt.datetime | None
    classification: Literal["positive", "terminal", "indeterminate"]


class TimelineMedicine(_M):
    """A reconciled medicine."""

    entry_id: str
    display: str
    activity: ActivityLabel
    evidence: list[EvidenceSource]
    resolution: ResolutionStatus
    ingredient_ids: list[str]
    records: list[TimelineRecordView]


class MedicationTimeline(_M):
    """``GET /v1/patients/{id}/medication-timeline``."""

    patient_ref: str
    as_of: dt.datetime
    history_available: bool
    grace_days: Decimal
    kb_version: str
    kb_synthetic: bool
    banners: list[str]
    medicines: list[TimelineMedicine]


def build_router() -> APIRouter:
    """UI support routes."""
    router = APIRouter()

    @router.get("/v1/me", tags=["session"], response_model=Me)
    async def me(principal: CurrentPrincipal) -> Me:
        """The verified caller's identity and roles (for navigation; every route re-authorises)."""
        return Me(
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            roles=sorted(r.value for r in principal.roles),
            fhir_user=principal.fhir_user,
            department=principal.department,
        )

    @router.get("/v1/config/ui", tags=["session"], response_model=UIConfig)
    async def ui_config(request: Request, principal: CurrentPrincipal) -> UIConfig:  # principal: authentication only
        """Override reasons, check catalogue and languages (versioned policy; no PHI)."""
        state: AppState = request.app.state.som
        pol = state.policy
        return UIConfig(
            engine_version=ENGINE_VERSION,
            policy_version=pol.policy.version,
            override_reasons=[
                OverrideReason(code=r.code, display=r.display, requires_comment=r.code == "other")
                for r in pol.policy.prioritisation.override_reasons
            ],
            checks=[CheckInfo(code=c.value, name=n) for c, n in CHECK_NAMES.items()],
            languages=[lang.value for lang in Language],
            dictation=state.asr is not None,
        )

    @router.get("/v1/patients/{patient_id}/medication-timeline", tags=["patients"], response_model=MedicationTimeline)
    async def medication_timeline(
        patient_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9\-.]{1,64}$")],
        request: Request,
        principal: CurrentPrincipal,
    ) -> MedicationTimeline:
        """Reconciled medicines with the dated records behind each label (care relationship required)."""
        require_any_role(principal, CLINICAL_ROLES)
        state: AppState = request.app.state.som
        if state.sessions is None:
            raise DependencyUnavailableError("db", "Audit store unavailable; patient data cannot be shown.")
        kb = state.registry.current()
        as_of = state.clock()
        patient_ref = f"Patient/{patient_id}"
        try:
            fetched = await state.context.get(principal.tenant_id, patient_ref, as_of)
        except FHIRNotFoundError as exc:
            raise NotFoundError("Patient not found.") from exc
        if fetched.patient is None:
            raise DependencyUnavailableError("fhir", "Patient history unavailable right now.")
        access = await state.access.resolve(principal, patient_ref, fetched.patient)  # unverifiable → 503
        if not can_access_patient(principal, access):
            raise AuthorizationError("Caller has no care relationship with this patient.")

        res, inc = fetched.resources, fetched.included
        records = [
            *map_requests(res.get("MedicationRequest", []), inc),
            *map_dispenses(res.get("MedicationDispense", []), inc),
            *map_statements(res.get("MedicationStatement", []), inc),
        ]
        grace = Decimal(state.settings.thresholds.dispense_grace_period.value)
        items = timeline(records, state.normaliser(kb), as_of, grace)
        banners = [] if fetched.history_available else [BANNER_TIMELINE_PARTIAL]

        async with state.sessions() as session, session.begin():
            await persistence.set_tenant(session, principal.tenant_id)
            await audit.append(
                session,
                principal.tenant_id,
                {"type": "timeline.read", "patient_ref": patient_ref, "user": principal.user_id},
                as_of,
            )
        return MedicationTimeline(
            patient_ref=patient_ref,
            as_of=as_of,
            history_available=fetched.history_available,
            grace_days=grace,
            kb_version=kb.info.version,
            kb_synthetic=kb.info.synthetic,
            banners=banners,
            medicines=[
                TimelineMedicine(
                    entry_id=t.entry.entry_id,
                    display=t.entry.display,
                    activity=t.entry.activity,
                    evidence=sorted(t.entry.evidence),
                    resolution=t.entry.resolution,
                    ingredient_ids=sorted({c.ingredient_id for c in t.entry.components}),
                    records=[
                        TimelineRecordView(
                            source=r.source,  # type: ignore[arg-type]
                            reference=r.reference,
                            status=r.status,
                            date=r.date,
                            validity_end=r.validity_end,
                            days_supply=r.days_supply,
                            covered_until=r.covered_until,
                            classification=r.classification.value,
                        )
                        for r in t.records
                    ],
                )
                for t in items
            ],
        )

    return router
