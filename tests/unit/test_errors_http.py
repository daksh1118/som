from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from services.common.errors import (
    PROBLEM_JSON,
    DependencyUnavailableError,
    KBIntegrityError,
    KBNotLoadedError,
    NotFoundError,
)
from services.common.http import install_problem_handlers


class _Body(BaseModel):
    dose_mg: int


def _app() -> FastAPI:
    app = FastAPI()
    install_problem_handlers(app)

    @app.get("/kb")
    async def kb() -> None:
        raise KBNotLoadedError()

    @app.get("/missing")
    async def missing() -> None:
        raise NotFoundError("Check not found.", check_id="c1")

    @app.get("/http")
    async def http() -> None:
        raise HTTPException(status_code=418, detail="teapot")

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret patient detail")

    @app.post("/body")
    async def body(b: _Body) -> int:
        return b.dose_mg

    return app


client = TestClient(_app(), raise_server_exceptions=False)


def test_kb_not_loaded_is_503_problem() -> None:
    r = client.get("/kb")
    assert r.status_code == 503
    assert r.headers["content-type"] == PROBLEM_JSON
    body = r.json()
    assert body["type"].endswith("/kb-not-loaded")
    assert body["title"] == "Medication safety check unavailable"
    assert body["dependency"] == "knowledge_base"
    assert body["instance"] == "/kb"


def test_not_found_extension_member() -> None:
    body = client.get("/missing").json()
    assert body["status"] == 404
    assert body["check_id"] == "c1"


def test_http_exception_rendered_as_problem() -> None:
    r = client.get("/http")
    assert r.status_code == 418
    assert r.headers["content-type"] == PROBLEM_JSON


def test_unhandled_error_leaks_nothing() -> None:
    r = client.get("/boom")
    assert r.status_code == 500
    assert "secret" not in r.text
    assert r.json()["title"] == "Internal error"


def test_validation_error_omits_input_values() -> None:
    r = client.post("/body", json={"dose_mg": "Ramesh Kumar"})
    assert r.status_code == 422
    assert "Ramesh" not in r.text
    assert r.json()["errors"][0]["loc"] == ["body", "dose_mg"]


def test_domain_error_subclasses() -> None:
    e = DependencyUnavailableError("fhir", "FHIR server unreachable.")
    assert e.dependency == "fhir"
    assert e.to_problem().status == 503
    ki = KBIntegrityError("bad", ["p1"])
    assert ki.problems == ["p1"]
    assert ki.to_problem().model_dump()["problems"] == ["p1"]
