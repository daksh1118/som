"""Tamper-evident audit log: an append-only hash chain per tenant (``app.audit_chain``).

``entry_hash = SHA-256(prev_hash ‖ canonical_json({seq, tenant, at, event}))``

* Appends are serialised per tenant with a transaction-scoped advisory lock, so the
  chain stays linear under concurrency.
* The genesis ``prev_hash`` is 64 zeros.
* Rows can't be updated or deleted (trigger). Any edit made by bypassing the trigger
  breaks every later hash, and :func:`verify_chain` reports where.
* Events hold identifiers and outcomes, never clinical free text.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from services.agent_api.db_models import AuditChainRow
from services.common.hashing import canonical_json, sha256_hex

GENESIS = "0" * 64


def entry_hash(prev_hash: str, seq: int, tenant_id: str, at: dt.datetime, event: Mapping[str, Any]) -> str:
    """Hash of one chain entry."""
    return sha256_hex(prev_hash + canonical_json({"seq": seq, "tenant": tenant_id, "at": at, "event": dict(event)}))


async def append(session: AsyncSession, tenant_id: str, event: Mapping[str, Any], at: dt.datetime) -> AuditChainRow:
    """Append an event to the tenant's chain (inside the caller's transaction)."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('audit_chain:' || :t))"), {"t": tenant_id})
    prev = await session.scalar(
        select(AuditChainRow.entry_hash)
        .where(AuditChainRow.tenant_id == tenant_id)
        .order_by(AuditChainRow.seq.desc())
        .limit(1)
    )
    seq = int(await session.scalar(select(func.nextval("app.audit_chain_seq_seq"))) or 0)
    prev_hash = prev or GENESIS
    row = AuditChainRow(
        seq=seq,
        tenant_id=tenant_id,
        prev_hash=prev_hash,
        entry_hash=entry_hash(prev_hash, seq, tenant_id, at, event),
        event_json=dict(event),
        at=at,
    )
    session.add(row)
    await session.flush()
    return row


@dataclass(frozen=True, slots=True)
class ChainReport:
    """Outcome of a chain verification."""

    entries: int
    valid: bool
    first_bad_seq: int | None = None
    problem: str | None = None


async def verify_chain(session: AsyncSession, tenant_id: str) -> ChainReport:
    """Recompute every hash of the tenant's chain in order."""
    rows = (
        await session.scalars(
            select(AuditChainRow).where(AuditChainRow.tenant_id == tenant_id).order_by(AuditChainRow.seq)
        )
    ).all()
    prev = GENESIS
    for row in rows:
        if row.prev_hash != prev:
            return ChainReport(len(rows), False, row.seq, "prev_hash does not link to the previous entry")
        if row.entry_hash != entry_hash(row.prev_hash, row.seq, row.tenant_id, row.at, row.event_json):
            return ChainReport(len(rows), False, row.seq, "entry_hash does not match its content")
        prev = row.entry_hash
    return ChainReport(len(rows), True)
