from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from knowledge_base.registry import KBRegistry
from services.agent_api.app import create_app, get_principal
from services.agent_api.workflow import (
    BANNER_ACCESS,
    BANNER_HISTORY,
    BANNER_INCOMPLETE,
    BANNER_NOT_RECORDED,
    BANNER_SYNTHETIC,
    AppState,
)
from services.common.auth import Principal, Role
from services.common.config import FHIRSettings, Settings
from services.common.errors import PROBLEM_JSON
from services.context.access import FhirCareTeamResolver
from services.context.cache import InMemoryCache
from services.context.fhir_client import FHIRClient
from services.context.service import ContextService
from services.rule_engine.policy import load_policy
from tests.conftest import FIXTURE_DIR
from tests.fhir_fake import AS_OF, FakeFHIR

DOCTOR = Principal(user_id="u-doc", tenant_id="t1", roles=frozenset({Role.DOCTOR}), facility_ids=frozenset({"f1"}),
                   fhir_user="Practitioner/doc-1")
HEADERS = {"Idempotency-Key": "k-1"}


def build(fake: FakeFHIR, *, kb_loaded: bool = True) -> tuple[TestClient, AppState]:
    settings = Settings()
    fhir_settings = FHIRSettings(base_url="http://fhir.test/fhir")
    client = FHIRClient(fhir_settings, fake.transport())
    cache = InMemoryCache()
    registry = KBRegistry(allow_synthetic=True)
    if kb_loaded:
        registry.load_directory(FIXTURE_DIR)
    state = AppState(
        settings=settings, registry=registry, policy=load_policy(),
        context=ContextService(client, cache, fhir_settings, ttl_s=60, hash_key="k", lab_loinc=("2160-0", "29463-7")),
        access=FhirCareTeamResolver(client), cache=cache, sessions=None, clock=lambda: AS_OF,
    )
    state.fhir = client  # type: ignore[attr-defined]
    return TestClient(create_app(state)), state


@pytest.fixture
def fake() -> FakeFHIR:
    return FakeFHIR()


@pytest.fixture
def api(fake: FakeFHIR) -> Iterator[TestClient]:
    client, _ = build(fake)
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with client:
        yield client


def body(*drafts: dict[str, Any], **options: Any) -> dict[str, Any]:
    return {"patient_ref": "Patient/p1", "draft_orders": list(drafts), "options": options}


def draft(i: str, text: str, **kw: Any) -> dict[str, Any]:
    return {"id": i, "text": text, "dose": {"value": 1, "unit": "{tablet}"},
            "timing": {"frequency": 1, "period": 1, "period_unit": "d"}, **kw}


def finding_keys(resp: dict[str, Any]) -> set[tuple[str, tuple[str, ...]]]:
    return {(f["kind"], tuple(sorted(m["entry_id"] for m in f["medicines"]))) for f in resp["findings"]}


# ------------------------------------------------------------------ happy path

def test_check_with_history(api: TestClient) -> None:
    r = api.post("/v1/checks", json=body(draft("d1", "Synaspirin 75"), draft("d2", "Synamox 500")), headers=HEADERS)
    assert r.status_code == 200, r.text
    res = r.json()
    keys = finding_keys(res)
    assert ("ddi", ("MedicationRequest/rx-warf", "draft:d1")) in keys           # draft aspirin × active warfarin
    assert ("allergy_direct", ("draft:d2",)) in keys                            # amoxicillin allergy
    assert ("renal_avoid", ("MedicationDispense/md-met",)) in keys              # metformin, eGFR 28.3
    assert res["banners"][0] == BANNER_SYNTHETIC
    assert BANNER_INCOMPLETE in res["banners"]
    assert BANNER_NOT_RECORDED in res["banners"] and res["persisted"] is False   # no DB in this test
    assert res["may_state_no_problems"] is False
    assert res["status"] == "incomplete"
    labels = {m["entry_id"]: m["activity"] for m in res["medications"]}
    assert labels["draft:d1"] == "draft"
    assert labels["MedicationRequest/rx-warf"] == "confirmed_active"
    assert labels["MedicationStatement/ms-para"] == "likely_active"
    assert {s["step"] for s in res["workflow"]} >= {"S1.trigger", "S3.context_fetch", "S6.rule_evaluation"}
    assert res["kb"]["synthetic"] is True
    assert len(res["checks"]) == 14


def test_normalisation_reported_per_draft(api: TestClient) -> None:
    res = api.post("/v1/checks", json=body(draft("d1", "Synprazol 20")), headers=HEADERS).json()
    (n,) = res["normalisation"]
    assert n["status"] == "needs_clinician_selection"
    assert n["candidates"][0]["product_id"] == "prd.synprazole-20"
    assert res["checks"][0]["status"] == "partial"


def test_draft_route_defaults_to_product_route(api: TestClient) -> None:
    res = api.post("/v1/checks", json=body(draft("d1", "Synthamol 500", dose={"value": 3, "unit": "{tablet}"},
                                                 timing={"frequency": 3, "period": 1, "period_unit": "d"})),
                   headers=HEADERS).json()
    kinds = {f["kind"] for f in res["findings"] if f["check_code"] == "C07"}
    assert "dose_single" in kinds


def test_history_not_requested(api: TestClient, fake: FakeFHIR) -> None:
    res = api.post("/v1/checks", json=body(draft("d1", "Synfarin 5"), draft("d2", "Synaspirin 75"),
                                           include_history=False), headers=HEADERS).json()
    assert ("ddi", ("draft:d1", "draft:d2")) in finding_keys(res)
    assert not any(c.startswith("Patient") for c in fake.calls)
    c03 = next(c for c in res["checks"] if c["code"] == "C03")
    assert c03["status"] == "not_performed"


# ------------------------------------------------------------------ degradation

def test_fhir_down_checks_drafts_only(api: TestClient, fake: FakeFHIR) -> None:
    fake.timeout_on("Patient")
    r = api.post("/v1/checks", json=body(draft("d1", "Synfarin 5"), draft("d2", "Synaspirin 75")), headers=HEADERS)
    assert r.status_code == 200
    res = r.json()
    assert BANNER_HISTORY in res["banners"]
    assert ("ddi", ("draft:d1", "draft:d2")) in finding_keys(res)
    statuses = {c["code"]: c["status"] for c in res["checks"]}
    assert statuses["C03"] == "not_performed"
    assert statuses["C02"] == "partial"
    assert [m["entry_id"] for m in res["medications"]] == ["draft:d1", "draft:d2"]


def test_labs_down_marks_renal_not_performed(api: TestClient, fake: FakeFHIR) -> None:
    fake.fail_with("Observation")
    res = api.post("/v1/checks", json=body(draft("d1", "Synformin 500")), headers=HEADERS).json()
    c05 = next(c for c in res["checks"] if c["code"] == "C05")
    assert c05["status"] == "not_performed"
    assert "Laboratory results unavailable" in " ".join(c05["reasons"])
    assert any("Observation could not be fetched" in b for b in res["banners"])


def test_care_team_unverifiable_degrades(api: TestClient, fake: FakeFHIR) -> None:
    fake.fail_with("CareTeam")
    res = api.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers=HEADERS).json()
    assert BANNER_ACCESS in res["banners"]
    assert [m["entry_id"] for m in res["medications"]] == ["draft:d1"]


def test_kb_not_loaded_is_503(fake: FakeFHIR) -> None:
    client, _ = build(fake, kb_loaded=False)
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with client:
        r = client.post("/v1/checks", json=body(draft("d1", "Synfarin 5")), headers=HEADERS)
        assert r.status_code == 503
        assert r.headers["content-type"] == PROBLEM_JSON
        assert r.json()["title"] == "Medication safety check unavailable"
        assert client.get("/health/ready").status_code == 503


# ------------------------------------------------------------------ access control & validation

def test_no_care_relationship_is_403(fake: FakeFHIR) -> None:
    client, _ = build(fake)
    stranger = DOCTOR.model_copy(update={"fhir_user": "Practitioner/other"})
    client.app.dependency_overrides[get_principal] = lambda: stranger  # type: ignore[attr-defined]
    with client:
        r = client.post("/v1/checks", json=body(draft("d1", "Synfarin 5")), headers=HEADERS)
        assert r.status_code == 403
        assert "care relationship" in r.json()["detail"]


def test_system_role_skips_care_team(fake: FakeFHIR) -> None:
    client, _ = build(fake)
    system = Principal(user_id="svc", tenant_id="t1", roles=frozenset({Role.SYSTEM}))
    client.app.dependency_overrides[get_principal] = lambda: system  # type: ignore[attr-defined]
    with client:
        assert client.post("/v1/checks", json=body(), headers=HEADERS).status_code == 200
        assert "CareTeam" not in fake.calls


@pytest.mark.parametrize("role", [Role.ADMIN, Role.AUDITOR])
def test_non_clinical_roles_cannot_run_checks(fake: FakeFHIR, role: Role) -> None:
    client, _ = build(fake)
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR.model_copy(update={"roles": frozenset({role})})  # type: ignore[attr-defined]
    with client:
        assert client.post("/v1/checks", json=body(), headers=HEADERS).status_code == 403


def test_validation_and_auth_errors(api: TestClient, fake: FakeFHIR) -> None:
    assert api.post("/v1/checks", json=body()).status_code == 422  # no Idempotency-Key
    r = api.post("/v1/checks", json={"patient_ref": "Ramesh", "draft_orders": []}, headers=HEADERS)
    assert r.status_code == 422 and "Ramesh" not in r.text
    assert api.post("/v1/checks", json={"patient_ref": "Patient/nope"}, headers=HEADERS).status_code == 404
    client, _ = build(fake)
    with client:
        assert client.post("/v1/checks", json=body(), headers=HEADERS).status_code == 401  # no token


def test_get_check_without_store_is_503(api: TestClient) -> None:
    r = api.get("/v1/checks/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 503


# ------------------------------------------------------------------ other endpoints

def test_normalize_endpoint(api: TestClient, fake: FakeFHIR) -> None:
    r = api.post("/v1/normalize", json={"text": "Tab. Synthocold"})
    assert r.status_code == 200
    assert r.json()["product_id"] == "prd.synthocold"
    client, _ = build(fake)
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR.model_copy(update={"roles": frozenset({Role.ADMIN})})  # type: ignore[attr-defined]
    with client:
        assert client.post("/v1/normalize", json={"text": "x"}).status_code == 403


def test_health(api: TestClient) -> None:
    assert api.get("/health/live").json() == {"status": "live"}
    ready = api.get("/health/ready")
    assert ready.status_code == 503  # no DB in this test
    comp = ready.json()["components"]
    assert comp["kb"]["ok"] and comp["fhir"]["ok"] and not comp["db"]["ok"]


def test_openapi_lists_versioned_routes(api: TestClient) -> None:
    paths = api.get("/openapi.json").json()["paths"]
    assert {"/v1/checks", "/v1/checks/{check_id}", "/v1/normalize", "/health/ready"} <= set(paths)
