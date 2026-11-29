"""Phase 4 against PostgreSQL: clinician actions, override suppression, analytics, CDS feedback, KB admin API."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from knowledge_base.repository import KBReleaseRepository
from services.agent_api.app import get_principal
from services.agent_api.cds_hooks import SERVICE_SIGN, CDSClientVerifier
from services.common.auth import Principal, Role
from services.context.fhir_client import FHIRClient
from services.event_worker.worker import flush_outbox
from tests.contract.test_cds_hooks import CDS, ISS, full_prefetch, hook_body, token
from tests.fhir_fake import FakeFHIR
from tests.integration.conftest import DB_URL
from tests.unit.test_api import DOCTOR, body, build, draft
from tests.unit.test_auth import _FakeJWKS

AUDITOR = Principal(user_id="aud", tenant_id="t1", roles=frozenset({Role.AUDITOR}))
ADMIN = Principal(user_id="kb-admin", tenant_id="t1", roles=frozenset({Role.ADMIN}))
PHARMACIST = Principal(user_id="kb-pharm", tenant_id="t1", roles=frozenset({Role.PHARMACIST}))
DOC_A = DOCTOR.model_copy(update={"department": "medicine"})
DOC_B = DOCTOR.model_copy(update={"user_id": "u-doc-b", "department": "cardiology"})


def _engine(role: str) -> AsyncEngine:
    return create_async_engine(str(DB_URL), poolclass=NullPool, connect_args={"server_settings": {"role": role}})


@pytest.fixture
async def engines(migrated: None) -> AsyncIterator[tuple[AsyncEngine, AsyncEngine]]:
    app_e, kb_e = _engine("som_app"), _engine("som_kb_admin")
    yield app_e, kb_e
    await app_e.dispose()
    await kb_e.dispose()


@pytest.fixture
def env(engines: tuple[AsyncEngine, AsyncEngine]) -> Iterator[tuple[TestClient, FakeFHIR, Any]]:
    fake = FakeFHIR()
    tc, state = build(fake)
    state.sessions = async_sessionmaker(engines[0], expire_on_commit=False)
    state.kb_sessions = async_sessionmaker(engines[1], expire_on_commit=False)
    tc.app.state.cds_verifier = CDSClientVerifier(CDS, jwks_clients={ISS: _FakeJWKS()})  # type: ignore[attr-defined,dict-item]
    with tc:
        yield tc, fake, state


def as_user(tc: TestClient, p: Principal) -> None:
    tc.app.dependency_overrides[get_principal] = lambda: p  # type: ignore[attr-defined]


def key() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


def check(tc: TestClient) -> dict[str, Any]:
    res: dict[str, Any] = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers=key()).json()
    assert res["persisted"], res["banners"]
    return res


def ddi_alert(res: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(finding row id, alert) for the draft aspirin × warfarin interaction."""
    f = next(f for f in res["findings"] if f["kind"] == "ddi" and "draft:d1" in {m["entry_id"] for m in f["medicines"]})
    alert = next(a for a in res["alerts"] if a["finding_id"] == f["id"])
    return str(uuid.uuid5(uuid.UUID(res["id"]), f["id"])), alert


def test_actions_validation_replay_and_suppression(env: tuple[TestClient, FakeFHIR, Any]) -> None:
    tc, _, _ = env
    as_user(tc, DOC_A)
    res = check(tc)
    row_id, alert = ddi_alert(res)
    assert alert["tier"] == "interruptive"
    url = f"/v1/findings/{row_id}/actions"
    assert tc.post(url, json={"action": "override"}, headers=key()).status_code == 422
    assert tc.post(url, json={"action": "override", "override_reason_code": "other"}, headers=key()).status_code == 422
    assert tc.post(url, json={"action": "accept", "override_reason_code": "other"}, headers=key()).status_code == 422
    assert tc.post(url, json={"action": "override"}).status_code == 422  # no Idempotency-Key
    h = key()
    ok = tc.post(url, json={"action": "override", "override_reason_code": "benefit-outweighs-risk",
                            "comment": "discussed with patient"}, headers=h)
    assert ok.status_code == 200, ok.text
    again = tc.post(url, json={"action": "override", "override_reason_code": "benefit-outweighs-risk"}, headers=h)
    assert again.json()["replayed"] is True and again.json()["action_id"] == ok.json()["action_id"]
    assert tc.post(url, json={"action": "accept"}, headers=h).status_code == 409
    assert tc.post(f"/v1/findings/{uuid.uuid4()}/actions", json={"action": "accept"}, headers=key()).status_code == 404

    # Same clinician, same patient, same problem, new draft order → suppressed (still persisted).
    _, later = ddi_alert(check(tc))
    assert later["tier"] == "suppressed"
    # A different clinician still sees it.
    as_user(tc, DOC_B)
    _, other = ddi_alert(check(tc))
    assert other["tier"] == "interruptive"


def test_override_analytics(env: tuple[TestClient, FakeFHIR, Any]) -> None:
    tc, _, _ = env
    as_user(tc, DOC_B)
    row_id, _ = ddi_alert(check(tc))
    tc.post(f"/v1/findings/{row_id}/actions", json={"action": "override", "override_reason_code": "dose-adjusted"},
            headers=key())
    assert tc.get("/v1/analytics/overrides").status_code == 403  # doctors can't read analytics
    as_user(tc, AUDITOR)
    rows = tc.get("/v1/analytics/overrides").json()["rows"]
    ddi = [r for r in rows if r["kind"] == "ddi" and r["department"] == "cardiology"]
    assert ddi and ddi[0]["override"] >= 1 and ddi[0]["shown"] >= 1
    assert 0 < ddi[0]["override_rate"] <= 1
    assert tc.get("/v1/analytics/overrides?since=2026-12-01T00:00:00Z&until=2026-11-01T00:00:00Z").status_code == 422


def test_cds_feedback_stored_as_action(env: tuple[TestClient, FakeFHIR, Any]) -> None:
    tc, _, _ = env
    auth = {"Authorization": f"Bearer {token()}"}
    cards = tc.post(f"/cds-services/{SERVICE_SIGN}", json=hook_body(prefetch=full_prefetch()), headers=auth).json()["cards"]
    target = next(c for c in cards if c["indicator"] == "critical")
    summary = next(c for c in cards if c["indicator"] == "info")
    fb = {"feedback": [
        {"card": target["uuid"], "outcome": "overridden",
         "overrideReason": {"reason": {"system": "x", "code": "patient-tolerated-before"}, "userComment": "ok"}},
        {"card": summary["uuid"], "outcome": "accepted"},  # summary card has no finding: ignored
    ]}
    r = tc.post(f"/cds-services/{SERVICE_SIGN}/feedback", json=fb, headers=auth)
    assert r.status_code == 200 and r.json() == {"stored": 1}
    bad = tc.post(f"/cds-services/{SERVICE_SIGN}/feedback",
                  json={"feedback": [{"card": str(uuid.uuid4()), "outcome": "accepted"}]}, headers=auth)
    assert bad.status_code == 404


async def test_app_role_cannot_write_kb(engines: tuple[AsyncEngine, AsyncEngine]) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with async_sessionmaker(engines[0])() as s, s.begin():
            await s.execute(text("UPDATE kb.release SET label = label"))


def test_kb_admin_api(env: tuple[TestClient, FakeFHIR, Any], bundle: Any) -> None:
    tc, _, state = env
    payload = {"manifest": {**bundle.manifest.model_dump(mode="json"), "version": f"0.4.{uuid.uuid4().int % 10_000}-synthetic"},
               "content": bundle.content.model_dump(mode="json")}
    as_user(tc, DOCTOR)
    assert tc.post("/v1/kb/releases", json=payload).status_code == 403
    as_user(tc, ADMIN)
    created = tc.post("/v1/kb/releases", json=payload)
    assert created.status_code == 201, created.text
    rid = created.json()["release_id"]
    assert tc.post("/v1/kb/releases", json=payload).status_code == 409  # same version
    as_user(tc, AUDITOR)
    assert rid in {r["id"] for r in tc.get("/v1/kb/releases").json()}
    as_user(tc, ADMIN)
    assert tc.post(f"/v1/kb/releases/{rid}/activate").status_code == 403  # not a pharmacist
    as_user(tc, PHARMACIST)
    act = tc.post(f"/v1/kb/releases/{rid}/activate")
    assert act.status_code == 200, act.text
    assert act.json()["gates"][0]["gate"] == "golden-suite" and act.json()["gates"][0]["passed"]

    async def retire() -> None:  # leave no committed active release behind
        async with state.kb_sessions() as s, s.begin():
            await KBReleaseRepository(allow_synthetic=True).retire(s, uuid.UUID(rid), ADMIN)

    import asyncio  # noqa: PLC0415

    asyncio.run(retire())


async def test_flush_outbox(env: tuple[TestClient, FakeFHIR, Any]) -> None:
    tc, fake, state = env
    as_user(tc, DOC_A)
    check(tc)
    client = FHIRClient(state.settings.fhir.model_copy(update={"base_url": "http://fhir.test/fhir"}), fake.transport())
    sent = await flush_outbox(state, client, ["t1"])
    assert sent["t1"] >= 1 and fake.posted
