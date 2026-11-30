"""Fake dependency servers for process-level chaos tests (each runs as its own OS process).

    python -m tests.chaos.fakes fhir 18080
    python -m tests.chaos.fakes terminology 18081
    python -m tests.chaos.fakes llm 18082
    python -m tests.chaos.fakes idp 18083 --jwks path/to/jwks.json
    python -m tests.chaos.fakes redis 18084
    python -m tests.chaos.fakes population 18085 --patients 500    (load tests)

The chaos tests SIGKILL these processes to simulate a dependency outage, exactly as a crashed
container or a network partition would look to the agent API (connection refused / reset).
All data is synthetic.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tests.fhir_fake import FakeFHIR, patient_record

SNOMED = "http://snomed.info/sct"
#: Synthetic SNOMED hierarchy for the chaos patient (concept → itself + ancestors).
HIERARCHY: dict[str, tuple[str, ...]] = {
    "22298006": ("22298006", "56265001", "64572001"),
    "195967001": ("195967001", "64572001"),
}


def fhir_app() -> Starlette:
    """FakeFHIR over real HTTP. ``POST /_control/condition`` replaces the SNOMED condition code."""
    record = patient_record()
    record["Condition"].append(
        {
            "resourceType": "Condition",
            "id": "c-snomed",
            "subject": {"reference": "Patient/p1"},
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "code": {"coding": [{"system": SNOMED, "code": "22298006"}]},
        }
    )
    fake = FakeFHIR(record, page_size=50)

    async def control(request: Request) -> Response:
        code = (await request.json())["code"]
        record["Condition"][-1]["code"]["coding"][0]["code"] = code
        return JSONResponse({"ok": True})

    async def proxy(request: Request) -> Response:
        req = httpx.Request(request.method, str(request.url), content=await request.body())
        res = fake.handle(req)
        return Response(res.content, status_code=res.status_code, media_type="application/fhir+json")

    return Starlette(
        routes=[
            Route("/_control/condition", control, methods=["POST"]),
            Route("/{path:path}", proxy, methods=["GET", "POST"]),
        ]
    )


def terminology_app() -> Starlette:
    """``ValueSet/$expand`` for ``ecl/>>code``; counts calls at ``/_calls``."""
    calls = {"n": 0}

    async def expand(request: Request) -> Response:
        calls["n"] += 1
        code = request.query_params["url"].rsplit(">>", 1)[1]
        contains = [{"system": SNOMED, "code": c} for c in HIERARCHY.get(code, ())]
        return JSONResponse({"resourceType": "ValueSet", "expansion": {"contains": contains}})

    async def count(_: Request) -> Response:
        return JSONResponse(calls)

    return Starlette(routes=[Route("/fhir/ValueSet/$expand", expand), Route("/_calls", count)])


def llm_app() -> Starlette:
    """OpenAI-compatible chat completions. Extraction requests get an order copied from the text."""

    async def complete(request: Request) -> Response:
        body: dict[str, Any] = await request.json()
        wanted = json.dumps(body.get("response_format", body.get("guided_json", {})))
        content: dict[str, Any]
        if '"orders"' in wanted:
            content = {"orders": [{"drug_text": "Synfarin", "strength_value": 5, "strength_unit": "mg",
                                   "frequency": 1, "period": 1, "period_unit": "d"}]}
        else:
            content = {"choice": "none"}
        return JSONResponse({"choices": [{"message": {"role": "assistant", "content": json.dumps(content)}}]})

    return Starlette(routes=[Route("/v1/chat/completions", complete, methods=["POST"])])


def population_app(n: int) -> Starlette:
    """Multi-patient FHIR server for load tests: reads by id, searches filtered by patient."""
    from tests.load.population import population  # noqa: PLC0415

    people = population(n)
    capability = Response(b'{"resourceType":"CapabilityStatement"}', media_type="application/fhir+json")

    async def handle(request: Request) -> Response:
        path = request.path_params["path"].strip("/")
        if path == "metadata":
            return capability
        rtype, _, rid = path.partition("/")
        if rtype == "Patient" and rid:
            rec = people.get(rid)
            if rec is None:
                return JSONResponse({"resourceType": "OperationOutcome"}, status_code=404)
            return Response(_bytes(rid, "Patient"), media_type="application/fhir+json")
        ref = request.query_params.get("patient") or request.query_params.get("subject") or ""
        return Response(_bytes(ref.rsplit("/", 1)[-1], rtype), media_type="application/fhir+json")

    cache: dict[tuple[str, str], bytes] = {}

    def _bytes(pid: str, rtype: str) -> bytes:
        """Pre-serialised responses: keep the fake's own cost far below the service's."""
        key = (pid, rtype)
        if key not in cache:
            rec = people.get(pid, {})
            if rtype == "Patient":
                doc: dict[str, Any] = rec["Patient"][0]
            else:
                entries = [{"resource": r, "search": {"mode": "match"}} for r in rec.get(rtype, [])]
                doc = {"resourceType": "Bundle", "type": "searchset", "entry": entries, "link": []}
            cache[key] = json.dumps(doc).encode()
        return cache[key]

    return Starlette(routes=[Route("/fhir/{path:path}", handle)])


def smart_app(key_path: Path, base: str) -> Starlette:
    """SMART App Launch v2 authorization server + FHIR server on one origin (e2e tests).

    ``/fhir/.well-known/smart-configuration`` → discovery; ``/auth/authorize`` checks the request
    and redirects with a one-time code bound to the PKCE challenge; ``/auth/token`` verifies the
    S256 verifier and returns an RS256 access token for a synthetic doctor, with ``patient`` p1.
    ``/jwks`` serves the public key the agent API verifies against. CORS is open, as on real
    SMART servers (the browser calls discovery and the token endpoint directly).
    """
    import base64  # noqa: PLC0415
    import hashlib  # noqa: PLC0415
    import secrets  # noqa: PLC0415
    import time  # noqa: PLC0415

    import jwt  # noqa: PLC0415
    from cryptography.hazmat.primitives.serialization import load_pem_private_key  # noqa: PLC0415
    from starlette.middleware import Middleware  # noqa: PLC0415
    from starlette.middleware.cors import CORSMiddleware  # noqa: PLC0415
    from starlette.responses import RedirectResponse  # noqa: PLC0415

    key = load_pem_private_key(key_path.read_bytes(), password=None)
    kid = "e2e"
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))  # type: ignore[arg-type]
    codes: dict[str, dict[str, str]] = {}
    fhir = fhir_app()

    async def discovery(_: Request) -> Response:
        return JSONResponse({
            "authorization_endpoint": f"{base}/auth/authorize",
            "token_endpoint": f"{base}/auth/token",
            "code_challenge_methods_supported": ["S256"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "capabilities": ["launch-ehr", "launch-standalone", "client-public", "context-ehr-patient",
                             "permission-v2", "sso-openid-connect"],
        })

    async def authorize(request: Request) -> Response:
        q = request.query_params
        if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        code = secrets.token_urlsafe(16)
        codes[code] = {"challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"], "client_id": q["client_id"]}
        return RedirectResponse(f"{q['redirect_uri']}?code={code}&state={q['state']}", status_code=302)

    async def token(request: Request) -> Response:
        from urllib.parse import parse_qsl  # noqa: PLC0415 (no python-multipart dependency)

        form = dict(parse_qsl((await request.body()).decode()))
        pending = codes.pop(str(form.get("code")), None)  # single use
        if pending is None or form.get("redirect_uri") != pending["redirect_uri"]:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        digest = hashlib.sha256(str(form.get("code_verifier")).encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != pending["challenge"]:
            return JSONResponse({"error": "invalid_grant", "error_description": "PKCE"}, status_code=400)
        now = int(time.time())
        claims = {
            "sub": "u-doc", "tenant_id": "t1", "realm_access": {"roles": ["doctor"]}, "facility_ids": ["f1"],
            "fhirUser": "Practitioner/doc-1", "department": "medicine", "iss": f"{base}/auth",
            "aud": "som-polypharmacy", "iat": now, "exp": now + 600, "scope": "launch openid fhirUser",
        }
        access = jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})  # type: ignore[arg-type]
        return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": 600,
                             "scope": claims["scope"], "patient": "p1"})

    async def keys(_: Request) -> Response:
        return JSONResponse({"keys": [{**jwk, "kid": kid, "use": "sig", "alg": "RS256"}]})

    return Starlette(
        routes=[
            Route("/fhir/.well-known/smart-configuration", discovery),
            Route("/auth/authorize", authorize),
            Route("/auth/token", token, methods=["POST"]),
            Route("/jwks", keys),
            *fhir.routes,
        ],
        middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"],
                               allow_headers=["*"])],
    )


def population_factory() -> Starlette:
    """uvicorn factory for multi-worker population fakes (size from ``SOM_FAKE_PATIENTS``)."""
    import os  # noqa: PLC0415

    return population_app(int(os.environ.get("SOM_FAKE_PATIENTS", "500")))


def idp_app(jwks_path: Path) -> Starlette:
    """Serves a JWKS document (the tests sign tokens with the matching private key)."""
    jwks = json.loads(jwks_path.read_text(encoding="utf-8"))

    async def keys(_: Request) -> Response:
        return JSONResponse(jwks)

    return Starlette(routes=[Route("/jwks", keys)])


def main(argv: list[str]) -> None:  # pragma: no cover (process entrypoint)
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=["fhir", "terminology", "llm", "idp", "redis", "population", "smart"])
    parser.add_argument("port", type=int)
    parser.add_argument("--jwks", type=Path)
    parser.add_argument("--patients", type=int, default=500)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--key", type=Path, help="PEM private key (smart)")
    args = parser.parse_args(argv)
    if args.kind == "population" and args.workers > 1:
        import os  # noqa: PLC0415

        os.environ["SOM_FAKE_PATIENTS"] = str(args.patients)
        uvicorn.run("tests.chaos.fakes:population_factory", factory=True, host="127.0.0.1", port=args.port,
                    workers=args.workers, log_level="warning", access_log=False)
        return
    if args.kind == "redis":
        from fakeredis import TcpFakeServer  # noqa: PLC0415

        TcpFakeServer(("127.0.0.1", args.port)).serve_forever()
        return
    factories: dict[str, Callable[[], Starlette]] = {
        "fhir": fhir_app,
        "terminology": terminology_app,
        "llm": llm_app,
        "idp": lambda: idp_app(args.jwks),
        "population": lambda: population_app(args.patients),
        "smart": lambda: smart_app(args.key, f"http://127.0.0.1:{args.port}"),
    }
    app = factories[args.kind]()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
