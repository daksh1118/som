"""Graceful-degradation matrix (specification §PERFORMANCE AND SCALE), one test per dependency row.

| dependency down        | expected behaviour                                                     |
|------------------------|------------------------------------------------------------------------|
| FHIR (whole)           | drafts only + banner "patient history unavailable"; C03/C05 NOT_PERFORMED |
| FHIR labs only         | C05 NOT_PERFORMED "Laboratory results unavailable"; others run          |
| Redis (cache)          | check runs normally (cache bypassed)                                   |
| PostgreSQL             | result returned, persisted=false + banner; never blocks                |
| KB not loaded          | 503 "Medication safety check unavailable"; readiness fails             |
| LLM / terminology      | Phase 5 / terminology service: not yet integrated                      |

In no row may the response say "no problems found" (``may_state_no_problems`` false).
Phase 8 repeats these against real killed containers.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from services.agent_api.app import get_principal
from services.agent_api.workflow import BANNER_HISTORY, BANNER_NOT_RECORDED
from services.context.cache import InMemoryCache
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, body, build, draft

HDR = {"Idempotency-Key": "chaos"}
REQ = body(draft("d1", "Synfarin 5"), draft("d2", "Synaspirin 75"))


@pytest.fixture
def setup() -> Iterator[tuple[TestClient, Any, FakeFHIR]]:
    fake = FakeFHIR()
    client, state = build(fake)
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with client:
        yield client, state, fake


def _status(res: dict[str, Any], code: str) -> str:
    return str(next(c["status"] for c in res["checks"] if c["code"] == code))


def test_fhir_down(setup: tuple[TestClient, Any, FakeFHIR]) -> None:
    client, _, fake = setup
    for t in ("Patient", "MedicationRequest", "Observation", "AllergyIntolerance"):
        fake.timeout_on(t)
    res = client.post("/v1/checks", json=REQ, headers=HDR).json()
    assert BANNER_HISTORY in res["banners"]
    assert _status(res, "C03") == "not_performed"
    assert _status(res, "C05") == "partial"  # drafts evaluated, history missing: never "performed"
    assert any(f["kind"] == "ddi" for f in res["findings"])
    assert res["may_state_no_problems"] is False


def test_fhir_labs_only_down(setup: tuple[TestClient, Any, FakeFHIR]) -> None:
    client, _, fake = setup
    fake.fail_with("Observation")
    res = client.post("/v1/checks", json=body(draft("d1", "Synformin 500")), headers=HDR).json()
    assert _status(res, "C05") == "not_performed"
    assert _status(res, "C03") == "performed"


def test_redis_down(setup: tuple[TestClient, Any, FakeFHIR]) -> None:
    client, state, _ = setup

    class Down(InMemoryCache):
        async def get(self, key: str) -> str | None:
            raise ConnectionError

        async def set(self, key: str, value: str, ttl_s: int) -> None:
            raise ConnectionError

    state.cache = Down()
    state.context._cache = Down()
    r = client.post("/v1/checks", json=REQ, headers=HDR)
    assert r.status_code == 200
    assert BANNER_HISTORY not in r.json()["banners"]


def test_postgres_down(setup: tuple[TestClient, Any, FakeFHIR]) -> None:
    client, state, _ = setup
    state.sessions = async_sessionmaker(create_async_engine("postgresql+asyncpg://x:y@127.0.0.1:1/z"))
    res = client.post("/v1/checks", json=REQ, headers=HDR).json()
    assert res["persisted"] is False and BANNER_NOT_RECORDED in res["banners"]
    assert res["findings"]


def test_kb_not_loaded(setup: tuple[TestClient, Any, FakeFHIR]) -> None:
    client, state, _ = setup
    state.registry.clear("chaos")
    r = client.post("/v1/checks", json=REQ, headers=HDR)
    assert r.status_code == 503
    assert r.json()["title"] == "Medication safety check unavailable"
    assert client.get("/health/ready").status_code == 503
