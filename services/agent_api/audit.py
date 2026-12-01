"""Tamper-evident audit log: an append-only hash chain per tenant (``app.audit_chain``).

``entry_hash = SHA-256(prev_hash ‖ canonical_json({seq, tenant, at, event}))``

* Each tenant has ``shards`` independent linear chains (``shard`` column; default 1 in code,
  16 in deployment). An entry's shard is derived from its ``shard_key`` (e.g. the check id).
  Appends are serialised per (tenant, shard) with a transaction-scoped advisory lock, so each
  chain stays linear under concurrency while one tenant's checks don't all queue on one lock
  (Phase 8 load test: a single per-tenant chain capped a hospital's check throughput).
* Moving an entry to another shard, deleting or editing it breaks the linkage of its shard,
  so tamper evidence is unchanged. :func:`verify_chain` verifies every shard.
* Patient references never enter the chain in clear: ``patient_ref`` in an event is replaced by
  ``patient`` = ``pid:`` + HMAC(patient_ref) under the patient-id key (secret store). Investigators
  with the key find a patient's entries (:func:`patient_pseudonym`); after the patient's check runs
  are erased (``services/ops/retention.py``), the immutable chain holds no direct identifier.
* The genesis ``prev_hash`` is 64 zeros.
* Rows can't be updated or deleted (trigger). Any edit made by bypassing the trigger
  breaks every later hash, and :func:`verify_chain` reports where.
* Events hold identifiers and outcomes, never clinical free text.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from services.agent_api.db_models import AuditChainRow
from services.common.hashing import canonical_json, pseudonymise, sha256_hex

GENESIS = "0" * 64
_shards = 1
_pseudonym_key = "dev-only-not-secret-change-me"  # replaced at start-up (build_state); production refuses the default


def configure_pseudonym_key(key: str) -> None:
    """Set the key used to pseudonymise patient references in audit events (process-wide)."""
    global _pseudonym_key  # noqa: PLW0603 (process configuration)
    _pseudonym_key = key


def patient_pseudonym(patient_ref: str) -> str:
    """The value stored in audit events for ``patient_ref`` (for investigations)."""
    return "pid:" + pseudonymise(patient_ref, _pseudonym_key)


def configure_shards(n: int) -> None:
    """Set the number of chains per tenant for new appends (process-wide, at start-up)."""
    global _shards  # noqa: PLW0603 (process configuration)
    if not 1 <= n <= 1024:
        raise ValueError("audit chain shards must be between 1 and 1024")
    _shards = n


def shard_of(shard_key: str, shards: int) -> int:
    """Stable shard for a key (SHA-256, so not influenced by hash randomisation)."""
    if shards == 1:
        return 0
    return int.from_bytes(hashlib.sha256(shard_key.encode()).digest()[:8], "big") % shards


def entry_hash(prev_hash: str, seq: int, tenant_id: str, at: dt.datetime, event: Mapping[str, Any]) -> str:
    """Hash of one chain entry."""
    return sha256_hex(prev_hash + canonical_json({"seq": seq, "tenant": tenant_id, "at": at, "event": dict(event)}))


async def append(
    session: AsyncSession,
    tenant_id: str,
    event: Mapping[str, Any],
    at: dt.datetime,
    *,
    shard_key: str | None = None,
) -> AuditChainRow:
    """Append an event to one of the tenant's chains (inside the caller's transaction).

    Call it last in the transaction: the (tenant, shard) lock is held until commit.
    """
    if "patient_ref" in event:
        event = {k: v for k, v in event.items() if k != "patient_ref"} | {
            "patient": patient_pseudonym(str(event["patient_ref"]))
        }
    shard = shard_of(shard_key or uuid.uuid4().hex, _shards)
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('audit_chain:' || :t || ':' || :s))"),
        {"t": tenant_id, "s": str(shard)},
    )
    prev = await session.scalar(
        select(AuditChainRow.entry_hash)
        .where(AuditChainRow.tenant_id == tenant_id, AuditChainRow.shard == shard)
        .order_by(AuditChainRow.seq.desc())
        .limit(1)
    )
    seq = int(await session.scalar(select(func.nextval("app.audit_chain_seq_seq"))) or 0)
    prev_hash = prev or GENESIS
    row = AuditChainRow(
        seq=seq,
        tenant_id=tenant_id,
        shard=shard,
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
    shards: int = 1


async def verify_chain(session: AsyncSession, tenant_id: str) -> ChainReport:
    """Recompute every hash of every one of the tenant's chains, each in order."""
    rows = (
        await session.scalars(
            select(AuditChainRow)
            .where(AuditChainRow.tenant_id == tenant_id)
            .order_by(AuditChainRow.shard, AuditChainRow.seq)
        )
    ).all()
    prev: dict[int, str] = {}
    for row in rows:
        expected = prev.get(row.shard, GENESIS)
        if row.prev_hash != expected:
            return ChainReport(len(rows), False, row.seq, "prev_hash does not link to the previous entry", len(prev))
        if row.entry_hash != entry_hash(row.prev_hash, row.seq, row.tenant_id, row.at, row.event_json):
            return ChainReport(len(rows), False, row.seq, "entry_hash does not match its content", len(prev))
        prev[row.shard] = row.entry_hash
    return ChainReport(len(rows), True, shards=max(len(prev), 1))
