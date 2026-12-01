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

Patient requests (DPDP Data Principal rights, on the hospital's instruction):

    python -m services.ops.retention --tenants t1 --export-patient Patient/123 --out p123.json
    python -m services.ops.retention --tenants t1 --erase-patient Patient/123 [--execute]

Erasure deletes the patient's check runs and dependants through the same purge path and records
``retention.erased``. Audit entries hold only a keyed pseudonym of the patient (``audit.py``).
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
from pathlib import Path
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
    RiskShadowScoreRow,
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
    shadow_scores: int = 0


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
    factory: async_sessionmaker[AsyncSession], tenant: str, where: ColumnElement[bool], batch: int,
    report: PurgeReport, *, execute: bool, now: dt.datetime, event: dict[str, Any],
) -> None:
    """Delete the selected check runs and everything that depends on them, one batch per transaction.

    ``event`` describes the selection in the audit entry (cutoff or pseudonymised patient), never ids.
    """
    while True:
        async with factory() as session, session.begin():
            await _begin(session, tenant)
            if not execute:
                runs_sel = select(CheckRunRow.id).where(where)
                n_runs = await session.scalar(select(func.count()).select_from(runs_sel.subquery()))
                report.check_runs = int(n_runs or 0)
                report.findings = int(await session.scalar(
                    select(func.count()).select_from(FindingRow).where(FindingRow.check_run_id.in_(runs_sel))) or 0)
                report.shadow_scores = int(await session.scalar(
                    select(func.count()).select_from(RiskShadowScoreRow).where(
                        RiskShadowScoreRow.check_run_id.in_(runs_sel))) or 0)
                report.actions = int(await session.scalar(
                    select(func.count()).select_from(ClinicianActionRow).where(ClinicianActionRow.finding_id.in_(
                        select(FindingRow.id).where(FindingRow.check_run_id.in_(runs_sel))))) or 0)
                return
            ids = list(
                (
                    await session.scalars(
                        select(CheckRunRow.id).where(where).order_by(CheckRunRow.started_at).limit(batch)
                    )
                ).all()
            )
            if not ids:
                return
            finding_ids = select(FindingRow.id).where(FindingRow.check_run_id.in_(ids))
            actions = await _delete(
                session, delete(ClinicianActionRow).where(ClinicianActionRow.finding_id.in_(finding_ids))
            )
            findings = await _delete(session, delete(FindingRow).where(FindingRow.check_run_id.in_(ids)))
            outbox = await _delete(session, delete(FhirOutboxRow).where(FhirOutboxRow.check_run_id.in_(ids)))
            idem = await _delete(session, delete(IdempotencyRow).where(IdempotencyRow.check_run_id.in_(ids)))
            shadow = await _delete(session, delete(RiskShadowScoreRow).where(RiskShadowScoreRow.check_run_id.in_(ids)))
            runs = await _delete(session, delete(CheckRunRow).where(CheckRunRow.id.in_(ids)))
            await audit.append(
                session, tenant,
                {**event, "check_runs": runs, "findings": findings, "actions": actions, "outbox": outbox,
                 "idempotency": idem, "shadow_scores": shadow},
                now, shard_key=uuid.uuid4().hex,
            )
            report.check_runs += runs
            report.findings += findings
            report.actions += actions
            report.outbox += outbox
            report.idempotency += idem
            report.shadow_scores += shadow
            log.info("retention.batch", scope=event.get("scope"), rows=runs)


async def erase_patient(
    factory: async_sessionmaker[AsyncSession],
    tenant: str,
    patient_ref: str,
    *,
    execute: bool,
    batch: int = 500,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> PurgeReport:
    """Erase one patient's check runs (with findings, actions, outbox, idempotency) on the hospital's instruction.

    Audit-chain entries stay (they are immutable) but hold only the keyed pseudonym of the patient,
    never the reference itself. The erasure is recorded as ``retention.erased``.
    TODO(legal-review): confirm that this satisfies erasure requests for this data.
    """
    report = PurgeReport(tenant=tenant, executed=execute)
    await _purge_check_runs(
        factory, tenant, CheckRunRow.patient_ref == patient_ref, batch, report, execute=execute, now=clock(),
        event={"type": "retention.erased", "scope": "patient", "patient_ref": patient_ref},
    )
    return report


async def export_patient(factory: async_sessionmaker[AsyncSession], tenant: str, patient_ref: str) -> dict[str, Any]:
    """Everything SOM stored about one patient (for an access request): runs, findings and actions."""
    async with factory() as session, session.begin():
        await persistence.set_tenant(session, tenant)
        runs = (await session.scalars(
            select(CheckRunRow).where(CheckRunRow.patient_ref == patient_ref).order_by(CheckRunRow.started_at))).all()
        out: list[dict[str, Any]] = []
        for r in runs:
            findings = (await session.scalars(select(FindingRow).where(FindingRow.check_run_id == r.id))).all()
            actions = (await session.scalars(select(ClinicianActionRow).where(
                ClinicianActionRow.finding_id.in_([f.id for f in findings])))).all() if findings else []
            shadow = (await session.scalars(
                select(RiskShadowScoreRow).where(RiskShadowScoreRow.check_run_id == r.id))).all()
            out.append({
                "check_run_id": str(r.id), "started_at": r.started_at.isoformat(), "status": r.status,
                "engine_version": r.engine_version, "kb_version": r.kb_version,
                "input": r.input_snapshot, "result": r.result_json,
                "actions": [{"finding_id": str(a.finding_id), "action": a.action,
                             "override_reason_code": a.override_reason_code, "comment": a.comment,
                             "at": a.at.isoformat()} for a in actions],
                "shadow_risk_scores": [{"model_id": x.model_id, "probability": x.probability, "band": x.band,
                                        "top_factors": x.top_factors, "at": x.created_at.isoformat()}
                                       for x in shadow],
            })
        await audit.append(session, tenant, {"type": "patient.exported", "patient_ref": patient_ref,
                                              "check_runs": len(out)}, dt.datetime.now(dt.UTC))
        return {"patient_ref": patient_ref, "tenant": tenant, "check_runs": out}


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
            await _purge_check_runs(
                factory, tenant, CheckRunRow.started_at < cutoff, settings.batch_size, report,
                execute=execute, now=now,
                event={"type": "retention.purged", "scope": "check_runs", "cutoff": cutoff.isoformat()},
            )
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


def main(argv: list[str] | None = None) -> int:  # pragma: no cover (process entrypoint; functions are tested)
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tenants", required=True, help="comma-separated tenant ids (one for patient requests)")
    parser.add_argument("--execute", action="store_true", help="delete (default: dry run, counts only)")
    parser.add_argument("--erase-patient", metavar="PATIENT_REF", help="erase one patient's data (e.g. Patient/123)")
    parser.add_argument("--export-patient", metavar="PATIENT_REF", help="export one patient's data (access request)")
    parser.add_argument("--out", help="file for --export-patient")
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.telemetry.log_level, json_output=settings.telemetry.log_json,
                      hash_key=settings.telemetry.patient_id_hash_key.get_secret_value())
    r = settings.retention
    if r.database_url is None:
        print("SOM_RETENTION__DATABASE_URL is not set", file=sys.stderr)  # noqa: T201
        return 2
    tenants = [t for t in args.tenants.split(",") if t]
    patient_request = args.erase_patient or args.export_patient
    if patient_request and len(tenants) != 1:
        print("a patient request needs exactly one tenant", file=sys.stderr)  # noqa: T201
        return 2
    if args.export_patient and not args.out:
        print("--export-patient needs --out", file=sys.stderr)  # noqa: T201
        return 2
    if not patient_request and r.check_runs_days is None and r.outbox_delivered_days is None \
            and r.idempotency_days is None:
        print("no retention period is configured: nothing to do", file=sys.stderr)  # noqa: T201
        return 0
    audit.configure_shards(settings.database.audit_chain_shards)
    audit.configure_pseudonym_key(settings.telemetry.patient_id_hash_key.get_secret_value())
    engine = create_engine(DatabaseSettings(url=r.database_url))

    async def run() -> list[dict[str, Any]]:
        factory = session_factory(engine)
        try:
            if args.export_patient:
                data = await export_patient(factory, tenants[0], args.export_patient)
                await asyncio.to_thread(
                    Path(args.out).write_text, json.dumps(data, indent=2, default=str), encoding="utf-8"
                )
                return [{"exported_check_runs": len(data["check_runs"]), "out": args.out}]
            if args.erase_patient:
                rep = await erase_patient(factory, tenants[0], args.erase_patient, execute=args.execute,
                                          batch=r.batch_size)
                return [asdict(rep)]
            return [asdict(x) for x in await purge(factory, tenants, r, execute=args.execute)]
        finally:
            await engine.dispose()

    for line in asyncio.run(run()):
        print(json.dumps(line))  # noqa: T201
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
