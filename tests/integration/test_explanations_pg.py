"""SSE explanations for a stored check (needs SOM_TEST_DATABASE_URL)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from services.agent_api.app import get_principal
from services.common.auth import Principal, Role
from services.llm_gateway.client import ScriptedLLM
from services.llm_gateway.gateway import LLMGateway
from tests.fhir_fake import FakeFHIR
from tests.integration.conftest import DB_URL
from tests.unit.test_api import DOCTOR, body, build, draft


@pytest.fixture
async def engine(migrated: None) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(str(DB_URL), poolclass=NullPool, connect_args={"server_settings": {"role": "som_app"}})
    yield eng
    await eng.dispose()


@pytest.fixture
def env(engine: AsyncEngine) -> Iterator[tuple[TestClient, Any]]:
    tc, state = build(FakeFHIR())
    state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    tc.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with tc:
        yield tc, state


def events(raw: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in raw.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_sse_stream_with_llm_rejection_and_template(env: tuple[TestClient, Any]) -> None:
    tc, state = env
    res = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers={"Idempotency-Key": str(uuid.uuid4())}).json()
    visible = [a for a in res["alerts"] if a["primary"] and a["tier"] != "suppressed"]
    hallucinating = {"summary": "Interaction", "language": "en", "management": "Give 40 mg rosuvastatin.",
                     "rationale": "Unsupported claim."}
    state.llm = LLMGateway(state.settings.llm, ScriptedLLM(*[hallucinating] * len(visible)))
    r = tc.get(f"/v1/checks/{res['id']}/explanations?language=en")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = events(r.text)
    assert evs[-1] == ("done", {"count": len(visible)})
    exps = [d for e, d in evs if e == "explanation"]
    assert len(exps) == len(visible)
    assert all(e["source"] == "template" and e["verifier_rejections"] for e in exps)  # every hallucination blocked


def test_sse_hindi_templates_and_access(env: tuple[TestClient, Any]) -> None:
    tc, _ = env
    res = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers={"Idempotency-Key": str(uuid.uuid4())}).json()
    evs = events(tc.get(f"/v1/checks/{res['id']}/explanations?language=hi").text)
    assert all(d["language"] == "hi" for e, d in evs if e == "explanation")
    stranger = DOCTOR.model_copy(update={"user_id": "u-x", "fhir_user": "Practitioner/none"})
    tc.app.dependency_overrides[get_principal] = lambda: stranger  # type: ignore[attr-defined]
    assert tc.get(f"/v1/checks/{res['id']}/explanations").status_code == 403
    tc.app.dependency_overrides[get_principal] = lambda: Principal(  # type: ignore[attr-defined]
        user_id="aud", tenant_id="t1", roles=frozenset({Role.AUDITOR}))
    assert tc.get(f"/v1/checks/{res['id']}/explanations?language=xx").status_code == 422
