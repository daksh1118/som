"""Prometheus metrics: present, bounded, and free of PHI."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.agent_api.app import get_principal
from services.common import metrics
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, body, build, draft

PATIENT = "Patient/p1"


@pytest.fixture
def api() -> TestClient:
    client, _ = build(FakeFHIR())
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    return client


def _scrape(client: TestClient) -> str:
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    return str(r.text)


def test_check_metrics_recorded_without_phi(api: TestClient) -> None:
    with api:
        res = api.post(
            "/v1/checks",
            json=body(draft("d1", "Synfarin 5"), draft("d2", "Synaspirin 75")),
            headers={"Idempotency-Key": "m1"},
        ).json()
        api.get(f"/v1/checks/{res['id']}")  # 503 (no DB) but still counted under the route template
        text = _scrape(api)
    for name in (
        "som_check_duration_seconds_bucket",
        "som_workflow_step_duration_seconds_bucket",
        "som_check_results_total",
        "som_findings_total",
        "som_http_requests_total",
        "som_kb_loaded",
    ):
        assert name in text
    assert 'trigger="rest"' in text
    assert re.search(r'som_check_results_total\{check="C02",status="performed"\} [1-9]', text)
    assert 'route="/v1/checks/{check_id}"' in text
    assert 'som_degradations_total{dependency="db",mode="not_persisted"}' in text
    # No identifiers, check ids or drug text in any label or value.
    for leaked in ("p1", res["id"], "Synfarin", "Synaspirin", "u-doc"):
        assert leaked not in text
    assert 'le="0.3"' in text and 'le="0.6"' in text  # SLO thresholds are exact bucket bounds


def test_unmatched_paths_are_not_labelled_raw(api: TestClient) -> None:
    with api:
        api.get("/v1/patients-typo/Patient-123456")
        text = _scrape(api)
    assert "Patient-123456" not in text
    assert 'route="unmatched"' in text


def test_metrics_not_in_openapi(api: TestClient) -> None:
    with api:
        assert "/metrics" not in api.get("/openapi.json").json()["paths"]


def test_degraded_rejects_unknown_dependency() -> None:
    with pytest.raises(ValueError, match="unknown dependency"):
        metrics.degraded("Patient/p1", "x")


def test_multiprocess_render(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    body_, ctype = metrics.render()
    assert ctype.startswith("text/plain")
    assert isinstance(body_, bytes)
