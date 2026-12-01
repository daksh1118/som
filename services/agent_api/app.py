"""FastAPI application: ``/v1`` checks + normalise, health probes, RFC 9457 errors.

Run: ``uvicorn services.agent_api.app:create_app --factory`` (Gunicorn in deployment).
CDS Hooks routes, clinician actions, KB admin and analytics are added in Phase 4.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import text

from knowledge_base.memory import InMemoryKB
from knowledge_base.registry import KBRegistry, ReleaseWatcher
from knowledge_base.repository import KBReleaseRepository
from services.agent_api import audit, cds_hooks, persistence, routes_admin, routes_ui
from services.agent_api.deps import get_principal
from services.agent_api.schemas import (
    CheckRequest,
    CheckResponse,
    DictationResult,
    ExtractRequest,
    NormalizeRequest,
    ReadinessReport,
)
from services.agent_api.workflow import AppState, CheckWorkflow
from services.asr.client import AUDIO_TYPES, ASRUnavailableError, AudioTooLargeError, WhisperClient, media_type
from services.common import metrics
from services.common.auth import CLINICAL_ROLES, Principal, Role, TokenVerifier, can_access_patient, require_any_role
from services.common.breaker import CircuitBreaker
from services.common.config import Environment, Settings, get_settings
from services.common.db import create_engine, session_factory
from services.common.errors import (
    AuthorizationError,
    DependencyUnavailableError,
    DomainError,
    NotFoundError,
    ValidationFailedError,
)
from services.common.http import install_problem_handlers
from services.common.logs import configure_logging, get_logger
from services.common.tracing import configure_tracing
from services.context.access import FacilityResolver, FhirCareTeamResolver
from services.context.cache import RedisCache, redis_client
from services.context.fhir_client import FHIRClient
from services.context.service import ContextService
from services.context.terminology import TerminologyClient, TerminologyService
from services.llm_gateway.client import OpenAICompatibleClient
from services.llm_gateway.gateway import LLMGateway
from services.llm_gateway.models import ExplanationSource, ExtractionResult, Language
from services.llm_gateway.templates import template_explanation
from services.normalizer.models import NormalisationResult
from services.risk_model.model import ModelRejectedError
from services.risk_model.model import load as load_risk_model
from services.risk_model.shadow import ShadowScorer
from services.rule_engine.policy import load_policy, observation_codes
from services.rule_engine.prioritise import Tier
from services.rule_engine.version import ENGINE_VERSION

__all__ = ["build_state", "create_app", "get_principal", "start_kb"]

log = get_logger(__name__)
IDEMPOTENCY_HEADER = "Idempotency-Key"


def _state(request: Request) -> AppState:
    state: AppState = request.app.state.som
    return state


async def build_state(settings: Settings) -> tuple[AppState, list[Any]]:
    """Construct production dependencies. Returns (state, closables)."""
    settings.assert_safe_for_environment()
    audit.configure_shards(settings.database.audit_chain_shards)
    audit.configure_pseudonym_key(settings.telemetry.patient_id_hash_key.get_secret_value())
    policy = load_policy()
    registry = KBRegistry(allow_synthetic=settings.kb.allow_synthetic)
    engine = create_engine(settings.database)
    sessions = session_factory(engine)
    redis = redis_client(settings.redis)
    cache = RedisCache(redis, CircuitBreaker("redis", reset_after_s=settings.redis.breaker_reset_s))
    fhir = FHIRClient(settings.fhir, require_https=settings.environment is Environment.PRODUCTION)
    context = ContextService(
        fhir,
        cache,
        settings.fhir,
        ttl_s=settings.redis.context_ttl_s,
        hash_key=settings.telemetry.patient_id_hash_key.get_secret_value(),
        lab_loinc=lambda: observation_codes(policy, registry),
    )
    access = FhirCareTeamResolver(fhir) if settings.access.care_relationship == "fhir_careteam" else FacilityResolver()
    state = AppState(
        settings=settings,
        registry=registry,
        policy=policy,
        context=context,
        access=access,
        cache=cache,
        sessions=sessions,
    )
    state.fhir = fhir  # type: ignore[attr-defined]  # readiness probe
    llm_client = OpenAICompatibleClient(settings.llm) if settings.llm.base_url else None
    state.llm = LLMGateway(settings.llm, llm_client)
    closables: list[Any] = [fhir.aclose, redis.aclose, engine.dispose]
    state.risk = load_shadow_scorer(state, settings)
    if settings.asr.base_url:
        asr = WhisperClient(settings.asr)
        state.asr = asr
        closables.append(asr.aclose)
    term_client = TerminologyClient(settings.terminology) if settings.terminology.base_url else None
    state.terminology = TerminologyService(term_client, cache, settings.terminology)
    if term_client is not None:
        closables.append(term_client.aclose)
    if settings.database.kb_admin_url is not None:
        kb_engine = create_engine(settings.database.model_copy(update={"url": settings.database.kb_admin_url}))
        state.kb_sessions = session_factory(kb_engine)
        closables.append(kb_engine.dispose)
    return state, closables


def load_shadow_scorer(state: AppState, settings: Settings) -> ShadowScorer | None:
    """The shadow risk model, if configured. A bad model file is logged and skipped: never fatal."""
    path = settings.risk_model.path
    if path is None:
        metrics.RISK_MODEL_LOADED.set(0)
        return None
    try:
        model = load_risk_model(path, allow_synthetic=settings.risk_model.allow_synthetic)
    except ModelRejectedError as exc:
        metrics.RISK_MODEL_LOADED.set(0)
        log.error("risk_model.rejected", reason=str(exc))
        return None
    metrics.RISK_MODEL_LOADED.set(1)
    log.info("risk_model.loaded", model_id=model.model_id, synthetic=model.training.synthetic)
    return ShadowScorer(model, lambda: state.sessions)


async def start_kb(state: AppState, settings: Settings) -> asyncio.Task[None] | None:
    """Load the KB: from a directory once, or from the database with a release watcher (polling).

    Shared by the API and the event worker, so both always serve the active release.
    Returns the watcher task (cancel it on shutdown), or None in directory mode.
    """
    if settings.kb.source == "directory":
        state.registry.load_directory(settings.kb.bundle_dir)
        return None
    if state.sessions is None:
        return None
    repo = KBReleaseRepository(allow_synthetic=settings.kb.allow_synthetic)
    factory = state.sessions

    async def fetch() -> uuid.UUID | None:
        async with factory() as s:
            return await repo.active_release_id(s)

    async def build(rid: uuid.UUID) -> InMemoryKB:
        async with factory() as s:
            return InMemoryKB.from_bundle(await repo.load_bundle(s, rid), str(rid))

    watcher = ReleaseWatcher(state.registry, fetch, build, settings.kb.reload_poll_seconds)
    await watcher.refresh_once()
    return asyncio.create_task(watcher.run())


def create_app(state: AppState | None = None, verifier: TokenVerifier | None = None) -> FastAPI:  # noqa: PLR0915
    """Application factory. Tests pass ``state``; production builds it in the lifespan."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        closables: list[Any] = []
        watcher_task: asyncio.Task[None] | None = None
        if state is None:
            settings = get_settings()
            configure_logging(
                settings.telemetry.log_level,
                json_output=settings.telemetry.log_json,
                hash_key=settings.telemetry.patient_id_hash_key.get_secret_value(),
            )
            configure_tracing(settings.telemetry.service_name, settings.telemetry.otlp_endpoint, ENGINE_VERSION)
            built, closables = await build_state(settings)
            app.state.som = built
            app.state.verifier = verifier or TokenVerifier(settings.auth)
            app.state.cds_verifier = cds_hooks.CDSClientVerifier(settings.cds)
            watcher_task = await start_kb(built, settings)
        else:
            app.state.som = state
            app.state.verifier = verifier
            app.state.cds_verifier = getattr(app.state, "cds_verifier", None) or cds_hooks.CDSClientVerifier(
                state.settings.cds
            )
        yield
        if watcher_task is not None:
            watcher_task.cancel()
        if app.state.som.risk is not None:
            await app.state.som.risk.drain()
        for close in closables:
            await close()

    app = FastAPI(
        title="SOM Polypharmacy Safety Agent",
        version=ENGINE_VERSION,
        lifespan=lifespan,
        description="Clinical decision support for qualified clinicians. Identifies potential medication-related "
        "problems for review; does not diagnose, prescribe or replace clinical judgement.",
    )
    install_problem_handlers(app)
    app.add_middleware(metrics.MetricsMiddleware, root=lambda: app)

    @app.get("/metrics", include_in_schema=False)
    async def prometheus(request: Request) -> Response:
        """Prometheus exposition. In-cluster only: the ingress does not route it (NetworkPolicy)."""
        kb = _state(request).registry.status()
        metrics.KB_LOADED.set(1 if kb.loaded else 0)
        metrics.KB_SYNTHETIC.set(1 if kb.synthetic else 0)
        body, ctype = metrics.render()
        return Response(body, media_type=ctype)
    app.include_router(cds_hooks.build_router())
    app.include_router(routes_admin.build_router())
    app.include_router(routes_ui.build_router())

    @app.get("/health/live", tags=["health"])
    async def live() -> dict[str, str]:
        return {"status": "live"}

    @app.get("/health/ready", tags=["health"], response_model=ReadinessReport)
    async def ready(
        request: Request, scope: Annotated[Literal["full", "pod"], Query()] = "full"
    ) -> JSONResponse:
        """Readiness. ``full`` (default): KB loaded + FHIR reachable + DB reachable (monitoring, alerts).

        ``pod``: KB loaded only. This is the Kubernetes readiness probe: a pod with a KB can always
        answer, degraded if FHIR or the DB is down ("drafts only" banner, persisted=false). Taking
        every pod out of the Service during a FHIR outage would turn that degraded answer into a
        connection error at the EHR.
        """
        s = _state(request)
        kb = s.registry.status()
        components: dict[str, Any] = {
            "kb": {"ok": kb.loaded, "version": kb.version, "synthetic": kb.synthetic, "last_error": kb.last_error}
        }
        db_ok = False
        if s.sessions is not None:
            try:
                async with s.sessions() as session:
                    await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=1.0)
                db_ok = True
            except Exception:  # noqa: BLE001
                db_ok = False
        components["db"] = {"ok": db_ok}
        fhir = getattr(s, "fhir", None)
        fhir_ok = await fhir.capability() if fhir is not None else False
        components["fhir"] = {"ok": fhir_ok}
        ok = kb.loaded if scope == "pod" else kb.loaded and db_ok and fhir_ok
        return JSONResponse(
            status_code=200 if ok else 503,
            content=ReadinessReport(ready=ok, components=components).model_dump(mode="json"),
        )

    @app.post("/v1/checks", tags=["checks"], response_model=CheckResponse)
    async def create_check(
        body: CheckRequest,
        request: Request,
        principal: Annotated[Principal, Depends(get_principal)],
        idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER, max_length=128)] = None,
    ) -> CheckResponse:
        """Run a medication-safety check over draft orders + the patient's stored records."""
        if not idempotency_key:
            raise ValidationFailedError("Idempotency-Key header is required.")
        return await CheckWorkflow(_state(request)).run(principal, body, idempotency_key)

    async def load_authorised(s: AppState, principal: Principal, check_id: uuid.UUID) -> CheckResponse:
        """Stored result if the caller may read it (requester, auditor, or care relationship); audited."""
        require_any_role(principal, {*CLINICAL_ROLES, Role.AUDITOR})
        if s.sessions is None:
            raise DependencyUnavailableError("db", "Check results store unavailable.")
        async with s.sessions() as session, session.begin():
            await persistence.set_tenant(session, principal.tenant_id)
            row = await persistence.load_check_run(session, check_id)
            if row is None:
                raise NotFoundError("Check not found.")
            if row.requested_by != principal.user_id and not principal.has_role(Role.AUDITOR):
                fetched = await s.context.get(principal.tenant_id, row.patient_ref, s.clock())
                if fetched.patient is None:
                    raise DependencyUnavailableError("fhir", "Cannot verify access to this patient right now.")
                ctx = await s.access.resolve(principal, row.patient_ref, fetched.patient)
                if not can_access_patient(principal, ctx):
                    raise AuthorizationError("Caller has no care relationship with this patient.")
            await persistence.record_read(
                session, principal.tenant_id, check_id, row.patient_ref, principal.user_id, s.clock()
            )
            return CheckResponse.model_validate(row.result_json)

    @app.get("/v1/checks/{check_id}", tags=["checks"], response_model=CheckResponse)
    async def get_check(
        check_id: uuid.UUID, request: Request, principal: Annotated[Principal, Depends(get_principal)]
    ) -> CheckResponse:
        """Full stored result, including NOT_PERFORMED checks and reasons."""
        return await load_authorised(_state(request), principal, check_id)

    @app.get("/v1/checks/{check_id}/explanations", tags=["checks"])
    async def explanations(
        check_id: uuid.UUID,
        request: Request,
        principal: Annotated[Principal, Depends(get_principal)],
        language: Annotated[Language, Query()] = Language.EN,
    ) -> StreamingResponse:
        """Server-Sent Events: one ``explanation`` event per visible finding (interruptive first), then ``done``.

        Explanations are produced asynchronously (S8): verified LLM output, or the template fallback.
        """
        s = _state(request)
        res = await load_authorised(s, principal, check_id)
        try:
            kb: InMemoryKB | None = s.registry.current()
            gateway = s.gateway
        except DomainError:  # no KB lexicon to verify against -> templates only
            kb, gateway = None, LLMGateway(s.settings.llm, None)
        findings = {f.id: f for f in res.findings}
        order = {Tier.INTERRUPTIVE: 0, Tier.PASSIVE: 1, Tier.INFO: 2}
        visible = sorted(
            (a for a in res.alerts if a.tier in order and a.primary),
            key=lambda a: (order[a.tier], a.final_severity.rank, a.finding_id),
        )

        async def one(fid: str) -> str:
            f = findings[fid]
            t0 = time.perf_counter()
            exp = await gateway.explain(f, language, kb) if kb is not None else template_explanation(f, language)
            if exp.source is ExplanationSource.LLM:
                reason = "accepted"
            else:
                reason = "verifier_rejected" if exp.verifier_rejections else "llm_unavailable"
            metrics.EXPLANATIONS.labels(source=exp.source.value, reason=reason).inc()
            metrics.EXPLANATION_DURATION.labels(source=exp.source.value).observe(time.perf_counter() - t0)
            return "event: explanation\ndata: " + exp.model_dump_json() + "\n\n"

        async def stream() -> AsyncIterator[str]:
            tasks = [asyncio.create_task(one(a.finding_id)) for a in visible]
            try:
                for done in asyncio.as_completed(tasks):
                    yield await done
            finally:
                for t in tasks:
                    t.cancel()
            yield "event: done\ndata: " + json.dumps({"count": len(visible)}) + "\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        )

    @app.post("/v1/extract/medication-orders", tags=["extract"], response_model=ExtractionResult)
    async def extract_orders(
        body: ExtractRequest, request: Request, principal: Annotated[Principal, Depends(get_principal)]
    ) -> ExtractionResult:
        """Free text / transcript -> draft orders. Drafts always need the doctor's confirmation before a check."""
        require_any_role(principal, CLINICAL_ROLES)
        return await _extract(_state(request), body.text)

    @app.post(
        "/v1/extract/medication-orders/audio",
        tags=["extract"],
        response_model=DictationResult,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {t: {"schema": {"type": "string", "format": "binary"}} for t in sorted(AUDIO_TYPES)},
            }
        },
    )
    async def dictate_orders(
        request: Request,
        principal: Annotated[Principal, Depends(get_principal)],
        language: Annotated[Literal["en", "hi"] | None, Query()] = None,
    ) -> DictationResult:
        """Recorded dictation -> transcript + draft orders (optional; needs the self-hosted speech server).

        Answers 503 when dictation is off or the speech server is down: the doctor types instead.
        Audio is never stored; the transcript is returned for the doctor to read and correct.
        """
        require_any_role(principal, CLINICAL_ROLES)
        s = _state(request)
        try:
            content_type = media_type(request.headers.get("content-type"))
            if s.asr is None:
                raise ASRUnavailableError("Dictation is not enabled at this site. Type the order instead.")  # noqa: TRY301 (one metrics path)
            audio = await _read_limited(request, s.settings.asr.max_audio_bytes)
            if not audio:
                raise ValidationFailedError("The recording is empty.")
            transcript = await s.asr.transcribe(audio, content_type, language)
        except ASRUnavailableError:
            metrics.DICTATIONS.labels(outcome="disabled" if s.asr is None else "unavailable").inc()
            if s.asr is not None:
                metrics.degraded("asr", "type_instead")
            raise
        except DomainError:
            metrics.DICTATIONS.labels(outcome="rejected").inc()
            raise
        if not transcript:
            metrics.DICTATIONS.labels(outcome="rejected").inc()
            raise ValidationFailedError("No speech was recognised. Try again or type the order.")
        metrics.DICTATIONS.labels(outcome="transcribed").inc()
        return DictationResult(transcript=transcript, extraction=await _extract(s, transcript[:20_000]))

    async def _read_limited(request: Request, limit: int) -> bytes:
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            raise AudioTooLargeError(f"The recording is larger than {limit} bytes.")
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > limit:
                raise AudioTooLargeError(f"The recording is larger than {limit} bytes.")
        return bytes(buf)

    async def _extract(s: AppState, text_in: str) -> ExtractionResult:
        kb = s.registry.current()
        result = await s.gateway.extract_orders(text_in, s.normaliser(kb))
        ranked = [
            d.model_copy(update={"normalisation": await s.gateway.rank(d.order.drug_text, d.normalisation)})
            for d in result.drafts
        ]
        return result.model_copy(update={"drafts": tuple(ranked)})

    @app.post("/v1/normalize", tags=["normalise"], response_model=NormalisationResult)
    async def normalize(
        body: NormalizeRequest,
        request: Request,
        principal: Annotated[Principal, Depends(get_principal)],
        rank: Annotated[bool, Query()] = False,
    ) -> NormalisationResult:
        """Product text/code → KB candidates with confidence (for the UI's selection step)."""
        require_any_role(principal, {*CLINICAL_ROLES, Role.SYSTEM})
        s = _state(request)
        kb = s.registry.current()
        t0 = time.perf_counter()
        res = s.normaliser(kb).resolve(text=body.text, code=body.code, strength=body.strength)
        if rank and body.text:
            res = await s.gateway.rank(body.text, res)
        log.info("normalise.done", status=res.status.value, ms=round((time.perf_counter() - t0) * 1000, 2))
        return res

    return app
