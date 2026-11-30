"""Check-run persistence (S9): check_run + findings + FHIR outbox + audit entry, in one transaction."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from services.agent_api import audit
from services.agent_api.db_models import CheckRunRow, ClinicianActionRow, FhirOutboxRow, FindingRow, IdempotencyRow
from services.agent_api.fhir_out import check_bundle
from services.rule_engine.inputs import EngineInput
from services.rule_engine.prioritise import Alert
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
    alerts: tuple[Alert, ...] = (),
    department: str | None = None,
    idempotency: tuple[str, str] | None = None,
) -> None:
    """Persist everything needed to reproduce and audit the check (incl. S7 tiers).

    ``idempotency``: (key, request_hash) to record durably in the same transaction. The audit
    append is the transaction's last statement, so the tenant's chain lock is held only for
    the append and the commit (per-tenant throughput depends on it).
    """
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
            department=department,
        )
    )
    await session.flush()
    labels = {m.entry_id: m.activity.value for m in inp.medications}
    by_id = {a.finding_id: a for a in alerts}
    for f in result.findings:
        alert = by_id.get(f.id)
        session.add(
            FindingRow(
                id=uuid.uuid5(check_run_id, f.id),
                tenant_id=tenant_id,
                check_run_id=check_run_id,
                finding_key=f.id,
                check_code=f.check_code.value,
                kind=f.kind,
                severity=f.severity.value,
                tier=alert.tier.value if alert else None,
                final_severity=alert.final_severity.value if alert else None,
                suppression_key=alert.suppression_key if alert else None,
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
    if idempotency is not None:
        session.add(
            IdempotencyRow(
                tenant_id=tenant_id,
                user_id=user_id,
                key=idempotency[0],
                request_hash=idempotency[1],
                check_run_id=check_run_id,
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
        shard_key=str(check_run_id),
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


async def recent_override_keys(session: AsyncSession, patient_ref: str, user_id: str, since: dt.datetime) -> set[str]:
    """Suppression keys this clinician overrode for this patient since ``since`` (tenant via RLS)."""
    rows = await session.scalars(
        select(FindingRow.suppression_key)
        .join(ClinicianActionRow, ClinicianActionRow.finding_id == FindingRow.id)
        .join(CheckRunRow, CheckRunRow.id == FindingRow.check_run_id)
        .where(
            ClinicianActionRow.action == "override",
            ClinicianActionRow.user_id == user_id,
            ClinicianActionRow.at >= since,
            CheckRunRow.patient_ref == patient_ref,
            FindingRow.suppression_key.is_not(None),
        )
    )
    return {k for k in rows if k}


async def load_finding(session: AsyncSession, finding_id: uuid.UUID) -> tuple[FindingRow, CheckRunRow] | None:
    """A finding with its check run (tenant via RLS)."""
    row = (
        await session.execute(
            select(FindingRow, CheckRunRow)
            .join(CheckRunRow, CheckRunRow.id == FindingRow.check_run_id)
            .where(FindingRow.id == finding_id)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def record_action(
    session: AsyncSession,
    *,
    tenant_id: str,
    finding: FindingRow,
    patient_ref: str,
    user_id: str,
    department: str | None,
    action: str,
    reason_code: str | None,
    comment: str | None,
    at: dt.datetime,
) -> uuid.UUID:
    """Store a clinician action and audit it (the comment is stored, never put in the audit event)."""
    action_id = uuid.uuid4()
    session.add(
        ClinicianActionRow(
            id=action_id,
            tenant_id=tenant_id,
            finding_id=finding.id,
            user_id=user_id,
            action=action,
            override_reason_code=reason_code,
            comment=comment,
            department=department,
            at=at,
        )
    )
    await session.flush()
    await audit.append(
        session,
        tenant_id,
        {
            "type": f"finding.{action}",
            "finding_id": str(finding.id),
            "check_run_id": str(finding.check_run_id),
            "patient_ref": patient_ref,
            "user": user_id,
            "reason": reason_code,
            "check_code": finding.check_code,
            "kind": finding.kind,
        },
        at,
    )
    return action_id


async def override_analytics(session: AsyncSession, since: dt.datetime, until: dt.datetime) -> list[dict[str, Any]]:
    """Per rule and department: alerts shown (interruptive/passive), overrides, accepts, override rate.

    Shown alerts are attributed to the requesting clinician's department; actions to the actor's.
    """
    shown = (
        await session.execute(
            select(
                FindingRow.check_code,
                FindingRow.kind,
                CheckRunRow.department,
                func.count().label("shown"),
                func.sum(case((FindingRow.tier == "interruptive", 1), else_=0)).label("interruptive"),
            )
            .join(CheckRunRow, CheckRunRow.id == FindingRow.check_run_id)
            .where(
                CheckRunRow.started_at >= since,
                CheckRunRow.started_at <= until,
                FindingRow.tier.in_(("interruptive", "passive")),
            )
            .group_by(FindingRow.check_code, FindingRow.kind, CheckRunRow.department)
        )
    ).all()
    acted = (
        await session.execute(
            select(
                FindingRow.check_code,
                FindingRow.kind,
                ClinicianActionRow.department,
                ClinicianActionRow.action,
                func.count().label("n"),
            )
            .join(FindingRow, FindingRow.id == ClinicianActionRow.finding_id)
            .where(ClinicianActionRow.at >= since, ClinicianActionRow.at <= until)
            .group_by(FindingRow.check_code, FindingRow.kind, ClinicianActionRow.department, ClinicianActionRow.action)
        )
    ).all()
    table: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    for code, kind, dept, n, interruptive in shown:
        table[(code, kind, dept)] = {
            "check_code": code,
            "kind": kind,
            "department": dept,
            "shown": int(n),
            "interruptive": int(interruptive or 0),
            "override": 0,
            "accept": 0,
            "modify": 0,
        }
    for code, kind, dept, action, n in acted:
        row = table.setdefault(
            (code, kind, dept),
            {
                "check_code": code,
                "kind": kind,
                "department": dept,
                "shown": 0,
                "interruptive": 0,
                "override": 0,
                "accept": 0,
                "modify": 0,
            },
        )
        row[action] += int(n)
    for row in table.values():
        decided = row["override"] + row["accept"] + row["modify"]
        row["override_rate"] = round(row["override"] / decided, 4) if decided else None
    return sorted(table.values(), key=lambda r: (r["check_code"], r["kind"], r["department"] or ""))
