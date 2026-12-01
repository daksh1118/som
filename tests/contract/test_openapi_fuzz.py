"""Schemathesis fuzzing of the OpenAPI 3.1 document (specification §QUALITY: "Schemathesis fuzzing").

Every operation is exercised in-process with generated (valid and invalid) inputs as an
authenticated doctor. The app runs without PostgreSQL, so routes needing the store answer
503: that is the documented degradation and is allowed.

Invariants for every response:

* never a 500 or an unhandled exception (malformed input is the client's problem: 4xx);
* every error is RFC 9457 ``application/problem+json`` with ``type``, ``title`` and ``status``
  (except the readiness probe, whose 503 body is the component report);
* error bodies never echo request input (no reflected PHI).

Run with more examples: ``SOM_FUZZ_EXAMPLES=200 uv run pytest tests/contract/test_openapi_fuzz.py``.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
import schemathesis
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings

from services.agent_api.app import create_app, get_principal
from services.asr.client import AUDIO_TYPES
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, build


@schemathesis.serializer(*sorted(AUDIO_TYPES))
def _audio(_ctx: Any, value: Any) -> bytes:
    """Dictation uploads: generated binary strings are sent as raw bytes."""
    return value if isinstance(value, bytes) else str(value).encode()


_client, _state = build(FakeFHIR())
APP = create_app(_state)
APP.dependency_overrides[get_principal] = lambda: DOCTOR
schema = schemathesis.openapi.from_asgi("/openapi.json", APP)

EXAMPLES = int(os.environ.get("SOM_FUZZ_EXAMPLES", "15"))
CANARY = "ZZFUZZCANARYZZ"


@pytest.fixture(scope="module", autouse=True)
def _lifespan() -> Any:
    """Run the app's lifespan (installs state) for the whole module."""
    with _client:
        yield


@schema.parametrize()
@settings(
    max_examples=EXAMPLES,
    deadline=None,
    suppress_health_check=list(HealthCheck),
    derandomize=True,  # reproducible in CI
)
def test_api_never_500_and_errors_are_problem_json(case: schemathesis.Case[Any]) -> None:
    response = case.call(headers={"Idempotency-Key": "fuzz-key"})
    status = response.status_code
    assert status != 500, f"{case.method} {case.path} → 500"
    assert status < 500 or status == 503, f"{case.method} {case.path} → {status}"
    if status >= 400 and not case.path.startswith("/health/"):  # readiness reports its components as JSON
        raw = response.headers.get("content-type") or [""]
        ctype = str(raw[0] if isinstance(raw, list) else raw)
        assert ctype.startswith("application/problem+json"), f"{case.method} {case.path} → {status} {ctype}"
        body = response.json()
        assert {"type", "title", "status"} <= set(body), body
        assert body["status"] == status


def test_error_bodies_do_not_reflect_input() -> None:
    """A malformed body containing a canary must not come back in the problem details."""
    with TestClient(APP) as c:
        r = c.post(
            "/v1/checks",
            json={"patient_ref": CANARY, "draft_orders": [{"id": CANARY, "text": CANARY, "dose": "x"}]},
            headers={"Idempotency-Key": "fuzz-canary"},
        )
    assert r.status_code == 422
    assert CANARY not in r.text
