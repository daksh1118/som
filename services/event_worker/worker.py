"""Event worker: background rechecks (S1 events), cache invalidation, FHIR outbox delivery.

On ``med.dispensed`` / ``lab.resulted`` / ``allergy.updated``:

1. **Deduplicate** by event id (Redis SET NX): consumers are idempotent under
   at-least-once delivery.
2. **Invalidate** the patient's cached FHIR context.
3. **Recheck** the active list as a system principal (no drafts), with the event id as
   the idempotency key.
4. **Notify only on new or worsened** findings. The baseline is the previous recheck's
   ``{suppression_key: final_severity}`` for the patient (Redis, falling back to the
   latest stored check run). With no baseline, everything counts as new
   (``baseline_known=false``) and notification errs towards telling the clinician.
5. Publish ``check.completed``.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from knowledge_base.domain import Severity
from services.agent_api import persistence
from services.agent_api.db_models import CheckRunRow
from services.agent_api.fhir_out import send_pending
from services.agent_api.schemas import CheckOptions, CheckRequest, CheckResponse
from services.agent_api.workflow import AppState, CheckWorkflow
from services.common import metrics
from services.common.auth import Principal, Role
from services.common.errors import DomainError
from services.common.hashing import pseudonymise
from services.common.logs import get_logger
from services.context.fhir_client import FHIRClient
from services.event_worker.bus import Bus
from services.event_worker.events import RECHECK_TOPICS, CheckCompleted, Event, Topic
from services.rule_engine.prioritise import Tier

log = get_logger(__name__)
WORKER_USER = "system:event-worker"
_VISIBLE = {Tier.INTERRUPTIVE.value, Tier.PASSIVE.value, Tier.INFO.value}


def _baseline_key(state: AppState, tenant: str, patient_ref: str) -> str:
    hashed = pseudonymise(patient_ref, state.settings.telemetry.patient_id_hash_key.get_secret_value())
    return f"baseline:v1:{tenant}:{hashed}"


def snapshot(res: CheckResponse) -> dict[str, str]:
    """``{suppression_key: final_severity}`` of visible findings (worst per key)."""
    out: dict[str, str] = {}
    for a in res.alerts:
        if a.tier.value not in _VISIBLE:
            continue
        prev = out.get(a.suppression_key)
        if prev is None or Severity(a.final_severity).rank < Severity(prev).rank:
            out[a.suppression_key] = a.final_severity.value
    return out


def new_or_worsened(baseline: dict[str, str], current: dict[str, str]) -> list[str]:
    """Keys that are new, or more severe than in the baseline."""
    return sorted(
        k for k, sev in current.items() if k not in baseline or Severity(sev).rank < Severity(baseline[k]).rank
    )


class EventWorker:
    """Consumes recheck-triggering events and publishes ``check.completed``."""

    def __init__(self, state: AppState, bus: Bus) -> None:
        self._s = state
        self._bus = bus

    async def _baseline(self, tenant: str, patient_ref: str) -> dict[str, str] | None:
        try:
            raw = await self._s.cache.get(_baseline_key(self._s, tenant, patient_ref))
            if raw is not None:
                parsed: dict[str, str] = json.loads(raw)
                return parsed
        except Exception as exc:  # noqa: BLE001
            log.warning("worker.baseline_cache_unavailable", error_type=type(exc).__name__)
        if self._s.sessions is None:
            return None
        try:
            async with self._s.sessions() as session, session.begin():
                await persistence.set_tenant(session, tenant)
                row = await session.scalar(
                    select(CheckRunRow)
                    .where(CheckRunRow.patient_ref == patient_ref)
                    .order_by(CheckRunRow.started_at.desc())
                    .limit(1)
                )
                if row is None:
                    return {}
                return snapshot(CheckResponse.model_validate(row.result_json))
        except Exception as exc:  # noqa: BLE001
            log.warning("worker.baseline_db_unavailable", error_type=type(exc).__name__)
            return None

    async def handle(self, event: Event) -> CheckCompleted | None:
        """Process one event. Returns the published result, or None if skipped/duplicate."""
        if event.topic not in RECHECK_TOPICS:
            return None
        try:
            fresh = await self._s.cache.set_if_absent(
                f"evt:v1:{event.id}", "1", self._s.settings.redis.idempotency_ttl_s
            )
        except Exception:  # noqa: BLE001 (no dedupe store → rely on workflow idempotency key)
            fresh = True
        if not fresh:
            log.info("worker.duplicate_event", topic=event.topic.value)
            metrics.EVENTS.labels(event=event.topic.value, outcome="duplicate").inc()
            return None
        await self._s.context.invalidate(event.tenant_id, event.patient_ref)
        baseline = await self._baseline(event.tenant_id, event.patient_ref)
        principal = Principal(user_id=WORKER_USER, tenant_id=event.tenant_id, roles=frozenset({Role.SYSTEM}))
        try:
            res = await CheckWorkflow(self._s).run(
                principal,
                CheckRequest(patient_ref=event.patient_ref, options=CheckOptions()),
                f"evt:{event.id}",
                trigger=f"event:{event.topic.value}",
            )
        except DomainError as exc:
            log.warning("worker.recheck_failed", topic=event.topic.value, problem=exc.slug)
            metrics.EVENTS.labels(event=event.topic.value, outcome="failed").inc()
            return None
        current = snapshot(res)
        changed = new_or_worsened(baseline or {}, current)
        try:
            await self._s.cache.set(
                _baseline_key(self._s, event.tenant_id, event.patient_ref),
                json.dumps(current),
                self._s.settings.redis.idempotency_ttl_s,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("worker.baseline_write_failed", error_type=type(exc).__name__)
        key_by_finding = {a.finding_id: a.suppression_key for a in res.alerts}
        out = CheckCompleted(
            id=f"cc:{event.id}",
            tenant_id=event.tenant_id,
            patient_ref=event.patient_ref,
            check_id=res.id,
            cause_event_id=event.id,
            notify=bool(changed),
            new_or_worsened=tuple(f for f, k in key_by_finding.items() if k in set(changed)),
            baseline_known=baseline is not None,
            occurred_at=self._s.clock(),
        )
        await self._bus.publish(Topic.CHECK_COMPLETED.value, event.patient_ref, out)
        lag = (self._s.clock() - event.occurred_at).total_seconds()
        metrics.RECHECK_LAG.labels(event=event.topic.value).observe(max(lag, 0.0))
        metrics.EVENTS.labels(event=event.topic.value, outcome="rechecked").inc()
        return out

    async def run(self) -> None:
        """Consume until cancelled. Malformed messages are logged and skipped (never crash the loop)."""
        async for _topic, raw in self._bus.consume([t.value for t in RECHECK_TOPICS]):
            try:
                await self.handle(Event.model_validate_json(raw))
            except ValidationError:
                log.warning("worker.malformed_event")
            except Exception as exc:  # noqa: BLE001
                log.error("worker.handler_failed", error_type=type(exc).__name__)


async def flush_outbox(state: AppState, fhir: FHIRClient, tenants: list[str], limit: int = 50) -> dict[str, Any]:
    """Send pending FHIR bundles for each tenant (RLS: one tenant per transaction)."""
    sent: dict[str, Any] = {}
    if state.sessions is None:
        return sent
    for tenant in tenants:
        async with state.sessions() as session, session.begin():
            await persistence.set_tenant(session, tenant)
            sent[tenant] = await send_pending(session, fhir, limit=limit, now=state.clock())
    return sent
