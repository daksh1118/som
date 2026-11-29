"""Check workflow as an explicit state machine (S1–S9; S7 tiering and S8 explanations come later).

    TRIGGER → PARSE → CONTEXT → NORMALISE/RECONCILE → EVALUATE → RESPOND(+PERSIST)

Every transition is traced (OpenTelemetry span per step, PHI-safe attributes) and timed.
A failure in a step either degrades the run explicitly or ends it with a typed error:

* KB not loaded → ``KBNotLoadedError`` (503 "Medication safety check unavailable");
* FHIR down / budget exceeded / access unverifiable → drafts-only check + banner;
* DB down at persistence → result still returned, ``persisted=false`` + banner. Prescribing
  is never blocked by this service.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from knowledge_base.memory import InMemoryKB
from knowledge_base.registry import KBRegistry
from services.agent_api import persistence
from services.agent_api.schemas import (
    CheckRequest,
    CheckResponse,
    DraftNormalisation,
    DraftOrder,
    KBStamp,
    MedicineView,
    StepTrace,
)
from services.common.auth import CLINICAL_ROLES, Principal, Role, can_access_patient, require_any_role
from services.common.config import Settings
from services.common.errors import AuthorizationError, ConflictError, DependencyUnavailableError, NotFoundError
from services.common.hashing import content_hash
from services.common.logs import get_logger
from services.common.tracing import WorkflowStep, step_span
from services.context.access import CareRelationshipResolver
from services.context.assemble import AssembledContext, assemble
from services.context.cache import Cache
from services.context.fhir_client import FHIRNotFoundError
from services.context.service import ContextService, FetchedContext
from services.normalizer.models import NormalisationResult
from services.normalizer.normaliser import Normaliser, NormaliserConfig
from services.normalizer.routes import route_from
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import (
    ActivityLabel,
    AllergyHistory,
    DoseInstruction,
    EngineInput,
    MedicationEntry,
    PatientContext,
)
from services.rule_engine.policy import LoadedPolicy
from services.rule_engine.results import EngineResult

log = get_logger(__name__)

BANNER_SYNTHETIC = "SYNTHETIC KNOWLEDGE BASE — NOT FOR CLINICAL USE."
BANNER_HISTORY = "Patient history unavailable — only the draft orders were checked."
BANNER_ACCESS = "Access to patient history could not be verified — only the draft orders were checked."
BANNER_INCOMPLETE = "Some checks were not performed or only partly performed — see the check list."
BANNER_NOT_RECORDED = "This result could not be recorded; it cannot be retrieved later."
REQUESTER_ROLES = frozenset({*CLINICAL_ROLES, Role.SYSTEM})


@dataclass
class AppState:
    """Shared dependencies (constructed once per process; tests inject fakes)."""

    settings: Settings
    registry: KBRegistry
    policy: LoadedPolicy
    context: ContextService
    access: CareRelationshipResolver
    cache: Cache
    sessions: async_sessionmaker[AsyncSession] | None
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)
    _normalisers: dict[str, Normaliser] = field(default_factory=dict)

    def normaliser(self, kb: InMemoryKB) -> Normaliser:
        """Normaliser for this KB release (rebuilt when the release changes)."""
        n = self._normalisers.get(kb.info.checksum)
        if n is None:
            self._normalisers.clear()
            n = Normaliser(kb, NormaliserConfig.from_thresholds(self.settings.thresholds))
            self._normalisers[kb.info.checksum] = n
        return n


class _Trace:
    def __init__(self) -> None:
        self.steps: list[StepTrace] = []

    def add(self, step: WorkflowStep, t0: float, outcome: str) -> None:
        self.steps.append(StepTrace(step=step.value, ms=round((time.perf_counter() - t0) * 1000, 2), outcome=outcome))


def draft_entry(order: DraftOrder, res: NormalisationResult, kb: InMemoryKB) -> MedicationEntry:
    """Draft order + normalisation → engine entry (route: order → product route → 'unknown')."""
    route = route_from(None, order.route) if order.route else None
    if route is None and res.product_id and res.product_id in kb.products:
        route = kb.products[res.product_id].route.value
    return MedicationEntry(
        entry_id=f"draft:{order.id}",
        display=order.text or order.code or order.id,
        activity=ActivityLabel.DRAFT,
        resolution=res.status,
        product_id=res.product_id,
        components=res.components,
        route=route or "unknown",
        dosage=DoseInstruction(
            dose=order.dose,
            timing=order.timing,
            as_needed=order.as_needed,
            max_administrations_per_day=order.max_administrations_per_day,
        ),
        replaces=order.replaces,
    )


def _drafts_only_context() -> PatientContext:
    return PatientContext(history_available=False, labs_available=False, allergy_history=AllergyHistory.UNAVAILABLE)


class CheckWorkflow:
    """Runs one check end to end."""

    def __init__(self, state: AppState) -> None:
        self._s = state

    async def _context(
        self, principal: Principal, req: CheckRequest, kb: InMemoryKB, as_of: dt.datetime, banners: list[str]
    ) -> tuple[AssembledContext | None, str]:
        """S3 + S5. Returns (context or None for drafts-only, ABAC outcome label)."""
        if not req.options.include_history:
            return None, "not_requested"
        fetched: FetchedContext = await self._s.context.get(principal.tenant_id, req.patient_ref, as_of)
        if fetched.patient is None:
            banners.append(BANNER_HISTORY)
            return None, "skipped_no_patient_data"
        if not principal.has_role(Role.SYSTEM):
            try:
                access = await self._s.access.resolve(principal, req.patient_ref, fetched.patient)
            except DependencyUnavailableError:
                banners.append(BANNER_ACCESS)
                return None, "unverifiable"
            if not can_access_patient(principal, access):
                raise AuthorizationError("Caller has no care relationship with this patient.")
        grace = self._s.settings.thresholds.dispense_grace_period.value
        assembled = assemble(fetched, kb, self._s.normaliser(kb), as_of, Decimal(grace))
        if not assembled.patient.history_available:
            banners.append(BANNER_HISTORY)
        banners.extend(assembled.warnings)
        return assembled, "granted"

    async def run(self, principal: Principal, req: CheckRequest, idempotency_key: str) -> CheckResponse:
        """Execute the workflow. Raises typed domain errors only."""
        require_any_role(principal, REQUESTER_ROLES)
        trace = _Trace()
        started = self._s.clock()
        t_start = time.perf_counter()
        hk = self._s.settings.telemetry.patient_id_hash_key.get_secret_value()
        request_hash = content_hash(req.model_dump(mode="python"))

        # S1 trigger: idempotency
        t0 = time.perf_counter()
        with step_span(WorkflowStep.S1_TRIGGER, hk, {"patient_ref": req.patient_ref, "drafts": len(req.draft_orders)}):
            replay = await self._replay(principal, idempotency_key, request_hash)
        trace.add(WorkflowStep.S1_TRIGGER, t0, "replay" if replay else "new")
        if replay is not None:
            return replay

        kb = self._s.registry.current()  # KBNotLoadedError → 503 "Medication safety check unavailable"
        as_of = req.options.as_of or started
        banners: list[str] = []

        # S2 parse + S4 normalise drafts
        t0 = time.perf_counter()
        normaliser = self._s.normaliser(kb)
        with step_span(WorkflowStep.S2_PARSE, hk):
            results = [normaliser.resolve(text=o.text, code=o.code, strength=o.strength) for o in req.draft_orders]
            drafts = [draft_entry(o, r, kb) for o, r in zip(req.draft_orders, results, strict=True)]
        trace.add(WorkflowStep.S2_PARSE, t0, f"{len(drafts)} drafts")

        # S3 context + S5 reconcile
        t0 = time.perf_counter()
        with step_span(WorkflowStep.S3_CONTEXT, hk, {"patient_ref": req.patient_ref}):
            try:
                assembled, access = await self._context(principal, req, kb, as_of, banners)
            except FHIRNotFoundError as exc:
                raise NotFoundError("Patient not found.") from exc
        trace.add(WorkflowStep.S3_CONTEXT, t0, access)

        history = assembled.history if assembled else ()
        patient = assembled.patient if assembled else _drafts_only_context()
        draft_ids = {d.entry_id for d in drafts}
        inp = EngineInput(
            as_of=as_of, medications=(*drafts, *(h for h in history if h.entry_id not in draft_ids)), patient=patient
        )

        # S6 evaluate
        t0 = time.perf_counter()
        with step_span(WorkflowStep.S6_EVALUATE, hk, {"medications": len(inp.medications)}):
            result = evaluate(inp, kb, self._s.policy)
        trace.add(WorkflowStep.S6_EVALUATE, t0, f"{len(result.findings)} findings")

        # S9 respond + persist
        check_id = uuid.uuid4()
        if kb.info.synthetic:
            banners.insert(0, BANNER_SYNTHETIC)
        if not result.complete:
            banners.append(BANNER_INCOMPLETE)
        response = self._response(check_id, result, inp, req, results, banners, persisted=True, trace=trace)
        t0 = time.perf_counter()
        with step_span(WorkflowStep.S9_RESPOND, hk):
            persisted, response = await self._persist(
                principal, req, idempotency_key, request_hash, check_id, inp, result, response, started, t_start, access
            )
        trace.add(WorkflowStep.S9_RESPOND, t0, "persisted" if persisted else "not_persisted")
        return response.model_copy(update={"workflow": tuple(trace.steps)})

    # ------------------------------------------------------------------ helpers

    def _response(
        self,
        check_id: uuid.UUID,
        result: EngineResult,
        inp: EngineInput,
        req: CheckRequest,
        norm: list[NormalisationResult],
        banners: list[str],
        *,
        persisted: bool,
        trace: _Trace,
    ) -> CheckResponse:
        return CheckResponse(
            id=str(check_id),
            status="complete" if result.complete else "incomplete",
            may_state_no_problems=result.may_state_no_problems,
            banners=tuple(dict.fromkeys(banners)),
            as_of=inp.as_of,
            input_hash=result.input_hash,
            engine_version=result.engine_version,
            policy_version=result.policy_version,
            policy_checksum=result.policy_checksum,
            kb=KBStamp(
                release_id=result.kb_release_id,
                version=result.kb_version,
                checksum=result.kb_checksum,
                synthetic=result.kb_synthetic,
            ),
            normalisation=tuple(
                DraftNormalisation(
                    draft_id=o.id,
                    status=r.status,
                    method=r.method,
                    confidence=r.confidence,
                    product_id=r.product_id,
                    ingredient_ids=tuple(sorted({c.ingredient_id for c in r.components})),
                    candidates=r.candidates,
                    notes=r.notes,
                )
                for o, r in zip(req.draft_orders, norm, strict=True)
            ),
            medications=tuple(
                MedicineView(
                    entry_id=m.entry_id,
                    display=m.display,
                    activity=m.activity,
                    evidence=tuple(sorted(m.evidence)),
                    resolution=m.resolution,
                    ingredient_ids=m.ingredient_ids,
                )
                for m in inp.medications
            ),
            checks=result.checks,
            findings=result.findings,
            persisted=persisted,
            workflow=tuple(trace.steps),
        )

    def _idem_key(self, principal: Principal, key: str) -> str:
        return f"idem:v1:{principal.tenant_id}:{principal.user_id}:{key}"

    async def _replay(self, principal: Principal, key: str, request_hash: str) -> CheckResponse | None:
        """Return the stored response for a repeated key; 409 if the key was used for a different body."""
        stored: dict[str, Any] | None = None
        try:
            raw = await self._s.cache.get(self._idem_key(principal, key))
            if raw is not None:
                stored = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            log.warning("idempotency.cache_unavailable", error_type=type(exc).__name__)
        if stored is None and self._s.sessions is not None:
            try:
                async with self._s.sessions() as session, session.begin():
                    await persistence.set_tenant(session, principal.tenant_id)
                    row = await persistence.find_idempotent(session, principal.tenant_id, principal.user_id, key)
                    if row is not None:
                        stored = {"hash": row.request_hash, "check_id": str(row.check_run_id)}
            except Exception as exc:  # noqa: BLE001
                log.warning("idempotency.db_unavailable", error_type=type(exc).__name__)
        if stored is None:
            return None
        if stored["hash"] != request_hash:
            raise ConflictError("Idempotency-Key was already used with a different request body.")
        body = await self._load_result(principal.tenant_id, uuid.UUID(stored["check_id"]))
        return CheckResponse.model_validate({**body, "replayed": True}) if body is not None else None

    async def _load_result(self, tenant_id: str, check_id: uuid.UUID) -> dict[str, Any] | None:
        if self._s.sessions is None:
            return None
        async with self._s.sessions() as session, session.begin():
            await persistence.set_tenant(session, tenant_id)
            row = await persistence.load_check_run(session, check_id)
            return dict(row.result_json) if row is not None else None

    async def _persist(
        self,
        principal: Principal,
        req: CheckRequest,
        key: str,
        request_hash: str,
        check_id: uuid.UUID,
        inp: EngineInput,
        result: EngineResult,
        response: CheckResponse,
        started: dt.datetime,
        t_start: float,
        access: str,
    ) -> tuple[bool, CheckResponse]:
        if self._s.sessions is None:
            return False, self._unrecorded(response)
        duration = int((time.perf_counter() - t_start) * 1000)
        body = response.model_dump(mode="json", exclude={"workflow"})
        try:
            async with self._s.sessions() as session, session.begin():
                await persistence.set_tenant(session, principal.tenant_id)
                await persistence.save_check_run(
                    session,
                    check_run_id=check_id,
                    tenant_id=principal.tenant_id,
                    patient_ref=req.patient_ref,
                    user_id=principal.user_id,
                    trigger="rest",
                    inp=inp,
                    result=result,
                    response=body,
                    started_at=started,
                    duration_ms=duration,
                )
                await persistence.save_idempotent(
                    session, principal.tenant_id, principal.user_id, key, request_hash, check_id
                )
        except IntegrityError:
            # A concurrent request with the same key won the race: return its result.
            replay = await self._replay(principal, key, request_hash)
            if replay is not None:
                return True, replay
            return False, self._unrecorded(response)
        except Exception as exc:  # noqa: BLE001 (DB down must not block prescribing)
            log.error("check.persist_failed", error_type=type(exc).__name__, abac=access)
            return False, self._unrecorded(response)
        try:
            await self._s.cache.set(
                self._idem_key(principal, key),
                json.dumps({"hash": request_hash, "check_id": str(check_id)}),
                self._s.settings.redis.idempotency_ttl_s,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("idempotency.cache_write_failed", error_type=type(exc).__name__)
        return True, response

    @staticmethod
    def _unrecorded(response: CheckResponse) -> CheckResponse:
        return response.model_copy(update={"persisted": False, "banners": (*response.banners, BANNER_NOT_RECORDED)})
