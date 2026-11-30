"""Phase 7 against PostgreSQL: medication timeline (audit + access), KB retire route, failed-gate recording."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from knowledge_base.models import ReleaseRow
from services.agent_api.db_models import AuditChainRow
from tests.fhir_fake import FakeFHIR
from tests.integration.test_phase4_pg import ADMIN, PHARMACIST, as_user, check, engines, env  # noqa: F401
from tests.unit.test_api import DOCTOR

Env = tuple[TestClient, FakeFHIR, Any]


def _audit_types(state: Any) -> list[str]:
    async def run() -> list[str]:
        async with state.sessions() as s, s.begin():
            await s.execute(__import__("sqlalchemy").text("SELECT set_config('app.tenant_id', 't1', true)"))
            rows = (await s.scalars(select(AuditChainRow).order_by(AuditChainRow.seq))).all()
            return [r.event_json.get("type") for r in rows]

    return asyncio.run(run())


def test_timeline_matches_check_labels_and_is_audited(env: Env) -> None:  # noqa: F811
    tc, _, state = env
    as_user(tc, DOCTOR)
    r = tc.get("/v1/patients/p1/medication-timeline")
    assert r.status_code == 200, r.text
    tl = r.json()
    assert tl["history_available"] is True and tl["banners"] == []
    assert tl["kb_synthetic"] is True
    labels = {m["entry_id"]: m["activity"] for m in tl["medicines"]}
    res = check(tc)
    from_check = {m["entry_id"]: m["activity"] for m in res["medications"] if m["activity"] != "draft"}
    assert labels == from_check  # the timeline shows exactly what the check reconciled
    warf = next(m for m in tl["medicines"] if m["entry_id"] == "MedicationRequest/rx-warf")
    assert warf["records"] and all(rec["classification"] in {"positive", "terminal", "indeterminate"}
                                   for rec in warf["records"])
    assert "timeline.read" in _audit_types(state)


def test_timeline_access_fails_closed(env: Env) -> None:  # noqa: F811
    tc, fake, _ = env
    as_user(tc, DOCTOR.model_copy(update={"fhir_user": "Practitioner/other"}))
    assert tc.get("/v1/patients/p1/medication-timeline").status_code == 403
    as_user(tc, DOCTOR)
    assert tc.get("/v1/patients/nope/medication-timeline").status_code == 404
    as_user(tc, ADMIN)
    assert tc.get("/v1/patients/p1/medication-timeline").status_code == 403  # not a clinical role
    as_user(tc, DOCTOR)
    fake.fail_with("CareTeam")
    assert tc.get("/v1/patients/p1/medication-timeline").status_code == 503  # unverifiable → no data


def test_timeline_when_fhir_down_is_503(env: Env) -> None:  # noqa: F811
    tc, fake, _ = env
    as_user(tc, DOCTOR)
    fake.timeout_on("Patient")
    r = tc.get("/v1/patients/p1/medication-timeline")
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("application/problem+json")


def test_timeline_partial_sources_banner(env: Env) -> None:  # noqa: F811
    tc, fake, _ = env
    as_user(tc, DOCTOR)
    fake.fail_with("MedicationDispense")
    tl = tc.get("/v1/patients/p1/medication-timeline").json()
    assert tl["history_available"] is False
    assert tl["banners"] and "incomplete" in tl["banners"][0]


def _import(tc: TestClient, bundle: Any) -> str:
    payload = {"manifest": {**bundle.manifest.model_dump(mode="json"),
                            "version": f"0.7.{uuid.uuid4().int % 100_000}-synthetic"},
               "content": bundle.content.model_dump(mode="json")}
    as_user(tc, ADMIN)
    created = tc.post("/v1/kb/releases", json=payload)
    assert created.status_code == 201, created.text
    return str(created.json()["release_id"])


def test_failed_gates_are_recorded_and_retire_route(env: Env, bundle: Any) -> None:  # noqa: F811
    tc, _, state = env
    rid = _import(tc, bundle)
    kb = state.settings.kb.model_copy(update={"golden_min_cases_per_check": 100_000})
    state.settings = state.settings.model_copy(update={"kb": kb})
    as_user(tc, PHARMACIST)
    r = tc.post(f"/v1/kb/releases/{rid}/activate")
    assert r.status_code == 422
    assert r.json()["type"].endswith("kb-activation-gates-failed")
    view = next(v for v in tc.get("/v1/kb/releases").json() if v["id"] == rid)
    assert view["status"] == "draft"
    assert view["gates"] and view["gates"][0]["gate"] == "golden-suite" and view["gates"][0]["passed"] is False
    assert view["gates_evaluated_at"] is not None

    as_user(tc, DOCTOR)
    assert tc.post(f"/v1/kb/releases/{rid}/retire").status_code == 403
    as_user(tc, ADMIN)
    retired = tc.post(f"/v1/kb/releases/{rid}/retire")
    assert retired.status_code == 200, retired.text
    assert retired.json()["status"] == "retired" and retired.json()["retired_at"]
    assert tc.post(f"/v1/kb/releases/{rid}/retire").status_code == 409
    assert tc.post(f"/v1/kb/releases/{uuid.uuid4()}/retire").status_code == 404

    async def status() -> str:
        async with state.kb_sessions() as s:
            row = await s.get(ReleaseRow, uuid.UUID(rid))
            assert row is not None
            return str(row.status)

    assert asyncio.run(status()) == "retired"
