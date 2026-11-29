from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from services.agent_api.app import create_app
from services.common.auth import TokenVerifier
from services.common.config import get_settings
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import body, build
from tests.unit.test_auth import SETTINGS, _FakeJWKS, _token


def test_production_lifespan_directory_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real dependency wiring (lazy Redis/DB/FHIR clients) with the KB loaded from disk."""
    monkeypatch.setenv("SOM_ENVIRONMENT", "test")
    monkeypatch.setenv("SOM_KB__SOURCE", "directory")
    monkeypatch.setenv("SOM_FHIR__BASE_URL", "http://127.0.0.1:1/fhir")
    monkeypatch.setenv("SOM_DATABASE__URL", "postgresql+asyncpg://x:y@127.0.0.1:1/z")
    monkeypatch.setenv("SOM_TELEMETRY__LOG_JSON", "false")
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            assert client.get("/health/live").status_code == 200
            ready = client.get("/health/ready")
            assert ready.status_code == 503
            comp = ready.json()["components"]
            assert comp["kb"]["ok"] is True and comp["kb"]["synthetic"] is True
            assert comp["db"]["ok"] is False and comp["fhir"]["ok"] is False
    finally:
        get_settings.cache_clear()


def test_bearer_token_is_verified() -> None:
    client, _ = build(FakeFHIR())
    client.app.state.verifier = TokenVerifier(SETTINGS, jwks_client=_FakeJWKS())  # type: ignore[attr-defined,arg-type]
    with client:
        client.app.state.verifier = TokenVerifier(SETTINGS, jwks_client=_FakeJWKS())  # type: ignore[attr-defined,arg-type]
        token = _token(sub="u-doc", fhirUser="Practitioner/doc-1", realm_access={"roles": ["doctor"]},
                       tenant_id="t1", facility_ids=["f1"])
        ok = client.post("/v1/checks", json=body(), headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "a"})
        assert ok.status_code == 200, ok.text
        bad = client.post("/v1/checks", json=body(), headers={"Authorization": "Bearer nope", "Idempotency-Key": "b"})
        assert bad.status_code == 401
        assert bad.json()["type"].endswith("/unauthenticated")
