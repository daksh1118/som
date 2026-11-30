"""CDS Hooks 2.0: discovery, ``order-select`` / ``order-sign`` services and ``feedback``.

Behaviour (alert-fatigue rules, specification principle 7):

* Only **interruptive** findings (S7) become ``warning`` / ``critical`` cards. Everything
  else is summarised in one ``info`` card linking to the passive panel in the SOM app.
  Overlapping findings (same medicines and ingredients) share one card.
* ``order-select`` shows cards only for findings involving the selected orders.
  ``order-sign`` covers all draft orders.
* The service **never** returns an error to the EHR for operational failures. If the KB
  isn't loaded, or anything else fails, it returns 200 with a single card,
  "Medication safety check unavailable", so the clinician knows no check ran.
  Prescribing is never blocked.
* Cards carry no ``suggestions`` that would modify orders: the system never changes a
  prescription. The KB management note is shown as text, and the card links to the alert detail.
* Prefetch is used when complete. Otherwise the service fetches context itself (S3).
* ``feedback`` (accepted / overridden + coded reason) is stored as a clinician action.

Authentication: the EHR signs a JWT (``iss`` = configured client, ``aud`` = our discovery
URL). The CDS client is a trusted system. Its ``context.userId`` is the acting clinician.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from knowledge_base.domain import Severity
from services.agent_api import persistence
from services.agent_api.schemas import CheckOptions, CheckRequest, CheckResponse, DraftOrder
from services.agent_api.workflow import AppState, CheckWorkflow
from services.common.auth import Principal, Role
from services.common.config import CDSSettings
from services.common.errors import (
    AuthenticationError,
    DependencyUnavailableError,
    DomainError,
    NotFoundError,
    ValidationFailedError,
)
from services.common.logs import get_logger
from services.context.mapping import map_requests
from services.context.service import FetchedContext
from services.rule_engine.prioritise import Alert, Tier
from services.rule_engine.results import Finding

log = get_logger(__name__)

SERVICE_SELECT = "som-polypharmacy-order-select"
SERVICE_SIGN = "som-polypharmacy-order-sign"
SOURCE_LABEL = "SOM Polypharmacy Safety Agent"
KIND_SYSTEM = "https://som.health/fhir/CodeSystem/finding-kind"
OVERRIDE_SYSTEM = "https://som.health/fhir/CodeSystem/override-reason"
_P = "{{context.patientId}}"
PREFETCH: dict[str, str] = {
    "patient": f"Patient/{_P}",
    "medicationRequests": f"MedicationRequest?patient={_P}&_include=MedicationRequest:medication",
    "medicationDispenses": f"MedicationDispense?patient={_P}&_include=MedicationDispense:medication",
    "medicationStatements": f"MedicationStatement?patient={_P}&_include=MedicationStatement:medication",
    "allergies": f"AllergyIntolerance?patient={_P}",
    "conditions": f"Condition?patient={_P}",
    "observations": f"Observation?patient={_P}&code="
    + ",".join(f"http://loinc.org|{c}" for c in ("2160-0", "14682-9", "29463-7", "3141-9", "1975-2", "14631-6",
                                                  "1751-7", "6301-6", "8636-3", "2823-3", "82810-3"))
    + "&_sort=-date",
}
_PREFETCH_TYPES = {
    "medicationRequests": "MedicationRequest",
    "medicationDispenses": "MedicationDispense",
    "medicationStatements": "MedicationStatement",
    "allergies": "AllergyIntolerance",
    "conditions": "Condition",
    "observations": "Observation",
}
_bearer = HTTPBearer(auto_error=False)


# ------------------------------------------------------------------ models


class _M(BaseModel):
    model_config = ConfigDict(extra="allow")


class HookContext(_M):
    """Context of order-select / order-sign."""

    userId: str  # noqa: N815 (CDS Hooks field name)
    patientId: str = Field(pattern=r"^[A-Za-z0-9\-.]{1,64}$")  # noqa: N815
    encounterId: str | None = None  # noqa: N815
    draftOrders: dict[str, Any] = Field(default_factory=dict)  # noqa: N815
    selections: list[str] = Field(default_factory=list)


class HookRequest(_M):
    """CDS Hooks request."""

    hook: Literal["order-select", "order-sign"]
    hookInstance: str = Field(min_length=1, max_length=128)  # noqa: N815
    fhirServer: str | None = None  # noqa: N815
    context: HookContext
    prefetch: dict[str, Any] | None = None


class FeedbackItem(_M):
    """One card's outcome."""

    card: str
    outcome: Literal["accepted", "overridden"]
    overrideReason: dict[str, Any] | None = None  # noqa: N815
    outcomeTimestamp: str | None = None  # noqa: N815


class FeedbackRequest(_M):
    """``POST /cds-services/{id}/feedback``."""

    feedback: list[FeedbackItem] = Field(min_length=1, max_length=50)


# ------------------------------------------------------------------ auth


class CDSClientVerifier:
    """Verifies EHR-signed CDS Hooks JWTs against each trusted client's JWKS."""

    def __init__(self, settings: CDSSettings, jwks_clients: dict[str, jwt.PyJWKClient] | None = None) -> None:
        self._settings = settings
        self._jwks = jwks_clients or {iss: jwt.PyJWKClient(c.jwks_url) for iss, c in settings.clients.items()}

    def verify(self, token: str) -> str:
        """Return the client's tenant id.

        Raises:
            AuthenticationError: unknown issuer or invalid token.
        """
        try:
            iss = jwt.decode(token, options={"verify_signature": False}).get("iss")
            if iss not in self._settings.clients or iss not in self._jwks:
                raise AuthenticationError("Unknown CDS client.")
            key = self._jwks[iss].get_signing_key_from_jwt(token)
            jwt.decode(
                token,
                key.key,
                algorithms=["RS256", "RS384", "ES256", "ES384"],
                audience=self._settings.audience,
                issuer=iss,
                options={"require": ["exp", "iss", "aud", "jti"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid CDS client token.") from exc
        return self._settings.clients[iss].tenant_id


async def cds_tenant(request: Request, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> str:
    """Tenant of the authenticated CDS client."""
    if creds is None:
        raise AuthenticationError("CDS client JWT required.")
    verifier: CDSClientVerifier = request.app.state.cds_verifier
    return verifier.verify(creds.credentials)


# ------------------------------------------------------------------ conversion


def _bundle_resources(bundle: object) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if not isinstance(bundle, dict):
        return [], {}
    resources: list[dict[str, Any]] = []
    included: dict[str, dict[str, Any]] = {}
    for e in bundle.get("entry", []) or []:
        res = (e or {}).get("resource")
        if not isinstance(res, dict):
            continue
        if ((e.get("search") or {}).get("mode")) == "include":
            included[f"{res.get('resourceType')}/{res.get('id')}"] = res
        else:
            resources.append(res)
    return resources, included


def prefetched_context(prefetch: dict[str, Any] | None) -> FetchedContext | None:
    """Prefetch → FetchedContext, or None if any template was not fulfilled (service fetches itself)."""
    if not prefetch or any(prefetch.get(k) is None for k in PREFETCH):
        return None
    patient = prefetch["patient"]
    if not isinstance(patient, dict) or patient.get("resourceType") != "Patient":
        return None
    resources: dict[str, list[dict[str, Any]]] = {}
    included: dict[str, dict[str, Any]] = {}
    for key, rtype in _PREFETCH_TYPES.items():
        found, inc = _bundle_resources(prefetch[key])
        resources[rtype] = [r for r in found if r.get("resourceType") == rtype]
        included.update(inc)
        included.update(
            {f"{r.get('resourceType')}/{r.get('id')}": r for r in found if r.get("resourceType") == "Medication"}
        )
    return FetchedContext(patient=patient, resources=resources, included=included)


def draft_orders(bundle: dict[str, Any]) -> tuple[DraftOrder, ...]:
    """draftOrders Bundle → DraftOrder (MedicationRequest entries only; others are ignored)."""
    resources, included = _bundle_resources(bundle)
    requests = [r for r in resources if r.get("resourceType") == "MedicationRequest"]
    out = []
    for i, rec in enumerate(map_requests(requests, included)):
        rid = rec.reference.split("/", 1)[1] or f"o{i}"
        safe = "".join(c if c.isalnum() or c in "-._" else "-" for c in rid)[:64] or f"o{i}"
        out.append(
            DraftOrder(
                id=safe,
                text=rec.text,
                code=rec.code,
                dose=rec.dosage.dose,
                timing=rec.dosage.timing,
                as_needed=rec.dosage.as_needed,
                max_administrations_per_day=rec.dosage.max_administrations_per_day,
                route=rec.route,
            )
        )
    return tuple(out)


# ------------------------------------------------------------------ cards


def card_uuid(check_id: str, finding_id: str) -> str:
    """Card uuid = persisted finding row id (feedback maps straight back to it)."""
    return str(uuid.uuid5(uuid.UUID(check_id), finding_id))


def _override_reasons(state: AppState) -> list[dict[str, str]]:
    return [
        {"system": OVERRIDE_SYSTEM, "code": r.code, "display": r.display}
        for r in state.policy.policy.prioritisation.override_reasons
    ]


def _finding_card(
    state: AppState, res: CheckResponse, alert: Alert, f: Finding, related: list[Finding], labels: dict[str, str]
) -> dict[str, Any]:
    meds = "\n".join(
        f"* {m.display} — {labels.get(m.entry_id, m.activity.value).replace('_', ' ')}" for m in f.medicines
    )
    management = f.details.get("management") or f.details.get("note")
    lines = [
        f"**Severity:** {alert.final_severity.value}"
        + (f" (base {alert.base_severity.value}; raised by {', '.join(alert.modifiers)})" if alert.modifiers else ""),
        f"**Medicines (evidence):**\n{meds}",
    ]
    if management:
        lines.append(f"**Knowledge-base note:** {management}")
    if related:
        lines.append("**Related findings:** " + "; ".join(r.summary for r in related))
    lines.append(
        f"**Rule:** `{f.rule_ref}` · **Source:** {f.source_ref} · **KB:** {res.kb.version}"
        + (" (SYNTHETIC — NOT FOR CLINICAL USE)" if res.kb.synthetic else "")
    )
    return {
        "uuid": card_uuid(res.id, f.id),
        "summary": f.summary,
        "detail": "\n\n".join(lines),
        "indicator": "critical" if alert.final_severity is Severity.CONTRAINDICATED else "warning",
        "source": {"label": SOURCE_LABEL, "topic": {"system": KIND_SYSTEM, "code": f.kind}},
        "overrideReasons": _override_reasons(state),
        "links": [
            {
                "label": "Open alert detail",
                "type": "smart",
                "url": f"{state.settings.cds.app_url}?check={res.id}&finding={f.id}",
            }
        ],
        "extension": {
            "som": {
                "check_id": res.id,
                "finding_id": f.id,
                "tier": alert.tier.value,
                "severity": alert.final_severity.value,
                "check_code": f.check_code.value,
                "rule_ref": f.rule_ref,
                "kb_version": res.kb.version,
                "source_ref": f.source_ref,
                "medicines": [
                    {"entry_id": m.entry_id, "evidence_label": labels.get(m.entry_id, m.activity.value)}
                    for m in f.medicines
                ],
            }
        },
    }


def cards_for(state: AppState, res: CheckResponse, focus: set[str] | None) -> list[dict[str, Any]]:
    """Interruptive cards (one per de-duplication group) + one info summary card."""
    findings = {f.id: f for f in res.findings}
    labels = {m.entry_id: m.activity.value for m in res.medications}
    cards: list[dict[str, Any]] = []
    other = 0
    for alert in res.alerts:
        f = findings[alert.finding_id]
        in_focus = focus is None or any(m.entry_id in focus for m in f.medicines)
        if alert.tier is Tier.INTERRUPTIVE and alert.primary and in_focus:
            related = [findings[r] for r in alert.related_finding_ids]
            cards.append(_finding_card(state, res, alert, f, related, labels))
        elif alert.primary and alert.tier in (Tier.PASSIVE, Tier.INFO, Tier.INTERRUPTIVE):
            other += 1
    notes = [b for b in res.banners if "SYNTHETIC" not in b]
    if other or notes:
        detail = [f"{other} further potential issue(s) for review in the medication-safety panel."] if other else []
        detail += notes
        cards.append(
            {
                "uuid": str(uuid.uuid5(uuid.UUID(res.id), "summary")),
                "summary": f"{other} more potential medication issue(s); see panel"
                if other
                else "Medication check incomplete: see details",
                "detail": "\n\n".join(detail),
                "indicator": "info",
                "source": {"label": SOURCE_LABEL},
                "links": [
                    {
                        "label": "Open medication-safety panel",
                        "type": "smart",
                        "url": f"{state.settings.cds.app_url}?check={res.id}",
                    }
                ],
            }
        )
    return cards


def unavailable_card(reason: str) -> dict[str, Any]:
    """The one card returned when no check could run."""
    return {
        "uuid": str(uuid.uuid4()),
        "summary": "Medication safety check unavailable",
        "detail": f"{reason}\n\nNo medication-safety check was performed for these orders. "
        "Prescribing is not blocked; review the medication list manually.",
        "indicator": "warning",
        "source": {"label": SOURCE_LABEL},
    }


# ------------------------------------------------------------------ routes


def build_router() -> APIRouter:
    """CDS Hooks routes."""
    router = APIRouter(tags=["cds-hooks"])

    @router.get("/cds-services")
    async def discovery() -> dict[str, Any]:
        common = {
            "prefetch": PREFETCH,
            "description": "Identifies potential medication-related problems for clinician review. "
            "Does not diagnose, prescribe or replace clinical judgement.",
        }
        return {
            "services": [
                {
                    "hook": "order-select",
                    "id": SERVICE_SELECT,
                    "title": "SOM medication safety (order-select)",
                    **common,
                },
                {"hook": "order-sign", "id": SERVICE_SIGN, "title": "SOM medication safety (order-sign)", **common},
            ]
        }

    async def _run(hook: str, req: HookRequest, request: Request, tenant: str) -> dict[str, Any]:
        state: AppState = request.app.state.som
        if req.hook != hook:
            raise ValidationFailedError("Hook does not match this service.")
        principal = Principal(
            user_id=req.context.userId, tenant_id=tenant, roles=frozenset({Role.SYSTEM}), fhir_user=req.context.userId
        )
        drafts = draft_orders(req.context.draftOrders)
        check = CheckRequest(
            patient_ref=f"Patient/{req.context.patientId}", draft_orders=drafts, options=CheckOptions()
        )
        try:
            res = await CheckWorkflow(state).run(
                principal,
                check,
                f"cds:{req.hook}:{req.hookInstance}",
                prefetched=prefetched_context(req.prefetch),
                trigger=req.hook,
            )
        except DomainError as exc:
            log.warning("cds.check_unavailable", hook=hook, problem=exc.slug)
            return {"cards": [unavailable_card(exc.title + ".")]}
        except Exception as exc:  # noqa: BLE001 (never surface errors to the EHR as silence)
            log.error("cds.check_failed", hook=hook, error_type=type(exc).__name__)
            return {"cards": [unavailable_card("An internal error occurred.")]}
        focus = None
        if hook == "order-select" and req.context.selections:
            focus = {f"draft:{s.split('/', 1)[-1]}" for s in req.context.selections}
        return {"cards": cards_for(state, res, focus)}

    @router.post(f"/cds-services/{SERVICE_SELECT}")
    async def order_select(
        req: HookRequest, request: Request, tenant: Annotated[str, Depends(cds_tenant)]
    ) -> dict[str, Any]:
        return await _run("order-select", req, request, tenant)

    @router.post(f"/cds-services/{SERVICE_SIGN}")
    async def order_sign(
        req: HookRequest, request: Request, tenant: Annotated[str, Depends(cds_tenant)]
    ) -> dict[str, Any]:
        return await _run("order-sign", req, request, tenant)

    async def _feedback(body: FeedbackRequest, request: Request, tenant: str) -> dict[str, Any]:
        state: AppState = request.app.state.som
        if state.sessions is None:
            raise DependencyUnavailableError("db", "Feedback store unavailable.")
        reasons = {r.code for r in state.policy.policy.prioritisation.override_reasons}
        stored = 0
        async with state.sessions() as session, session.begin():
            await persistence.set_tenant(session, tenant)
            for item in body.feedback:
                try:
                    found = await persistence.load_finding(session, uuid.UUID(item.card))
                except ValueError:
                    found = None
                if found is None:
                    continue  # summary / unavailable cards have no finding
                finding, run = found
                code = None
                comment = None
                if item.outcome == "overridden":
                    reason = (item.overrideReason or {}).get("reason") or {}
                    code = reason.get("code") if reason.get("code") in reasons else "other"
                    comment = (item.overrideReason or {}).get("userComment")
                await persistence.record_action(
                    session,
                    tenant_id=tenant,
                    finding=finding,
                    patient_ref=run.patient_ref,
                    user_id=run.requested_by,
                    department=run.department,
                    action="override" if item.outcome == "overridden" else "accept",
                    reason_code=code,
                    comment=comment[:2000] if isinstance(comment, str) else None,
                    at=state.clock(),
                )
                stored += 1
        if not stored:
            raise NotFoundError("No feedback item referenced a known card.")
        return {"stored": stored}

    @router.post(f"/cds-services/{SERVICE_SELECT}/feedback")
    async def feedback_select(
        body: FeedbackRequest, request: Request, tenant: Annotated[str, Depends(cds_tenant)]
    ) -> dict[str, Any]:
        return await _feedback(body, request, tenant)

    @router.post(f"/cds-services/{SERVICE_SIGN}/feedback")
    async def feedback_sign(
        body: FeedbackRequest, request: Request, tenant: Annotated[str, Depends(cds_tenant)]
    ) -> dict[str, Any]:
        return await _feedback(body, request, tenant)

    return router
