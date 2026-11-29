from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateIndex, CreateTable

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


def test_migration_0002_ddl_matches_models() -> None:
    spec = importlib.util.spec_from_file_location("m0002", REPO / "migrations" / "versions" / "0002_app_schema.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    d = postgresql.dialect()  # type: ignore[no-untyped-call]
    expected: list[str] = []
    for t in AppBase.metadata.sorted_tables:
        expected.append(" ".join(str(CreateTable(t).compile(dialect=d)).split()))
        expected.extend(" ".join(str(CreateIndex(ix).compile(dialect=d)).split()) for ix in t.indexes)
    # Table.indexes is a set (hash-seed dependent order): compare as sorted statement lists.
    assert sorted(" ".join(s.split()) for s in module.DDL) == sorted(expected)
    assert set(module.RLS_TABLES) == {t.name for t in AppBase.metadata.sorted_tables}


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
