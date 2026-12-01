"""Retention purge against PostgreSQL: deletes only what is expired, only through the purge path."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from services.agent_api import audit, persistence
from services.agent_api.app import get_principal
from services.agent_api.db_models import AuditChainRow, CheckRunRow, ClinicianActionRow, FindingRow, RiskShadowScoreRow
from services.common.config import RetentionSettings
from services.ops.retention import erase_patient, export_patient, purge
from services.risk_model import compare
from services.risk_model.shadow import ShadowScorer
from tests.fhir_fake import AS_OF, FakeFHIR
from tests.integration.conftest import DB_URL
from tests.unit.test_api import DOCTOR, body, build, draft
from tests.unit.test_risk_model import hand_model

TENANT = f"t-ret-{uuid.uuid4().hex[:6]}"
PRINCIPAL = DOCTOR.model_copy(update={"tenant_id": TENANT})


@pytest.fixture
async def purge_engine(migrated: None, owner_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    """A login that is a member of som_retention (not a superuser), as the CronJob uses."""
    async with owner_engine.begin() as conn:
        await conn.execute(text(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'som_purger') THEN "
            "CREATE ROLE som_purger LOGIN PASSWORD 'purge-test-only' IN ROLE som_retention; END IF; END $$;"
        ))
    url = re.sub(r"//[^@]*@", "//som_purger:purge-test-only@", str(DB_URL), count=1)
    eng = create_async_engine(url, poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
async def owner_engine(migrated: None) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(str(DB_URL), poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
def seeded(owner_engine: AsyncEngine) -> int:
    """Two check runs for TENANT (one with an override), written through the app as som_app."""
    app_engine = create_async_engine(str(DB_URL), poolclass=NullPool,
                                     connect_args={"server_settings": {"role": "som_app"}})
    tc, state = build(FakeFHIR())
    state.sessions = async_sessionmaker(app_engine, expire_on_commit=False)
    state.risk = ShadowScorer(hand_model(), lambda: state.sessions)
    tc.app.dependency_overrides[get_principal] = lambda: PRINCIPAL  # type: ignore[attr-defined]
    with tc:  # shutdown drains the background shadow saves
        r1 = tc.post("/v1/checks", json=body(draft("d1", "Synbrufen 400")), headers={"Idempotency-Key": "r1"}).json()
        tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers={"Idempotency-Key": "r2"})
        fid = uuid.uuid5(uuid.UUID(r1["id"]), r1["findings"][0]["id"])  # stored finding row id
        act = tc.post(f"/v1/findings/{fid}/actions", json={"action": "accept"}, headers={"Idempotency-Key": "a1"})
        assert act.status_code == 200, act.text
    return 2


async def _count(
    engine: AsyncEngine,
    model: type[CheckRunRow] | type[FindingRow] | type[ClinicianActionRow] | type[RiskShadowScoreRow],
) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(select(func.count()).select_from(model).where(model.tenant_id == TENANT)) or 0)


async def test_dry_run_counts_and_execute_deletes(
    seeded: int, owner_engine: AsyncEngine, purge_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(purge_engine, expire_on_commit=False)
    settings = RetentionSettings(check_runs_days=5, outbox_delivered_days=1, idempotency_days=1, batch_size=1)
    later = lambda: AS_OF + dt.timedelta(days=10)  # noqa: E731

    (dry,) = await purge(factory, [TENANT], settings, execute=False, clock=later)
    assert dry.check_runs == seeded and dry.findings > 0 and dry.actions == 1 and not dry.executed
    assert await _count(owner_engine, CheckRunRow) == seeded  # nothing deleted

    (kept,) = await purge(factory, [TENANT], RetentionSettings(check_runs_days=30), execute=True, clock=later)
    assert kept.check_runs == 0 and await _count(owner_engine, CheckRunRow) == seeded  # not yet expired

    (done,) = await purge(factory, [TENANT], settings, execute=True, clock=later)
    assert done.check_runs == seeded and done.actions == 1 and done.findings == dry.findings
    assert done.shadow_scores == seeded
    for model in (CheckRunRow, FindingRow, ClinicianActionRow, RiskShadowScoreRow):
        assert await _count(owner_engine, model) == 0

    async with async_sessionmaker(owner_engine)() as s, s.begin():
        events = (await s.scalars(select(AuditChainRow.event_json).where(AuditChainRow.tenant_id == TENANT))).all()
        purged = [e for e in events if e["type"] == "retention.purged"]
        assert sum(e.get("check_runs", 0) for e in purged) == seeded  # batch_size=1 → one event per batch
        assert all("patient" not in str(e) for e in purged)
        assert (await audit.verify_chain(s, TENANT)).valid  # the audit chain is intact and still verifies


async def test_guards(seeded: int, owner_engine: AsyncEngine, purge_engine: AsyncEngine) -> None:
    app_engine = create_async_engine(str(DB_URL), poolclass=NullPool,
                                     connect_args={"server_settings": {"role": "som_app"}})
    try:
        # The app role has no DELETE privilege at all, purge setting or not.
        with pytest.raises(DBAPIError, match="permission denied"):
            async with app_engine.begin() as conn:
                await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
                await conn.execute(text("SELECT set_config('app.retention_purge', 'on', true)"))
                await conn.execute(text("DELETE FROM app.check_run"))
    finally:
        await app_engine.dispose()
    # The purge role can't delete without explicitly entering purge mode.
    with pytest.raises(DBAPIError, match="append-only"):
        async with purge_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
            await conn.execute(text("DELETE FROM app.clinician_action"))
    # Nobody can update a check run, not even in purge mode.
    with pytest.raises(DBAPIError):
        async with purge_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
            await conn.execute(text("SELECT set_config('app.retention_purge', 'on', true)"))
            await conn.execute(text("UPDATE app.check_run SET status = 'x'"))
    # The audit chain is never deletable through the purge path.
    with pytest.raises(DBAPIError):
        async with purge_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
            await conn.execute(text("SELECT set_config('app.retention_purge', 'on', true)"))
            await conn.execute(text("DELETE FROM app.audit_chain"))
    async with async_sessionmaker(owner_engine)() as s, s.begin():
        await persistence.set_tenant(s, TENANT)
        assert (await audit.verify_chain(s, TENANT)).valid


async def test_comparison_report_reads_saved_shadow_scores(seeded: int, owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        runs = (await conn.scalars(
            select(RiskShadowScoreRow.check_run_id).where(RiskShadowScoreRow.tenant_id == TENANT)
        )).all()
    assert len(runs) >= seeded
    outcomes = {run: i % 2 for i, run in enumerate(runs[1:])} | {uuid.uuid4(): 1}  # one unscored, one unknown
    app_engine = create_async_engine(str(DB_URL), poolclass=NullPool,
                                     connect_args={"server_settings": {"role": "som_app"}})
    try:
        factory = async_sessionmaker(app_engine, expire_on_commit=False)
        ((records, source),) = await compare.from_shadow(factory, TENANT, outcomes)
        assert source.model_id == hand_model().model_id and source.kind == "saved shadow scores"
        assert len(records) == len(runs) - 1 and all(r.at is not None for r in records)
        assert source.shadow_without_outcome == 1 and source.outcomes_without_shadow == 1
        report = compare.build(records, source)
        assert report["period"] is not None and any("Few cases" in w for w in report["warnings"])
        assert await compare.from_shadow(factory, "t-other-tenant", outcomes) == []  # row-level security
        later = AS_OF + dt.timedelta(days=3650)
        assert await compare.from_shadow(factory, TENANT, outcomes, since=later) == []
    finally:
        await app_engine.dispose()


async def test_patient_export_and_erasure(seeded: int, owner_engine: AsyncEngine, purge_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(purge_engine, expire_on_commit=False)
    ref = "Patient/p1"

    exported = await export_patient(factory, TENANT, ref)
    assert len(exported["check_runs"]) == seeded
    assert any(r["actions"] for r in exported["check_runs"])  # the accept is included
    assert all(len(r["shadow_risk_scores"]) == 1 for r in exported["check_runs"])  # one shadow score per run
    assert await _count(owner_engine, RiskShadowScoreRow) == seeded

    dry = await erase_patient(factory, TENANT, ref, execute=False)
    assert dry.check_runs == seeded and await _count(owner_engine, CheckRunRow) == seeded
    assert dry.shadow_scores == seeded
    assert (await erase_patient(factory, TENANT, "Patient/someone-else", execute=True)).check_runs == 0

    done = await erase_patient(factory, TENANT, ref, execute=True, batch=1)
    assert done.check_runs == dry.check_runs == seeded and done.actions == dry.actions >= 1
    for model in (CheckRunRow, FindingRow, ClinicianActionRow):
        assert await _count(owner_engine, model) == 0
    assert (await export_patient(factory, TENANT, ref))["check_runs"] == []

    async with async_sessionmaker(owner_engine)() as s, s.begin():
        events = (await s.scalars(select(AuditChainRow.event_json).where(AuditChainRow.tenant_id == TENANT))).all()
        assert events and "Patient/" not in str(events)  # no raw patient reference anywhere in the chain
        erased = [e for e in events if e["type"] == "retention.erased"]
        assert sum(e["check_runs"] for e in erased) == seeded
        assert {e["patient"] for e in erased} == {audit.patient_pseudonym(ref)}
        assert any(e["type"] == "patient.exported" for e in events)
        assert (await audit.verify_chain(s, TENANT)).valid
