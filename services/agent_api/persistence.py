"""Check-run persistence (S9): check_run + findings + FHIR outbox + audit entry, in one transaction."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from services.agent_api import audit
from services.agent_api.db_models import CheckRunRow, FhirOutboxRow, FindingRow, IdempotencyRow
from services.agent_api.fhir_out import check_bundle
from services.rule_engine.inputs import EngineInput
from services.rule_engine.results import EngineResult


async def set_tenant(session: AsyncSession, tenant_id: str) -> None:
    """Bind the transaction to a tenant for row-level security (``SET LOCAL app.tenant_id``)."""
    await session.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})


async def save_check_run(
    session: AsyncSession,
    *,
    check_run_id: uuid.UUID,
    tenant_id: str,
    patient_ref: str,
    user_id: str,
    trigger: str,
    inp: EngineInput,
    result: EngineResult,
    response: dict[str, Any],
    started_at: dt.datetime,
    duration_ms: int,
) -> None:
    """Persist everything needed to reproduce and audit the check."""
    session.add(
        CheckRunRow(
            id=check_run_id,
            tenant_id=tenant_id,
            patient_ref=patient_ref,
            requested_by=user_id,
            trigger=trigger,
            input_hash=result.input_hash,
            input_snapshot=inp.model_dump(mode="json"),
            engine_version=result.engine_version,
            policy_version=result.policy_version,
            policy_checksum=result.policy_checksum,
            kb_release_id=result.kb_release_id,
            kb_version=result.kb_version,
            kb_checksum=result.kb_checksum,
            started_at=started_at,
            duration_ms=duration_ms,
            status="complete" if result.complete else "incomplete",
            result_json=response,
        )
    )
    await session.flush()
    labels = {m.entry_id: m.activity.value for m in inp.medications}
    for f in result.findings:
        session.add(
            FindingRow(
                id=uuid.uuid5(check_run_id, f.id),
                tenant_id=tenant_id,
                check_run_id=check_run_id,
                finding_key=f.id,
                check_code=f.check_code.value,
                kind=f.kind,
                severity=f.severity.value,
                tier=None,
                ingredients=list(f.ingredient_ids),
                evidence_labels={m.entry_id: labels.get(m.entry_id, m.activity.value) for m in f.medicines},
                payload_json=f.model_dump(mode="json"),
            )
        )
    session.add(
        FhirOutboxRow(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            check_run_id=check_run_id,
            bundle_json=check_bundle(check_run_id, tenant_id, patient_ref, user_id, started_at, result),
        )
    )
    await session.flush()
    await audit.append(
        session,
        tenant_id,
        {
            "type": "check.performed",
            "check_run_id": str(check_run_id),
            "patient_ref": patient_ref,
            "user": user_id,
            "trigger": trigger,
            "input_hash": result.input_hash,
            "engine_version": result.engine_version,
            "policy_checksum": result.policy_checksum,
            "kb_release_id": result.kb_release_id,
            "status": "complete" if result.complete else "incomplete",
            "findings": len(result.findings),
        },
        started_at,
    )


async def load_check_run(session: AsyncSession, check_run_id: uuid.UUID) -> CheckRunRow | None:
    """Fetch a run visible under the current tenant (RLS)."""
    return await session.get(CheckRunRow, check_run_id)


async def record_read(
    session: AsyncSession, tenant_id: str, check_run_id: uuid.UUID, patient_ref: str, user_id: str, at: dt.datetime
) -> None:
    """Audit a read of a stored result."""
    await audit.append(
        session,
        tenant_id,
        {"type": "check.read", "check_run_id": str(check_run_id), "patient_ref": patient_ref, "user": user_id},
        at,
    )


async def find_idempotent(session: AsyncSession, tenant_id: str, user_id: str, key: str) -> IdempotencyRow | None:
    """Durable idempotency lookup."""
    return await session.scalar(
        select(IdempotencyRow).where(
            IdempotencyRow.tenant_id == tenant_id, IdempotencyRow.user_id == user_id, IdempotencyRow.key == key
        )
    )


async def save_idempotent(
    session: AsyncSession, tenant_id: str, user_id: str, key: str, request_hash: str, check_run_id: uuid.UUID
) -> None:
    """Durable idempotency record (same transaction as the run)."""
    session.add(
        IdempotencyRow(
            tenant_id=tenant_id, user_id=user_id, key=key, request_hash=request_hash, check_run_id=check_run_id
        )
    )
    await session.flush()
