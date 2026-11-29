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
from knowledge_base.repository import KBReleaseRepository
from services.agent_api import persistence
from services.agent_api.deps import CurrentPrincipal
from services.agent_api.workflow import AppState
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
        with contextlib.suppress(Exception):  # replay protection degrades gracefully if Redis is down
            await state.cache.set(
                idem, out.model_dump_json(exclude={"replayed"}), state.settings.redis.idempotency_ttl_s
            )
        return out

    # -------------------------------------------------------------- analytics

    @router.get("/v1/analytics/overrides", tags=["analytics"])
    async def overrides(
        request: Request,
        principal: CurrentPrincipal,
        since: Annotated[dt.datetime | None, Query()] = None,
        until: Annotated[dt.datetime | None, Query()] = None,
    ) -> dict[str, Any]:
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
        return {"since": start.isoformat(), "until": end.isoformat(), "rows": rows}

    # -------------------------------------------------------------- KB releases

    @router.get("/v1/kb/releases", tags=["kb"])
    async def list_releases(request: Request, principal: CurrentPrincipal) -> list[dict[str, Any]]:
        """All KB releases (no content)."""
        require_any_role(principal, {Role.ADMIN, Role.PHARMACIST, Role.AUDITOR})
        state: AppState = request.app.state.som
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        async with _kb_sessions(state)() as session:
            return [
                {
                    "id": str(r.id),
                    "version": r.version,
                    "status": r.status.value,
                    "checksum": r.checksum,
                    "synthetic": r.synthetic,
                    "imported_by": r.imported_by,
                    "approved_by": r.approved_by,
                }
                for r in await repo.list_releases(session)
            ]

    @router.post("/v1/kb/releases", tags=["kb"], status_code=201)
    async def import_release(body: ReleaseImport, request: Request, principal: CurrentPrincipal) -> dict[str, Any]:
        """Import a release as a draft (admin or pharmacist). Integrity is checked server-side."""
        state: AppState = request.app.state.som
        bundle = build_bundle(body.manifest, body.content)
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        async with _kb_sessions(state)() as session, session.begin():
            rid = await repo.import_bundle(session, bundle, principal)
        return {"release_id": str(rid), "status": "draft", "checksum": bundle.checksum}

    @router.post("/v1/kb/releases/{release_id}/activate", tags=["kb"])
    async def activate(release_id: uuid.UUID, request: Request, principal: CurrentPrincipal) -> dict[str, Any]:
        """Activate a draft (pharmacist ≠ importer); the golden clinical suite must pass."""
        state: AppState = request.app.state.som
        repo = KBReleaseRepository(allow_synthetic=state.settings.kb.allow_synthetic)
        gate = GoldenSuiteGate(
            state.settings.kb.golden_suite_dir, state.policy, state.settings.kb.golden_min_cases_per_check
        )
        async with _kb_sessions(state)() as session, session.begin():
            results = await repo.activate(session, release_id, principal, gates=[gate])
        return {
            "release_id": str(release_id),
            "status": "active",
            "gates": [{"gate": r.gate, "passed": r.passed, "detail": r.detail} for r in results],
        }

    return router
