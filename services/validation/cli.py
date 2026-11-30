"""``som-study``: validation-study export and scoring.

    som-study export --db-url <auditor URL> --tenant t1 --since 2026-01-01 --until 2026-04-01 --out study/
    som-study score --out study/

``export`` writes ``cases.jsonl`` (de-identified cases), ``review.csv`` (one row per SOM finding,
for reviewers A and B and adjudication), ``missed.csv`` (header only: problems the reviewers find
that SOM did not report), and ``manifest.json`` (counts, versions, method). The pseudonymisation
key is random and discarded unless ``--key-file`` is given. ``score`` reads the completed sheets
and writes ``metrics.json``.

The export reads through RLS as the given tenant; use an auditor database login.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import dataclasses
import datetime as dt
import json
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from services.agent_api import persistence
from services.agent_api.db_models import CheckRunRow, ClinicianActionRow, FindingRow
from services.validation.study import (
    MISSED_COLUMNS,
    REVIEW_COLUMNS,
    CohortTooSmallError,
    FindingRecord,
    RunRecord,
    deidentify,
    review_rows,
    score,
)


async def fetch(
    db_url: str, tenant: str, since: dt.datetime, until: dt.datetime
) -> list[tuple[RunRecord, list[FindingRecord]]]:
    """Check runs in [since, until) with findings and actions, read under the tenant's RLS."""
    engine = create_async_engine(db_url)
    try:
        async with engine.connect() as conn, conn.begin():
            from sqlalchemy.ext.asyncio import AsyncSession  # noqa: PLC0415

            session = AsyncSession(bind=conn)
            await persistence.set_tenant(session, tenant)
            runs = (
                await session.scalars(
                    select(CheckRunRow)
                    .where(CheckRunRow.started_at >= since, CheckRunRow.started_at < until)
                    .order_by(CheckRunRow.started_at)
                )
            ).all()
            out: list[tuple[RunRecord, list[FindingRecord]]] = []
            for r in runs:
                rows = (await session.scalars(select(FindingRow).where(FindingRow.check_run_id == r.id))).all()
                acts = (
                    await session.execute(
                        select(ClinicianActionRow.finding_id, ClinicianActionRow.action,
                               ClinicianActionRow.override_reason_code)
                        .where(ClinicianActionRow.finding_id.in_([f.id for f in rows]))
                        .order_by(ClinicianActionRow.at)
                    )
                ).all() if rows else []
                by_finding: dict[object, list[tuple[str, str | None]]] = {}
                for fid, action, reason in acts:
                    by_finding.setdefault(fid, []).append((action, reason))
                out.append(
                    (
                        RunRecord(
                            id=str(r.id), patient_ref=r.patient_ref, started_at=r.started_at, status=r.status,
                            engine_version=r.engine_version, kb_version=r.kb_version,
                            policy_version=r.policy_version, input_snapshot=r.input_snapshot, result=r.result_json,
                        ),
                        [
                            FindingRecord(
                                finding_key=f.finding_key, payload=f.payload_json, tier=f.tier,
                                final_severity=f.final_severity, actions=tuple(by_finding.get(f.id, ())),
                            )
                            for f in rows
                        ],
                    )
                )
            await session.close()
            return out
    finally:
        await engine.dispose()


def _write_csv(path: Path, columns: Sequence[str], rows: Sequence[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(columns))
        w.writeheader()
        w.writerows(rows)


def _date(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s).replace(tzinfo=dt.UTC) if "T" not in s else dt.datetime.fromisoformat(s)


def export(args: argparse.Namespace) -> int:
    """Export a de-identified cohort and blank review sheets."""
    key_file = Path(args.key_file) if args.key_file else None
    key = key_file.read_bytes() if key_file and key_file.exists() else secrets.token_bytes(32)
    if key_file and not key_file.exists():
        key_file.write_bytes(key)  # operator chose to keep linkage (e.g. follow-up exports)
    runs = asyncio.run(fetch(args.db_url, args.tenant, _date(args.since), _date(args.until)))
    try:
        cases = deidentify(args.tenant, runs, key, min_patients=args.min_patients)
    except CohortTooSmallError as exc:
        print(f"refused: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "cases.jsonl").open("w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(json.dumps(c, ensure_ascii=False, sort_keys=True) + "\n")
    _write_csv(out / "review.csv", REVIEW_COLUMNS, review_rows(cases))
    _write_csv(out / "missed.csv", MISSED_COLUMNS, [])
    manifest = {
        "exported_at_utc_date": dt.datetime.now(dt.UTC).date().isoformat(),
        "patients": len({c["patient"] for c in cases}),
        "cases": len(cases),
        "findings": sum(len(c["findings"]) for c in cases),
        "versions": sorted({json.dumps(c["versions"], sort_keys=True) for c in cases}),
        "method": "allow-list de-identification (services/validation/study.py); keyed pseudonyms; relative days",
        "linkage_key_kept": bool(args.key_file),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest))  # noqa: T201
    return 0


def score_cmd(args: argparse.Namespace) -> int:
    """Score completed review sheets."""
    out = Path(args.out)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    with (out / "review.csv").open(encoding="utf-8") as fh:
        review = list(csv.DictReader(fh))
    with (out / "missed.csv").open(encoding="utf-8") as fh:
        missed = list(csv.DictReader(fh))
    m = score(review, missed, patients=manifest["patients"], cases=manifest["cases"])
    (out / "metrics.json").write_text(json.dumps(dataclasses.asdict(m), indent=2), encoding="utf-8")
    print(json.dumps(dataclasses.asdict(m)))  # noqa: T201
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(prog="som-study", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--db-url", required=True)
    e.add_argument("--tenant", required=True)
    e.add_argument("--since", required=True)
    e.add_argument("--until", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--min-patients", type=int, default=20)
    e.add_argument("--key-file", help="keep the pseudonymisation key here (enables linkage across exports)")
    s = sub.add_parser("score")
    s.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    return export(args) if args.cmd == "export" else score_cmd(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
