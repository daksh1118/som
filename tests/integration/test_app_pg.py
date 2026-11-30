"""/v1/checks persistence, RLS, append-only, audit chain, outbox, reproducibility (needs SOM_TEST_DATABASE_URL)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from knowledge_base.memory import InMemoryKB
from services.agent_api import audit, persistence
from services.agent_api.app import get_principal
from services.agent_api.db_models import CheckRunRow, FhirOutboxRow, FindingRow
from services.agent_api.fhir_out import send_pending
from services.common.auth import Principal, Role
from services.context.fhir_client import FHIRClient
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import EngineInput
from services.rule_engine.policy import load_policy
from tests.fhir_fake import AS_OF, FakeFHIR
from tests.integration.conftest import DB_URL
from tests.unit.test_api import DOCTOR, body, build, draft

OTHER_TENANT = Principal(
    user_id="u-x",
    tenant_id="t2",
    roles=frozenset({Role.DOCTOR}),
    facility_ids=frozenset({"f1"}),
    fhir_user="Practitioner/doc-1",
)
AUDITOR = Principal(user_id="aud", tenant_id="t1", roles=frozenset({Role.AUDITOR}))


@pytest.fixture
async def app_engine(migrated: None) -> AsyncIterator[AsyncEngine]:
    """Engine connecting as the non-owner application role, so RLS applies."""
    # NullPool: TestClient runs the app on its own event loop; pooled asyncpg connections must not cross loops.
    eng = create_async_engine(str(DB_URL), poolclass=NullPool, connect_args={"server_settings": {"role": "som_app"}})
    yield eng
    await eng.dispose()


@pytest.fixture
async def owner_engine(migrated: None) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(str(DB_URL), poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
def client(app_engine: AsyncEngine) -> Iterator[tuple[TestClient, FakeFHIR]]:
    fake = FakeFHIR()
    tc, state = build(fake)
    state.sessions = async_sessionmaker(app_engine, expire_on_commit=False)
    tc.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with tc:
        yield tc, fake


def key() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


def test_persist_get_replay_conflict(client: tuple[TestClient, FakeFHIR]) -> None:
    tc, _ = client
    h = key()
    req = body(draft("d1", "Synaspirin 75"))
    first = tc.post("/v1/checks", json=req, headers=h).json()
    assert first["persisted"] is True
    again = tc.post("/v1/checks", json=req, headers=h).json()
    assert again["replayed"] is True and again["id"] == first["id"]
    conflict = tc.post("/v1/checks", json=body(draft("d1", "Synfarin 5")), headers=h)
    assert conflict.status_code == 409
    got = tc.get(f"/v1/checks/{first['id']}").json()
    assert got["input_hash"] == first["input_hash"]
    assert [f["id"] for f in got["findings"]] == [f["id"] for f in first["findings"]]
    assert tc.get(f"/v1/checks/{uuid.uuid4()}").status_code == 404


def test_replay_and_conflict_when_redis_lost_the_key(client: tuple[TestClient, FakeFHIR]) -> None:
    """Redis miss + key already in the DB: the unique constraint still yields a replay or a 409."""
    tc, _ = client
    state = tc.app.state.som  # type: ignore[attr-defined]
    h = key()
    req = body(draft("d1", "Synaspirin 75"))
    first = tc.post("/v1/checks", json=req, headers=h).json()
    state.cache._data.clear()  # Redis restarted without persistence (InMemoryCache stands in)
    again = tc.post("/v1/checks", json=req, headers=h).json()
    assert again["replayed"] is True and again["id"] == first["id"] and again["persisted"] is True
    state.cache._data.clear()
    assert tc.post("/v1/checks", json=body(draft("d1", "Synfarin 5")), headers=h).status_code == 409


def test_rls_isolates_tenants(client: tuple[TestClient, FakeFHIR]) -> None:
    tc, _ = client
    res = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers=key()).json()
    tc.app.dependency_overrides[get_principal] = lambda: OTHER_TENANT  # type: ignore[attr-defined]
    assert tc.get(f"/v1/checks/{res['id']}").status_code == 404
    tc.app.dependency_overrides[get_principal] = lambda: AUDITOR  # type: ignore[attr-defined]
    assert tc.get(f"/v1/checks/{res['id']}").status_code == 200


def test_reader_needs_care_relationship(client: tuple[TestClient, FakeFHIR]) -> None:
    tc, fake = client
    res = tc.post("/v1/checks", json=body(), headers=key()).json()
    colleague = DOCTOR.model_copy(update={"user_id": "u-2"})
    stranger = DOCTOR.model_copy(update={"user_id": "u-3", "fhir_user": "Practitioner/zz"})
    tc.app.dependency_overrides[get_principal] = lambda: colleague  # type: ignore[attr-defined]
    assert tc.get(f"/v1/checks/{res['id']}").status_code == 200
    tc.app.dependency_overrides[get_principal] = lambda: stranger  # type: ignore[attr-defined]
    assert tc.get(f"/v1/checks/{res['id']}").status_code == 403
    fake.fail_with("CareTeam")  # access can't be verified → refuse to disclose (fail closed), 503
    tc.app.dependency_overrides[get_principal] = lambda: colleague  # type: ignore[attr-defined]
    assert tc.get(f"/v1/checks/{res['id']}").status_code == 503


async def _session(engine: AsyncEngine, tenant: str) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(engine)() as s, s.begin():
        await persistence.set_tenant(s, tenant)
        yield s


async def test_rows_audit_and_outbox(
    client: tuple[TestClient, FakeFHIR], app_engine: AsyncEngine, kb: InMemoryKB
) -> None:
    tc, fake = client
    res = tc.post(
        "/v1/checks", json=body(draft("d1", "Synaspirin 75"), draft("d2", "Synamox 500")), headers=key()
    ).json()
    rid = uuid.UUID(res["id"])
    async with async_sessionmaker(app_engine, expire_on_commit=False)() as s, s.begin():
        await persistence.set_tenant(s, "t1")
        run = await s.get(CheckRunRow, rid)
        assert run is not None and run.policy_checksum == res["policy_checksum"]
        findings = (await s.scalars(select(FindingRow).where(FindingRow.check_run_id == rid))).all()
        assert {f.finding_key for f in findings} == {f["id"] for f in res["findings"]}
        ddi = next(f for f in findings if f.kind == "ddi" and "draft:d1" in f.evidence_labels)
        assert ddi.evidence_labels == {"draft:d1": "draft", "MedicationRequest/rx-warf": "confirmed_active"}
        report = await audit.verify_chain(s, "t1")
        assert report.valid and report.entries >= 1

        # Reproducibility: re-run the stored snapshot on the same KB/policy → identical hash and findings.
        snapshot = EngineInput.model_validate(run.input_snapshot)
        rerun = evaluate(snapshot, kb, load_policy())
        assert rerun.input_hash == run.input_hash
        assert {f.id for f in rerun.findings} == {f.finding_key for f in findings}

        outbox = (await s.scalars(select(FhirOutboxRow).where(FhirOutboxRow.check_run_id == rid))).one()
        types = [e["resource"]["resourceType"] for e in outbox.bundle_json["entry"]]
        assert types.count("DetectedIssue") == len(findings)
        assert "Provenance" in types and "AuditEvent" in types
        sent = await send_pending(
            s,
            FHIRClient(
                tc.app.state.som.settings.fhir.model_copy(  # type: ignore[attr-defined]
                    update={"base_url": "http://fhir.test/fhir"}
                ),
                fake.transport(),
            ),
            now=AS_OF,
        )
        assert sent >= 1 and fake.posted


async def test_append_only_and_finding_guard(client: tuple[TestClient, FakeFHIR], app_engine: AsyncEngine) -> None:
    tc, _ = client
    res = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers=key()).json()
    factory = async_sessionmaker(app_engine)
    for sql in (
        "UPDATE app.check_run SET status = 'complete' WHERE id = :id",
        "DELETE FROM app.check_run WHERE id = :id",
        "UPDATE app.finding SET severity = 'minor' WHERE check_run_id = :id",
        "UPDATE app.audit_chain SET tenant_id = 't1' WHERE tenant_id = 't1'",
    ):
        with pytest.raises(DBAPIError):
            async with factory() as s, s.begin():
                await persistence.set_tenant(s, "t1")
                await s.execute(text(sql), {"id": res["id"]})
    async with factory() as s, s.begin():
        await persistence.set_tenant(s, "t1")
        await s.execute(text("UPDATE app.finding SET tier = 'passive' WHERE check_run_id = :id"), {"id": res["id"]})


async def test_rls_write_check(app_engine: AsyncEngine) -> None:
    with pytest.raises(DBAPIError):
        async with async_sessionmaker(app_engine)() as s, s.begin():
            await persistence.set_tenant(s, "t1")
            await s.execute(
                text(
                    "INSERT INTO app.idempotency (tenant_id, user_id, key, request_hash, check_run_id)"
                    " VALUES ('t2', 'u', 'k', 'h', gen_random_uuid())"
                )
            )


async def test_tampering_breaks_chain(owner_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(owner_engine, expire_on_commit=False)
    tenant = f"tamper-{uuid.uuid4().hex[:8]}"
    async with factory() as s, s.begin():
        for i in range(3):
            await audit.append(s, tenant, {"type": "test", "n": i}, AS_OF)
    async with factory() as s, s.begin():
        assert (await audit.verify_chain(s, tenant)).valid
    async with factory() as s, s.begin():  # owner bypasses triggers via replication role to simulate an attacker
        await s.execute(text("SET LOCAL session_replication_role = replica"))
        await s.execute(
            text(
                'UPDATE app.audit_chain SET event_json = \'{"type": "forged"}\' '
                "WHERE tenant_id = :t AND event_json->>'n' = '1'"
            ),
            {"t": tenant},
        )
    async with factory() as s, s.begin():
        report = await audit.verify_chain(s, tenant)
        assert not report.valid
        assert report.problem == "entry_hash does not match its content"


async def test_outbox_failure_is_retried_later(client: tuple[TestClient, FakeFHIR], app_engine: AsyncEngine) -> None:
    tc, _ = client
    tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers=key())
    broken = FHIRClient(
        tc.app.state.som.settings.fhir.model_copy(  # type: ignore[attr-defined]
            update={"base_url": "http://fhir.test/fhir"}
        ),
        httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    async with async_sessionmaker(app_engine, expire_on_commit=False)() as s, s.begin():
        await persistence.set_tenant(s, "t1")
        assert await send_pending(s, broken, now=AS_OF) == 0
        pending = (await s.scalars(select(FhirOutboxRow).where(FhirOutboxRow.sent_at.is_(None)))).all()
        assert pending and all(p.attempts >= 1 and p.last_error for p in pending)


async def test_sharded_chains_verify_and_detect_tampering(owner_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(owner_engine, expire_on_commit=False)
    tenant = f"shard-{uuid.uuid4().hex[:8]}"
    audit.configure_shards(4)
    try:
        for i in range(24):
            async with factory() as s, s.begin():
                await audit.append(s, tenant, {"type": "test", "n": i}, AS_OF, shard_key=f"k{i}")
    finally:
        audit.configure_shards(1)
    async with factory() as s, s.begin():
        report = await audit.verify_chain(s, tenant)
        assert report.valid and report.entries == 24 and report.shards == 4
    async with factory() as s, s.begin():  # move one entry into another chain
        await s.execute(text("SET LOCAL session_replication_role = replica"))
        await s.execute(
            text(
                "UPDATE app.audit_chain SET shard = (shard + 1) % 4 "
                "WHERE tenant_id = :t AND event_json->>'n' = '5'"
            ),
            {"t": tenant},
        )
    async with factory() as s, s.begin():
        assert not (await audit.verify_chain(s, tenant)).valid


def test_validation_study_export_from_database(
    client: tuple[TestClient, FakeFHIR], owner_engine: AsyncEngine, tmp_path: Path
) -> None:
    """som-study export reads stored runs through RLS and writes nothing identifying."""
    from services.validation import cli as study_cli  # noqa: PLC0415

    tc, _ = client
    tenant = "t1"
    res = tc.post("/v1/checks", json=body(draft("d1", "Synbrufen 400")), headers=key()).json()
    assert res["persisted"] is True and res["findings"]
    out = tmp_path / "study"
    url = str(DB_URL)
    args = ["export", "--db-url", url, "--tenant", tenant, "--since", "2000-01-01", "--until", "2100-01-01",
            "--out", str(out), "--min-patients", "1"]
    assert study_cli.main(args) == 0
    text = (out / "cases.jsonl").read_text(encoding="utf-8")
    assert "Patient/p1" not in text and "u-doc" not in text and "rx-warf" not in text
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    review = (out / "review.csv").read_text(encoding="utf-8").strip().splitlines()
    assert manifest["patients"] >= 1 and len(review) - 1 == manifest["findings"] > 0
    assert study_cli.main([*args[:-2], "--min-patients", "1000"]) == 2  # cohort too small: refused
