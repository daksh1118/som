"""CDS Hooks 2.0 contract tests (discovery, request/response shape, cards, auth, degradation)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from services.agent_api.cds_hooks import (
    SERVICE_SELECT,
    SERVICE_SIGN,
    CDSClientVerifier,
    draft_orders,
    prefetched_context,
)
from services.common.config import CDSClient, CDSSettings
from tests.fhir_fake import FakeFHIR, patient_record
from tests.unit.test_api import build
from tests.unit.test_auth import _KEY, _OTHER_KEY, _FakeJWKS

ISS = "https://ehr.test"
AUD = "https://som.test/cds-services"
CDS = CDSSettings(clients={ISS: CDSClient(tenant_id="t1", jwks_url="unused")}, audience=AUD)


def token(key: Any = _KEY, **over: Any) -> str:
    now = int(time.time())
    claims = {"iss": ISS, "aud": AUD, "exp": now + 300, "iat": now, "jti": str(uuid.uuid4()), **over}
    return jwt.encode(claims, key, algorithm="RS256")


def bundle(resources: list[dict[str, Any]], include: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    entries = [{"resource": r, "search": {"mode": "match"}} for r in resources]
    entries += [{"resource": r, "search": {"mode": "include"}} for r in include or []]
    return {"resourceType": "Bundle", "type": "searchset", "entry": entries}


def full_prefetch() -> dict[str, Any]:
    r = patient_record()
    return {"patient": r["Patient"][0], "medicationRequests": bundle(r["MedicationRequest"], r["Medication"]),
            "medicationDispenses": bundle(r["MedicationDispense"]), "medicationStatements": bundle(r["MedicationStatement"]),
            "allergies": bundle(r["AllergyIntolerance"]), "conditions": bundle(r["Condition"]),
            "observations": bundle(r["Observation"])}


def draft(rid: str, code: str, text: str) -> dict[str, Any]:
    return {"resourceType": "MedicationRequest", "id": rid, "status": "draft", "intent": "order",
            "medicationCodeableConcept": {"coding": [{"system": "http://snomed.info/sct", "code": code}], "text": text},
            "dosageInstruction": [{"timing": {"repeat": {"frequency": 1, "period": 1, "periodUnit": "d"}},
                                   "doseAndRate": [{"doseQuantity": {"value": 1, "unit": "{tablet}"}}]}]}


def hook_body(hook: str = "order-sign", prefetch: dict[str, Any] | None = None, selections: list[str] | None = None,
              drafts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    drafts = drafts if drafts is not None else [draft("d1", "SYN-PRD-0008", "Synaspirin 75"),
                                                draft("d2", "SYN-PRD-0009", "Synamox 500")]
    ctx: dict[str, Any] = {"userId": "Practitioner/doc-1", "patientId": "p1",
                           "draftOrders": {"resourceType": "Bundle", "type": "collection",
                                           "entry": [{"resource": d} for d in drafts]}}
    if selections is not None:
        ctx["selections"] = selections
    return {"hook": hook, "hookInstance": str(uuid.uuid4()), "context": ctx, "prefetch": prefetch}


@pytest.fixture
def env() -> Iterator[tuple[TestClient, FakeFHIR]]:
    fake = FakeFHIR()
    client, _ = build(fake)
    client.app.state.cds_verifier = CDSClientVerifier(CDS, jwks_clients={ISS: _FakeJWKS()})  # type: ignore[attr-defined,dict-item]
    with client:
        yield client, fake


def post(client: TestClient, service: str, body: dict[str, Any], tok: str | None = None) -> Any:
    return client.post(f"/cds-services/{service}", json=body, headers={"Authorization": f"Bearer {tok or token()}"})


def assert_card_contract(card: dict[str, Any]) -> None:
    assert uuid.UUID(card["uuid"])
    assert 0 < len(card["summary"]) < 140
    assert card["indicator"] in {"info", "warning", "critical"}
    assert card["source"]["label"]
    assert "suggestions" not in card  # the service never proposes order changes
    for link in card.get("links", []):
        assert link["type"] in {"absolute", "smart"} and link["label"] and link["url"]
    for reason in card.get("overrideReasons", []):
        assert reason["system"] and reason["code"]


def test_discovery(env: tuple[TestClient, FakeFHIR]) -> None:
    client, _ = env
    services = client.get("/cds-services").json()["services"]
    assert {(s["hook"], s["id"]) for s in services} == {("order-select", SERVICE_SELECT), ("order-sign", SERVICE_SIGN)}
    for s in services:
        assert s["description"] and s["prefetch"]["patient"] == "Patient/{{context.patientId}}"


def test_order_sign_with_full_prefetch(env: tuple[TestClient, FakeFHIR]) -> None:
    client, fake = env
    r = post(client, SERVICE_SIGN, hook_body(prefetch=full_prefetch()))
    assert r.status_code == 200, r.text
    cards = r.json()["cards"]
    for c in cards:
        assert_card_contract(c)
    interruptive = [c for c in cards if c["indicator"] != "info"]
    kinds = {c["extension"]["som"]["check_code"] for c in interruptive}
    assert kinds == {"C02", "C03"}  # aspirin × warfarin (major), amoxicillin allergy (contraindicated)
    allergy = next(c for c in interruptive if c["extension"]["som"]["check_code"] == "C03")
    assert allergy["indicator"] == "critical"
    som = allergy["extension"]["som"]
    assert som["tier"] == "interruptive" and som["kb_version"] and som["source_ref"] and som["rule_ref"]
    assert som["medicines"][0]["evidence_label"] == "draft"
    assert len(allergy["overrideReasons"]) == 7
    ddi = next(c for c in interruptive if c["extension"]["som"]["check_code"] == "C02")
    assert "confirmed active" in ddi["detail"] and "SYNTHETIC" in ddi["detail"]
    assert cards[-1]["indicator"] == "info"  # passive panel summary
    assert not [c for c in fake.calls if not c.startswith("CareTeam")]  # prefetch used: no FHIR reads


def test_missing_prefetch_falls_back_to_fhir(env: tuple[TestClient, FakeFHIR]) -> None:
    client, fake = env
    r = post(client, SERVICE_SIGN, hook_body(prefetch=None))
    assert r.status_code == 200
    assert "Patient/p1" in fake.calls
    assert any(c["indicator"] == "critical" for c in r.json()["cards"])


def test_order_select_focuses_on_selection(env: tuple[TestClient, FakeFHIR]) -> None:
    client, _ = env
    body = hook_body(hook="order-select", prefetch=full_prefetch(), selections=["MedicationRequest/d1"])
    cards = post(client, SERVICE_SELECT, body).json()["cards"]
    codes = {c["extension"]["som"]["check_code"] for c in cards if c["indicator"] != "info"}
    assert codes == {"C02"}  # the amoxicillin allergy concerns d2, which is not selected


def test_kb_not_loaded_returns_unavailable_card_not_error(env: tuple[TestClient, FakeFHIR]) -> None:
    client, _ = env
    client.app.state.som.registry.clear("test")  # type: ignore[attr-defined]
    r = post(client, SERVICE_SIGN, hook_body(prefetch=full_prefetch()))
    assert r.status_code == 200
    (card,) = r.json()["cards"]
    assert card["summary"] == "Medication safety check unavailable"
    assert card["indicator"] == "warning"
    assert_card_contract(card)


def test_auth(env: tuple[TestClient, FakeFHIR]) -> None:
    client, _ = env
    body = hook_body(prefetch=full_prefetch())
    assert client.post(f"/cds-services/{SERVICE_SIGN}", json=body).status_code == 401
    assert post(client, SERVICE_SIGN, body, token(iss="https://evil.test")).status_code == 401
    assert post(client, SERVICE_SIGN, body, token(aud="other")).status_code == 401
    assert post(client, SERVICE_SIGN, body, token(key=_OTHER_KEY)).status_code == 401
    assert post(client, SERVICE_SIGN, body, token(jti=None)).status_code == 401


def test_wrong_hook_for_service(env: tuple[TestClient, FakeFHIR]) -> None:
    client, _ = env
    r = post(client, SERVICE_SIGN, hook_body(hook="order-select", prefetch=full_prefetch()))
    assert r.status_code == 422


def test_feedback_without_store_is_problem(env: tuple[TestClient, FakeFHIR]) -> None:
    client, _ = env
    r = client.post(f"/cds-services/{SERVICE_SIGN}/feedback", headers={"Authorization": f"Bearer {token()}"},
                    json={"feedback": [{"card": str(uuid.uuid4()), "outcome": "accepted"}]})
    assert r.status_code == 503


def test_prefetch_and_draft_conversion() -> None:
    assert prefetched_context(None) is None
    partial = full_prefetch()
    partial["observations"] = None
    assert prefetched_context(partial) is None
    bad = full_prefetch()
    bad["patient"] = {"resourceType": "Practitioner"}
    assert prefetched_context(bad) is None
    ctx = prefetched_context(full_prefetch())
    assert ctx is not None and "Medication/amox" in ctx.included
    orders = draft_orders({"resourceType": "Bundle", "entry": [
        {"resource": draft("a/b c", "SYN-PRD-0008", "x")}, {"resource": {"resourceType": "ServiceRequest", "id": "s"}}]})
    assert [o.id for o in orders] == ["a-b-c"]
    assert orders[0].timing is not None and orders[0].code == "SYN-PRD-0008"
