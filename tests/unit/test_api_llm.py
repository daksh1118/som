from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from services.agent_api.app import get_principal
from services.common.auth import Role
from services.llm_gateway.client import ScriptedLLM
from services.llm_gateway.gateway import LLMGateway
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, build


@pytest.fixture
def env() -> Iterator[tuple[TestClient, object]]:
    client, state = build(FakeFHIR())
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with client:
        yield client, state


def test_extract_without_llm_uses_rule_parser(env: tuple[TestClient, object]) -> None:
    client, _ = env
    r = client.post("/v1/extract/medication-orders", json={"text": "Tab Synthamol 500 1-0-1 x 5 days\nSynfarin 5mg OD"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["requires_confirmation"] is True and body["source"] == "rule_based"
    assert [d["normalisation"]["product_id"] for d in body["drafts"]] == ["prd.synthamol-500", "prd.synfarin-5"]


def test_extract_with_llm_ranks_ambiguous_brand(env: tuple[TestClient, object]) -> None:
    client, state = env
    state.llm = LLMGateway(state.settings.llm, ScriptedLLM(  # type: ignore[attr-defined]
        {"orders": [{"drug_text": "Synprazol 20", "frequency": 2, "period": 1, "period_unit": "d"}]},
        {"choice": "prd.synprazole-20"}))
    body = client.post("/v1/extract/medication-orders", json={"text": "Synprazol 20 BD"}).json()
    (d,) = body["drafts"]
    assert body["source"] == "llm"
    assert d["normalisation"]["status"] == "needs_clinician_selection"  # LLM never resolves on its own
    assert d["normalisation"]["candidates"][0]["product_id"] == "prd.synprazole-20"


def test_normalize_with_rank(env: tuple[TestClient, object]) -> None:
    client, state = env
    state.llm = LLMGateway(state.settings.llm, ScriptedLLM({"choice": "prd.synvastin-20"}))  # type: ignore[attr-defined]
    r = client.post("/v1/normalize?rank=true", json={"text": "Synprazol 20"}).json()
    assert r["method"] == "ranker" and r["candidates"][0]["product_id"] == "prd.synvastin-20"


def test_extract_requires_clinical_role(env: tuple[TestClient, object]) -> None:
    client, _ = env
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR.model_copy(  # type: ignore[attr-defined]
        update={"roles": frozenset({Role.ADMIN})})
    assert client.post("/v1/extract/medication-orders", json={"text": "x"}).status_code == 403


def test_explanations_need_the_store(env: tuple[TestClient, object]) -> None:
    client, _ = env
    assert client.get("/v1/checks/00000000-0000-0000-0000-000000000000/explanations").status_code == 503
