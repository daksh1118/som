"""Retention purge: delete data past its retention period (``docs/compliance/data-retention.md``).

    python -m services.ops.retention --tenants t1,t2              # dry run: counts only
    python -m services.ops.retention --tenants t1,t2 --execute    # delete

Periods come from ``SOM_RETENTION__*`` settings and are **unset (off) by default**: nothing is
deleted until the hospital's legal and records team sets them. The job connects with
``SOM_RETENTION__DATABASE_URL``, a login in ``som_retention`` (migration 0006). It is the only
role the append-only triggers let delete, and only inside a transaction that sets
``app.retention_purge``.

Per tenant (row-level security applies), in batches, oldest first:

* check runs started before the cutoff, with their findings, clinician actions, FHIR outbox rows
  and idempotency records;
* FHIR outbox rows delivered before their own cutoff;
* idempotency records created before their own cutoff.

Every executed batch appends a ``retention.purged`` event (cutoffs and counts, no identifiers of
deleted rows) to the tenant's audit hash chain in the same transaction. The audit chain itself
is never purged here.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, Delete, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.agent_api import audit, persistence
from services.agent_api.db_models import (
    CheckRunRow,
    ClinicianActionRow,
    FhirOutboxRow,
    FindingRow,
    IdempotencyRow,
)
from services.common.config import DatabaseSettings, RetentionSettings, get_settings
from services.common.db import create_engine, session_factory
from services.common.logs import configure_logging, get_logger

log = get_logger(__name__)


@dataclass
class PurgeReport:
    """What was (or, in a dry run, would be) deleted for one tenant."""

    tenant: str
    executed: bool
    check_run_cutoff: str | None = None
    check_runs: int = 0
    findings: int = 0
    actions: int = 0
    outbox: int = 0
    idempotency: int = 0


def _cutoff(now: dt.datetime, days: int | None) -> dt.datetime | None:
    return None if days is None else now - dt.timedelta(days=days)


async def _delete(session: AsyncSession, stmt: Delete) -> int:
    """Execute a DELETE and return the number of rows removed."""
    result = cast("CursorResult[Any]", await session.execute(stmt))
    return int(result.rowcount or 0)


async def _begin(session: AsyncSession, tenant: str) -> None:
    await persistence.set_tenant(session, tenant)
    await session.execute(text("SELECT set_config('app.retention_purge', 'on', true)"))


async def _purge_check_runs(
    factory: async_sessionmaker[AsyncSession], tenant: str, cutoff: dt.datetime, batch: int,
    report: PurgeReport, *, execute: bool, now: dt.datetime,
) -> None:
    """Delete expired check runs and everything that depends on them, one batch per transaction."""
    while True:
        async with factory() as session, session.begin():
            await _begin(session, tenant)
            ids = list(
                (
                    await session.scalars(
                        select(CheckRunRow.id).where(CheckRunRow.started_at < cutoff)
                        .order_by(CheckRunRow.started_at).limit(batch)
                    )
                ).all()
            )
            if not ids:
                return
            finding_ids = select(FindingRow.id).where(FindingRow.check_run_id.in_(ids))
            if not execute:
                report.check_runs = int(await session.scalar(
                    select(func.count()).select_from(CheckRunRow).where(CheckRunRow.started_at < cutoff)) or 0)
                report.findings = int(await session.scalar(
                    select(func.count()).select_from(FindingRow).join(
                        CheckRunRow, FindingRow.check_run_id == CheckRunRow.id).where(CheckRunRow.started_at < cutoff)
                ) or 0)
                report.actions = int(await session.scalar(
                    select(func.count()).select_from(ClinicianActionRow).join(
                        FindingRow, ClinicianActionRow.finding_id == FindingRow.id).join(
                        CheckRunRow, FindingRow.check_run_id == CheckRunRow.id).where(CheckRunRow.started_at < cutoff)
                ) or 0)
                return
            actions = await _delete(
                session, delete(ClinicianActionRow).where(ClinicianActionRow.finding_id.in_(finding_ids))
            )
            findings = await _delete(session, delete(FindingRow).where(FindingRow.check_run_id.in_(ids)))
            outbox = await _delete(session, delete(FhirOutboxRow).where(FhirOutboxRow.check_run_id.in_(ids)))
            idem = await _delete(session, delete(IdempotencyRow).where(IdempotencyRow.check_run_id.in_(ids)))
            runs = await _delete(session, delete(CheckRunRow).where(CheckRunRow.id.in_(ids)))
            await audit.append(
                session, tenant,
                {"type": "retention.purged", "scope": "check_runs", "cutoff": cutoff.isoformat(),
                 "check_runs": runs, "findings": findings, "actions": actions, "outbox": outbox, "idempotency": idem},
                now, shard_key=uuid.uuid4().hex,
            )
            report.check_runs += runs
            report.findings += findings
            report.actions += actions
            report.outbox += outbox
            report.idempotency += idem
            log.info("retention.batch", scope="check_runs", rows=runs)


async def _purge_simple(
    factory: async_sessionmaker[AsyncSession], tenant: str, scope: str, cutoff: dt.datetime,
    *, execute: bool, now: dt.datetime,
) -> int:
    """Delivered outbox rows or idempotency records older than ``cutoff``."""
    async with factory() as session, session.begin():
        await _begin(session, tenant)
        cond: tuple[ColumnElement[bool], ...]
        if scope == "outbox":
            cond = (FhirOutboxRow.sent_at.is_not(None), FhirOutboxRow.sent_at < cutoff)
            table: type[FhirOutboxRow] | type[IdempotencyRow] = FhirOutboxRow
        else:
            cond = (IdempotencyRow.created_at < cutoff,)
            table = IdempotencyRow
        if not execute:
            return int(await session.scalar(select(func.count()).select_from(table).where(*cond)) or 0)
        n = await _delete(session, delete(table).where(*cond))
        if n:
            await audit.append(session, tenant, {"type": "retention.purged", "scope": scope,
                                                  "cutoff": cutoff.isoformat(), "rows": n},
                               now, shard_key=uuid.uuid4().hex)
        return n


async def purge(
    factory: async_sessionmaker[AsyncSession],
    tenants: list[str],
    settings: RetentionSettings,
    *,
    execute: bool,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> list[PurgeReport]:
    """Apply the configured retention periods to each tenant. Unset periods are skipped."""
    now = clock()
    reports = []
    for tenant in tenants:
        report = PurgeReport(tenant=tenant, executed=execute)
        cutoff = _cutoff(now, settings.check_runs_days)
        if cutoff is not None:
            report.check_run_cutoff = cutoff.isoformat()
            await _purge_check_runs(factory, tenant, cutoff, settings.batch_size, report, execute=execute, now=now)
        out_cut = _cutoff(now, settings.outbox_delivered_days)
        if out_cut is not None:
            report.outbox += await _purge_simple(factory, tenant, "outbox", out_cut, execute=execute, now=now)
        idem_cut = _cutoff(now, settings.idempotency_days)
        if idem_cut is not None:
            report.idempotency += await _purge_simple(
                factory, tenant, "idempotency", idem_cut, execute=execute, now=now
            )
        reports.append(report)
    return reports


def main(argv: list[str] | None = None) -> int:  # pragma: no cover (process entrypoint; purge() is tested)
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tenants", required=True, help="comma-separated tenant ids")
    parser.add_argument("--execute", action="store_true", help="delete (default: dry run, counts only)")
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.telemetry.log_level, json_output=settings.telemetry.log_json,
                      hash_key=settings.telemetry.patient_id_hash_key.get_secret_value())
    r = settings.retention
    if r.database_url is None:
        print("SOM_RETENTION__DATABASE_URL is not set", file=sys.stderr)  # noqa: T201
        return 2
    if r.check_runs_days is None and r.outbox_delivered_days is None and r.idempotency_days is None:
        print("no retention period is configured: nothing to do", file=sys.stderr)  # noqa: T201
        return 0
    audit.configure_shards(settings.database.audit_chain_shards)
    engine = create_engine(DatabaseSettings(url=r.database_url))

    async def run() -> list[PurgeReport]:
        try:
            return await purge(session_factory(engine), [t for t in args.tenants.split(",") if t], r,
                               execute=args.execute)
        finally:
            await engine.dispose()

    for rep in asyncio.run(run()):
        print(json.dumps(asdict(rep)))  # noqa: T201
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
