"""``/v1`` routes for clinician actions (S10), override analytics and KB release management."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from knowledge_base.bundle import build_bundle
from knowledge_base.domain import KBContent, ReleaseManifest
from knowledge_base.repository import KBReleaseRepository, ReleaseSummary, activate_recording_failures
from services.agent_api import persistence
from services.agent_api.deps import CurrentPrincipal
from services.agent_api.workflow import AppState
from services.common import metrics
from services.common.auth import CLINICAL_ROLES, Role, can_access_patient, require_any_role
from services.common.errors import (
    AuthorizationError,
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ValidationFailedError,
)
from services.rule_engine.golden import GoldenSuiteGate

ANALYTICS_ROLES = frozenset({Role.ADMIN, Role.PHARMACIST, Role.AUDITOR})


class ActionRequest(BaseModel):
    """``POST /v1/findings/{id}/actions``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: Literal["accept", "override", "modify"]
    override_reason_code: Annotated[str, StringConstraints(max_length=64)] | None = None
    comment: Annotated[str, StringConstraints(max_length=2000)] | None = None


class ActionResponse(BaseModel):
    """Stored action."""

    action_id: str
    finding_id: str
    action: str
    replayed: bool = False


class OverrideAnalyticsRow(BaseModel):
    """Override analytics for one rule (check + kind) and department."""

    check_code: str
    kind: str
    department: str | None
    shown: int
    interruptive: int
    override: int
    accept: int
    modify: int
    #: override / (override + accept + modify); null when no decisions were recorded.
    override_rate: float | None


class OverrideAnalytics(BaseModel):
    """``GET /v1/analytics/overrides``."""

    since: dt.datetime
    until: dt.datetime
    rows: list[OverrideAnalyticsRow]


class GateResultView(BaseModel):
    """One activation-gate outcome."""

    gate: str
    passed: bool
    detail: str


class ReleaseView(BaseModel):
    """A KB release without its content."""

    id: str
    version: str
    status: Literal["draft", "active", "retired"]
    checksum: str
    synthetic: bool
    source_name: str
    source_version: str
    imported_by: str
    approved_by: str | None
    loaded_at: dt.datetime | None
    activated_at: dt.datetime | None
    retired_at: dt.datetime | None
    gates_evaluated_at: dt.datetime | None
    gates: list[GateResultView]

    @classmethod
    def of(cls, r: ReleaseSummary) -> ReleaseView:
        """From the repository summary."""
        gr = r.gate_results or {}
        return cls(
            id=str(r.id),
            version=r.version,
            status=r.status.value,
            checksum=r.checksum,
            synthetic=r.synthetic,
            source_name=r.source_name,
            source_version=r.source_version,
            imported_by=r.imported_by,
            approved_by=r.approved_by,
            loaded_at=r.loaded_at,
            activated_at=r.activated_at,
            retired_at=r.retired_at,
            gates_evaluated_at=gr.get("evaluated_at"),
            gates=[GateResultView.model_validate(g) for g in gr.get("results", [])],
        )


class ImportResult(BaseModel):
    """``POST /v1/kb/releases``."""

    release_id: str
    status: Literal["draft"]
    checksum: str


class ActivationResult(BaseModel):
    """``POST /v1/kb/releases/{id}/activate``."""

    release_id: str
    status: Literal["active"]
    gates: list[GateResultView]


class ReleaseImport(BaseModel):
    """``POST /v1/kb/releases``: a complete bundle (manifest + content); the server computes the checksum."""

    model_config = ConfigDict(extra="forbid")

    manifest: ReleaseManifest
    content: KBContent


def _sessions(state: AppState) -> Any:  # noqa: ANN401
    if state.sessions is None:
        raise DependencyUnavailableError("db", "Database unavailable.")
    return state.sessions


def _kb_sessions(state: AppState) -> Any:  # noqa: ANN401
    if state.kb_sessions is None:
        raise DependencyUnavailableError("db", "KB administration is not configured on this instance.")
    return state.kb_sessions


def build_router() -> APIRouter:  # noqa: PLR0915
    """Admin/action routes."""
    router = APIRouter()

    # -------------------------------------------------------------- S10 clinician actions

    @router.post("/v1/findings/{finding_id}/actions", tags=["actions"], response_model=ActionResponse)
    async def act(
        finding_id: uuid.UUID,
        body: ActionRequest,
        request: Request,
        principal: CurrentPrincipal,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)] = None,
    ) -> ActionResponse:
        """Accept, override (coded reason required) or modify-order for a finding."""
        require_any_role(principal, CLINICAL_ROLES)
        state: AppState = request.app.state.som
        if not idempotency_key:
            raise ValidationFailedError("Idempotency-Key header is required.")
        reasons = {r.code for r in state.policy.policy.prioritisation.override_reasons}
        if body.action == "override":
            if body.override_reason_code not in reasons:
                raise ValidationFailedError(
                    "Override requires a reason code from the configured list.", allowed=sorted(reasons)
                )
            if body.override_reason_code == "other" and not (body.comment and body.comment.strip()):
                raise ValidationFailedError("Override reason 'other' requires a comment.")
        elif body.override_reason_code is not None:
            raise ValidationFailedError("override_reason_code is only valid for 'override'.")
        idem = f"act:v1:{principal.tenant_id}:{principal.user_id}:{idempotency_key}"
        try:
            prior = await state.cache.get(idem)
        except Exception:  # noqa: BLE001
            prior = None
        if prior is not None:
            stored = json.loads(prior)
            if stored["finding_id"] != str(finding_id) or stored["action"] != body.action:
                raise ConflictError("Idempotency-Key was already used for a different action.")
            return ActionResponse.model_validate({**stored, "replayed": True})
        async with _sessions(state)() as session, session.begin():
            await persistence.set_tenant(session, principal.tenant_id)
            found = await persistence.load_finding(session, finding_id)
            if found is None:
                raise NotFoundError("Finding not found.")
            finding, run = found
            if run.requested_by != principal.user_id:
                fetched = await state.context.get(principal.tenant_id, run.patient_ref, state.clock())
                if fetched.patient is None:
                    raise DependencyUnavailableError("fhir", "Cannot verify access to this patient right now.")
                ctx = await state.access.resolve(principal, run.patient_ref, fetched.patient)
                if not can_access_patient(principal, ctx):
                    raise AuthorizationError("Caller has no care relationship with this patient.")
            action_id = await persistence.record_action(
                session,
                tenant_id=principal.tenant_id,
                finding=finding,
                patient_ref=run.patient_ref,
                user_id=principal.user_id,
                department=principal.department,
                action=body.action,
                reason_code=body.override_reason_code,
                comment=body.comment,
                at=state.clock(),
            )
        out = ActionResponse(action_id=str(action_id), finding_id=str(finding_id), action=body.action)
        metrics.ACTIONS.labels(action=body.action).inc()
        with contextlib.suppress(Exception):  # replay protection degrades gracefully if Redis is down
            await state.cache.set(
                idem, out.model_dump_json(exclude={"replayed"}), state.settings.redis.idempotency_ttl_s
            )
        return out

    # -------------------------------------------------------------- analytics

    @router.get("/v1/analytics/overrides", tags=["analytics"], response_model=OverrideAnalytics)
    async def overrides(
        request: Request,
        principal: CurrentPrincipal,
        since: Annotated[dt.datetime | None, Query()] = None,
        until: Annotated[dt.datetime | None, Query()] = None,
    ) -> OverrideAnalytics:
        """Override rate per rule (check + kind) and per department within the caller's tenant."""
        require_any_role(principal, ANALYTICS_ROLES)
        state: AppState = request.app.state.som
        now = state.clock()
        start = since or now - dt.timedelta(days=30)
        end = until or now
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValidationFailedError("since/until must be timezone-aware and since < until.")
        async with _sessions(state)() as session, session.begin():
            await persistence.set_tenant(session, principal.tenant_id)
            rows = await persistence.override_analytics(session, start, end)
        return OverrideAnalytics(since=start, until=end, rows=[OverrideAnalyticsRow.model_validate(r) for r in rows])

    # -------------------------------------------------------------- KB releases

    @router.get("/v1/kb/releases", tags=["kb"], response_model=list[ReleaseView])
    async def list_releases(request: Request, principal: CurrentPrincipal) -> list[ReleaseView]:
        """All KB releases, newest first (no content), with their last gate evaluation."""
        require_any_role(principal, {Role.ADMIN, Role.PHARMACIST, Role.AUDITOR})
        state: AppState = request.app.state.som
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        async with _kb_sessions(state)() as session:
            return [ReleaseView.of(r) for r in await repo.list_releases(session)]

    @router.post("/v1/kb/releases", tags=["kb"], status_code=201, response_model=ImportResult)
    async def import_release(body: ReleaseImport, request: Request, principal: CurrentPrincipal) -> ImportResult:
        """Import a release as a draft (admin or pharmacist). Integrity is checked server-side."""
        state: AppState = request.app.state.som
        bundle = build_bundle(body.manifest, body.content)
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        async with _kb_sessions(state)() as session, session.begin():
            rid = await repo.import_bundle(session, bundle, principal)
        return ImportResult(release_id=str(rid), status="draft", checksum=bundle.checksum)

    @router.post("/v1/kb/releases/{release_id}/activate", tags=["kb"], response_model=ActivationResult)
    async def activate(release_id: uuid.UUID, request: Request, principal: CurrentPrincipal) -> ActivationResult:
        """Activate a draft (pharmacist ≠ importer); the golden clinical suite must pass.

        Failed gate results are recorded on the release even though activation is refused.
        """
        state: AppState = request.app.state.som
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        gate = GoldenSuiteGate(
            state.settings.kb.golden_suite_dir, state.policy, state.settings.kb.golden_min_cases_per_check
        )
        results = await activate_recording_failures(repo, _kb_sessions(state), release_id, principal, gates=[gate])
        return ActivationResult(
            release_id=str(release_id),
            status="active",
            gates=[GateResultView(gate=r.gate, passed=r.passed, detail=r.detail) for r in results],
        )

    @router.post("/v1/kb/releases/{release_id}/retire", tags=["kb"], response_model=ReleaseView)
    async def retire(release_id: uuid.UUID, request: Request, principal: CurrentPrincipal) -> ReleaseView:
        """Retire a draft or active release (admin or pharmacist).

        Retiring the active release leaves none active: readiness then fails and checks report
        "Medication safety check unavailable" rather than running without a KB.
        """
        state: AppState = request.app.state.som
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        async with _kb_sessions(state)() as session, session.begin():
            await repo.retire(session, release_id, principal)
            return ReleaseView.of(await repo.get(session, release_id))

    return router
