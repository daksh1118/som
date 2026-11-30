"""Process-level chaos: the real agent API process against real dependency processes that are SIGKILLed.

Specification §PERFORMANCE AND SCALE: "Chaos tests: kill the LLM, terminology and FHIR services
and assert the degradation behaviour". The API runs as its own OS process, configured only
through ``SOM_*`` environment variables, as in a deployment. Each dependency is a separate
process (``tests/chaos/fakes.py``) killed with SIGKILL mid-run and restarted on the same port,
so the API sees what a crashed pod looks like (connection refused) and must recover by itself.

| killed           | expected                                                                          |
|------------------|-----------------------------------------------------------------------------------|
| terminology      | cached map → banner, C04 performed; unknown code → banner, C04 PARTIAL; recovers   |
| FHIR             | drafts only + "Patient history unavailable"; C03 NOT_PERFORMED; readiness fails; recovers |
| LLM              | extraction falls back to the rule-based parser (200); recovers to the model          |
| Redis            | checks still run (cache bypassed); recovers                                       |
| KB not loaded    | 503 "Medication safety check unavailable"; readiness fails                         |
| PostgreSQL       | (down for the whole run) result returned with persisted=false + banner            |

In every row ``may_state_no_problems`` is false and prescribing is never blocked.
Run alone with ``pytest -m chaos``.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from services.agent_api.workflow import BANNER_HISTORY, BANNER_NOT_RECORDED
from services.context.terminology import BANNER_TERMINOLOGY_CACHED, BANNER_TERMINOLOGY_DOWN

pytestmark = [pytest.mark.chaos, pytest.mark.skipif(sys.platform == "emscripten", reason="needs processes")]

REPO = Path(__file__).resolve().parents[2]
ISSUER_PATH = "/realms/som"
AUDIENCE = "som-polypharmacy"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def popen(argv: list[str], env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    """Start a child in its own process group, so :func:`kill_tree` can reach its workers too."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    return subprocess.Popen(  # noqa: S603 (fixed argv, test-only)
        argv, cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, start_new_session=sys.platform != "win32",
    )


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """SIGKILL a process and every descendant (uvicorn workers outlive their supervisor on Windows)."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)  # noqa: S603, S607
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, 9)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=10)


def wait_port(port: int, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return
        time.sleep(0.05)
    raise TimeoutError(f"port {port} did not open")


class Service:
    """One fake dependency process; ``kill()`` is SIGKILL (no graceful shutdown)."""

    def __init__(self, kind: str, *extra: str) -> None:
        self.kind, self.extra, self.port = kind, extra, free_port()
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> Service:
        self.proc = popen([sys.executable, "-m", "tests.chaos.fakes", self.kind, str(self.port), *self.extra])
        wait_port(self.port)
        return self

    def kill(self) -> None:
        if self.proc is not None:
            kill_tree(self.proc)
            self.proc = None


class Env:
    def __init__(self) -> None:
        self.services: dict[str, Service] = {}
        self.api: subprocess.Popen[bytes] | None = None
        self.api_port = 0
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = uuid.uuid4().hex

    def token(self) -> str:
        now = int(time.time())
        idp = self.services["idp"].port
        claims = {
            "sub": "u-doc", "tenant_id": "t1", "realm_access": {"roles": ["doctor"]}, "facility_ids": ["f1"],
            "fhirUser": "Practitioner/doc-1", "iss": f"http://127.0.0.1:{idp}{ISSUER_PATH}", "aud": AUDIENCE,
            "iat": now, "exp": now + 600,
        }
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})

    def api_env(self, **overrides: str) -> dict[str, str]:
        s = self.services
        env = {k: v for k, v in os.environ.items() if not k.startswith("SOM_")}
        env.update(
            {
                "SOM_ENVIRONMENT": "local",
                "SOM_KB__SOURCE": "directory",
                "SOM_KB__ALLOW_SYNTHETIC": "true",
                "SOM_FHIR__BASE_URL": f"http://127.0.0.1:{s['fhir'].port}/fhir",
                "SOM_FHIR__REQUEST_TIMEOUT_S": "0.5",
                "SOM_FHIR__CONTEXT_BUDGET_S": "1.5",
                "SOM_TERMINOLOGY__BASE_URL": f"http://127.0.0.1:{s['terminology'].port}/fhir",
                "SOM_TERMINOLOGY__REFRESH_S": "1",  # maps go stale fast, so an outage is visible
                "SOM_LLM__BASE_URL": f"http://127.0.0.1:{s['llm'].port}",
                "SOM_LLM__MODEL": "fake",
                "SOM_AUTH__ISSUER": f"http://127.0.0.1:{s['idp'].port}{ISSUER_PATH}",
                "SOM_AUTH__JWKS_URL": f"http://127.0.0.1:{s['idp'].port}/jwks",
                "SOM_AUTH__AUDIENCE": AUDIENCE,
                "SOM_REDIS__URL": f"redis://127.0.0.1:{s['redis'].port}/0",
                "SOM_REDIS__CONTEXT_TTL_S": "1",
                # No PostgreSQL in this run: the "DB down" row holds throughout.
                "SOM_DATABASE__URL": f"postgresql+asyncpg://som@127.0.0.1:{free_port()}/som",
                "SOM_TELEMETRY__LOG_LEVEL": "WARNING",
                "SOM_SERVER_WORKERS": "1",
                "PYTHONPATH": str(REPO),
            }
        )
        env.pop("PROMETHEUS_MULTIPROC_DIR", None)
        env.update(overrides)
        return env

    def start_api(self, **overrides: str) -> tuple[subprocess.Popen[bytes], int]:
        port = free_port()
        proc = popen([sys.executable, "-m", "services.agent_api.serve"], self.api_env(SOM_SERVER_PORT=str(port), **overrides))
        wait_port(port, timeout=60)
        return proc, port


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Env]:
    e = Env()
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(e.key.public_key()))
    jwks = tmp_path_factory.mktemp("idp") / "jwks.json"
    jwks.write_text(json.dumps({"keys": [{**jwk, "kid": e.kid, "use": "sig", "alg": "RS256"}]}), encoding="utf-8")
    e.services = {
        "fhir": Service("fhir"),
        "terminology": Service("terminology"),
        "llm": Service("llm"),
        "idp": Service("idp", "--jwks", str(jwks)),
        "redis": Service("redis"),
    }
    try:
        for s in e.services.values():
            s.start()
        e.api, e.api_port = e.start_api()
        yield e
    finally:
        if e.api is not None:
            kill_tree(e.api)
        for s in e.services.values():
            s.kill()


def client(e: Env, port: int | None = None) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port or e.api_port}",
        headers={"Authorization": f"Bearer {e.token()}"},
        timeout=10,
    )


CHECK = {
    "patient_ref": "Patient/p1",
    "draft_orders": [
        {"id": "d1", "text": "Synbrufen 400", "dose": {"value": 1, "unit": "{tablet}"},
         "timing": {"frequency": 1, "period": 1, "period_unit": "d"}},
        {"id": "d2", "text": "Synfarin 5", "dose": {"value": 1, "unit": "{tablet}"},
         "timing": {"frequency": 1, "period": 1, "period_unit": "d"}},
    ],
    "options": {},
}


def check(e: Env) -> tuple[dict[str, Any], float]:
    with client(e) as c:
        t0 = time.perf_counter()
        r = c.post("/v1/checks", json=CHECK, headers={"Idempotency-Key": uuid.uuid4().hex})
        elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    assert body["may_state_no_problems"] is False
    return body, elapsed


def status(res: dict[str, Any], code: str) -> str:
    return str(next(c["status"] for c in res["checks"] if c["code"] == code))


def set_condition(e: Env, code: str) -> None:
    httpx.post(f"http://127.0.0.1:{e.services['fhir'].port}/_control/condition", json={"code": code}).raise_for_status()
    time.sleep(1.2)  # context cache TTL is 1 s in this run


def test_baseline_all_up_db_down(env: Env) -> None:
    check(env)  # first DB failure opens the breaker (bounded by the 1 s connect timeout)
    res, elapsed = check(env)
    assert elapsed < 1.0, res["workflow"]  # DB skipped while the breaker is open
    assert BANNER_HISTORY not in res["banners"]
    assert BANNER_NOT_RECORDED in res["banners"] and res["persisted"] is False  # PostgreSQL row
    assert status(res, "C03") == "performed"
    assert status(res, "C04") == "performed"
    assert not {BANNER_TERMINOLOGY_CACHED, BANNER_TERMINOLOGY_DOWN} & set(res["banners"])
    assert any(s["outcome"] == "terminology expanded" for s in res["workflow"])


def test_terminology_killed(env: Env) -> None:
    term = env.services["terminology"]
    time.sleep(1.2)  # the known concept's map is now stale: the API must call the server
    term.kill()
    try:
        res, _ = check(env)  # server down → the stale cached map is used, with a warning
        assert BANNER_TERMINOLOGY_CACHED in res["banners"]
        assert status(res, "C04") == "performed"

        set_condition(env, "195967001")  # never expanded: nothing cached
        res, _ = check(env)
        assert BANNER_TERMINOLOGY_DOWN in res["banners"]
        assert status(res, "C04") == "partial"
        c04 = next(c for c in res["checks"] if c["code"] == "C04")
        assert any("SNOMED hierarchy unavailable" in r for r in c04["reasons"])
    finally:
        term.start()
    res, _ = check(env)  # recovered without restarting the API
    assert not {BANNER_TERMINOLOGY_CACHED, BANNER_TERMINOLOGY_DOWN} & set(res["banners"])
    assert status(res, "C04") == "performed"
    set_condition(env, "22298006")


def test_fhir_killed(env: Env) -> None:
    fhir = env.services["fhir"]
    time.sleep(1.2)  # let the cached context expire
    fhir.kill()
    try:
        res, elapsed = check(env)
        assert BANNER_HISTORY in res["banners"]
        assert status(res, "C03") == "not_performed"
        assert any(f["kind"] == "ddi" for f in res["findings"])  # drafts still checked
        assert elapsed < 3.0, res["workflow"]  # within the S3 budget; never hangs
        with client(env) as c:
            ready = c.get("/health/ready")
        assert ready.status_code == 503 and ready.json()["components"]["fhir"]["ok"] is False
        with client(env) as c:  # the Kubernetes probe keeps the pod in service (it can answer, degraded)
            assert c.get("/health/ready", params={"scope": "pod"}).status_code == 200
    finally:
        fhir.start()
    res, _ = check(env)
    assert BANNER_HISTORY not in res["banners"]
    assert status(res, "C03") == "performed"


def test_llm_killed(env: Env) -> None:
    text = {"text": "Synfarin 5 mg once daily"}
    with client(env) as c:
        assert c.post("/v1/extract/medication-orders", json=text).json()["source"] == "llm"
    llm = env.services["llm"]
    llm.kill()
    try:
        with client(env) as c:
            r = c.post("/v1/extract/medication-orders", json=text)
        assert r.status_code == 200
        body = r.json()
        assert body["source"] == "rule_based" and body["requires_confirmation"] is True
        assert body["drafts"]
    finally:
        llm.start()
    with client(env) as c:
        assert c.post("/v1/extract/medication-orders", json=text).json()["source"] == "llm"


def test_redis_killed(env: Env) -> None:
    redis = env.services["redis"]
    redis.kill()
    try:
        check(env)
        res, elapsed = check(env)
        assert status(res, "C02") == "performed"
        assert elapsed < 1.0, res["workflow"]  # bounded timeouts + breaker: no hang on a dead cache
    finally:
        redis.start()
    check(env)


def test_kb_not_loaded(env: Env) -> None:
    proc, port = env.start_api(SOM_KB__SOURCE="database")  # KB from the (unreachable) database
    try:
        with client(env, port) as c:
            ready = c.get("/health/ready")
            assert ready.status_code == 503 and ready.json()["components"]["kb"]["ok"] is False
            assert c.get("/health/ready", params={"scope": "pod"}).status_code == 503  # no KB: out of service
            r = c.post("/v1/checks", json=CHECK, headers={"Idempotency-Key": "kb"})
        assert r.status_code == 503
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["title"] == "Medication safety check unavailable"
    finally:
        kill_tree(proc)
