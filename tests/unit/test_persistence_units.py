from __future__ import annotations

import datetime as dt
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from services.agent_api.app import get_principal
from services.agent_api.audit import GENESIS, entry_hash
from services.agent_api.db_models import AppBase
from services.agent_api.workflow import BANNER_NOT_RECORDED
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, body, build, draft

REPO = Path(__file__).resolve().parents[2]
AT = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)


def test_entry_hash_deterministic_and_chained() -> None:
    a = entry_hash(GENESIS, 1, "t", AT, {"x": 1})
    assert a == entry_hash(GENESIS, 1, "t", AT, {"x": 1})
    assert a != entry_hash(GENESIS, 2, "t", AT, {"x": 1})
    assert a != entry_hash(GENESIS, 1, "t2", AT, {"x": 1})
    assert entry_hash(a, 2, "t", AT, {"x": 1}) != entry_hash(GENESIS, 2, "t", AT, {"x": 1})


def test_migrations_cover_every_app_table() -> None:
    """Every app table is created by a migration (0002, or a later one with its own DDL) with RLS.
    The live-DB drift test (tests/integration/test_migrations.py) is the authoritative check."""
    created: set[str] = set()
    rls: set[str] = set()
    for name in ("0002_app_schema", "0007_risk_shadow_score"):
        spec = importlib.util.spec_from_file_location(name, REPO / "migrations" / "versions" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        created |= {stmt.split("CREATE TABLE app.")[1].split()[0] for stmt in module.DDL if "CREATE TABLE app." in stmt}
        rls |= set(module.RLS_TABLES)
    assert created == {t.name for t in AppBase.metadata.sorted_tables}
    assert rls == created
    sql = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head", "--sql"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout
    assert "ALTER TABLE app.finding ADD COLUMN suppression_key" in sql
    assert "ck_clinician_action_override_reason" in sql


def test_database_down_returns_unrecorded_result() -> None:
    fake = FakeFHIR()
    client, state = build(fake)
    # Nothing listens on port 1: every DB operation fails fast.
    state.sessions = async_sessionmaker(create_async_engine("postgresql+asyncpg://x:y@127.0.0.1:1/z"))
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with client:
        tc: TestClient = client
        r = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers={"Idempotency-Key": "x"})
        assert r.status_code == 200
        assert r.json()["persisted"] is False
        assert BANNER_NOT_RECORDED in r.json()["banners"]
        assert r.json()["findings"]  # clinically useful result still returned


def test_audit_shard_assignment_is_stable_and_bounded() -> None:
    from services.agent_api import audit  # noqa: PLC0415

    assert audit.shard_of("anything", 1) == 0
    shards = {audit.shard_of(f"check-{i}", 16) for i in range(500)}
    assert shards == set(range(16))
    assert audit.shard_of("check-1", 16) == audit.shard_of("check-1", 16)
    with pytest.raises(ValueError, match="between 1 and 1024"):
        audit.configure_shards(0)
