"""SMART Backend Services sign-in: signed assertion, discovery, renewal, 401 retry, degradation."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from pydantic import SecretStr, ValidationError

from services.common.config import Environment, FHIRSettings, Settings, SMARTBackendSettings
from services.common.errors import ConfigurationError
from services.context.fhir_client import FHIRClient, FHIRUnavailableError
from services.context.smart_auth import (
    ASSERTION_TYPE,
    SMARTAuthError,
    SMARTBackendAuth,
    load_private_key,
    main,
    public_jwks,
)

BASE = "http://fhir.test/fhir"
TOKEN_URL = "http://auth.test/token"


def pem(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def smart(rsa_key: rsa.RSAPrivateKey) -> SMARTBackendSettings:
    return SMARTBackendSettings(client_id="som-agent", private_key=SecretStr(pem(rsa_key)), key_id="k1", scope="system/Patient.rs")


class AuthServer:
    """Fake SMART authorization server + FHIR server. Verifies every assertion like a real one."""

    def __init__(self, public: Any, *, expires_in: Any = 300, discovery: bool = True) -> None:
        self.public = public
        self.expires_in = expires_in
        self.discovery = discovery
        self.issued: list[str] = []
        self.revoked: set[str] = set()
        self.refuse = False
        self.token_body: dict[str, Any] | None = None
        self.fhir_calls: list[str | None] = []
        self.bodies: list[bytes] = []

    def handle(self, r: httpx.Request) -> httpx.Response:
        url = str(r.url)
        if url == f"{BASE}/.well-known/smart-configuration":
            if not self.discovery:
                return httpx.Response(404)
            return httpx.Response(200, json={"token_endpoint": TOKEN_URL,
                                             "capabilities": ["client-confidential-asymmetric"]})
        if url == TOKEN_URL:
            return self.token(r)
        auth = r.headers.get("Authorization")
        self.fhir_calls.append(auth)
        self.bodies.append(r.content)
        tok = (auth or "").removeprefix("Bearer ")
        if tok not in self.issued or tok in self.revoked:
            return httpx.Response(401)
        return httpx.Response(200, json={"resourceType": "Patient", "id": "1"})

    def token(self, r: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(r.content.decode()).items()}
        assert form["grant_type"] == "client_credentials"
        if self.public is not None:
            assert form["client_assertion_type"] == ASSERTION_TYPE
            header = jwt.get_unverified_header(form["client_assertion"])
            assert header["kid"] == "k1" and header["typ"] == "JWT"
            claims = jwt.decode(form["client_assertion"], self.public, algorithms=["RS384", "ES384"],
                                audience=TOKEN_URL)
            assert claims["iss"] == claims["sub"] == "som-agent"
            assert claims["exp"] - claims["iat"] <= 300 and claims["jti"]
        else:
            user, _, pw = base64.b64decode(r.headers["Authorization"].split()[1]).decode().partition(":")
            assert (user, pw) == ("som-agent", "s3cret")
        if self.refuse:
            return httpx.Response(401, json={"error": "invalid_client", "error_description": "secret detail"})
        if self.token_body is not None:
            return httpx.Response(200, json=self.token_body)
        value = f"tok-{len(self.issued) + 1}"
        self.issued.append(value)
        return httpx.Response(200, json={"access_token": value, "token_type": "Bearer",
                                         "expires_in": self.expires_in, "scope": form["scope"]})


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def auth_client(smart: SMARTBackendSettings, server: AuthServer, clock: Clock) -> tuple[SMARTBackendAuth, httpx.AsyncClient]:
    transport = httpx.MockTransport(server.handle)
    auth = SMARTBackendAuth(smart, BASE, transport=transport, clock=clock)
    return auth, httpx.AsyncClient(base_url=BASE + "/", auth=auth, transport=transport)


# --- the sign-in flow ---

async def test_discovers_signs_in_and_reuses_the_token(smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey) -> None:
    server = AuthServer(rsa_key.public_key())
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=smart), httpx.MockTransport(server.handle))
    assert (await fhir.read("Patient", "1"))["id"] == "1"
    assert (await fhir.read("Patient", "1"))["id"] == "1"
    assert server.issued == ["tok-1"] and server.fhir_calls == ["Bearer tok-1", "Bearer tok-1"]
    await fhir.aclose()


async def test_renews_before_expiry_and_keeps_a_valid_token_if_renewal_fails(
    smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey
) -> None:
    server, clock = AuthServer(rsa_key.public_key()), Clock()
    auth, http = auth_client(smart, server, clock)
    assert (await http.get("Patient/1")).status_code == 200
    clock.t += 250  # inside the 60 s renewal margin
    assert (await http.get("Patient/1")).status_code == 200
    assert server.issued == ["tok-1", "tok-2"]
    clock.t += 250
    server.refuse = True  # renewal fails, but tok-2 is still valid for 50 s
    assert (await http.get("Patient/1")).status_code == 200 and server.fhir_calls[-1] == "Bearer tok-2"
    clock.t += 100  # tok-2 has expired and renewal still fails
    with pytest.raises(SMARTAuthError):
        await http.get("Patient/1")
    await http.aclose()
    await auth.aclose()


async def test_rejected_token_gets_one_fresh_token_and_one_retry(
    smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey
) -> None:
    server = AuthServer(rsa_key.public_key())
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=smart), httpx.MockTransport(server.handle))
    await fhir.read("Patient", "1")
    server.revoked.add("tok-1")  # revoked early by the hospital
    await fhir.post_bundle({"resourceType": "Bundle", "type": "transaction", "entry": []})
    assert server.issued == ["tok-1", "tok-2"]
    assert server.fhir_calls[-2:] == ["Bearer tok-1", "Bearer tok-2"]
    assert server.bodies[-1] == server.bodies[-2] != b""  # the body was sent again on the retry
    server.revoked.add("tok-2")
    server.refuse = True
    with pytest.raises(FHIRUnavailableError, match="sign in"):
        await fhir.read("Patient", "1")
    await fhir.aclose()


async def test_concurrent_requests_share_one_sign_in(smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey) -> None:
    server = AuthServer(rsa_key.public_key())
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=smart), httpx.MockTransport(server.handle))
    await asyncio.gather(*(fhir.read("Patient", "1") for _ in range(10)))
    assert server.issued == ["tok-1"]
    await fhir.aclose()


async def test_refused_sign_in_degrades_without_leaking(smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey) -> None:
    server = AuthServer(rsa_key.public_key())
    server.refuse = True
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=smart), httpx.MockTransport(server.handle))
    with pytest.raises(FHIRUnavailableError, match="sign in") as exc:
        await fhir.read("Patient", "1")
    assert "secret detail" not in str(exc.value) and not server.fhir_calls  # no unauthenticated FHIR call
    assert await fhir.capability() is False  # readiness reports the FHIR dependency down
    await fhir.aclose()


@pytest.mark.parametrize("body", [
    {"token_type": "Bearer", "expires_in": 300},
    {"access_token": "x", "token_type": "mac", "expires_in": 300},
    {"access_token": "x", "token_type": "Bearer", "expires_in": -1},
    {"access_token": "x", "token_type": "Bearer", "expires_in": True},
])
async def test_malformed_token_responses_are_refused(
    smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey, body: dict[str, Any]
) -> None:
    server = AuthServer(rsa_key.public_key())
    server.token_body = body
    auth, http = auth_client(smart, server, Clock())
    with pytest.raises(SMARTAuthError):
        await auth.token()
    await http.aclose()
    await auth.aclose()


async def test_missing_expires_in_uses_a_short_default(smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey) -> None:
    server, clock = AuthServer(rsa_key.public_key()), Clock()
    server.token_body = {"access_token": "t", "token_type": "bearer"}
    auth, http = auth_client(smart, server, clock)
    tok = await auth.access_token()
    assert tok.expires_at == clock.t + 300 and tok.scope == "system/Patient.rs"
    await http.aclose()
    await auth.aclose()


async def test_client_secret_with_configured_token_url() -> None:
    server = AuthServer(None, discovery=False)
    s = SMARTBackendSettings(client_id="som-agent", auth_method="client_secret", client_secret=SecretStr("s3cret"),
                             token_url=TOKEN_URL)
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=s), httpx.MockTransport(server.handle))
    assert (await fhir.read("Patient", "1"))["id"] == "1"
    await fhir.aclose()


async def test_discovery_failure_and_https_requirement(smart: SMARTBackendSettings, rsa_key: rsa.RSAPrivateKey) -> None:
    server = AuthServer(rsa_key.public_key(), discovery=False)
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=smart), httpx.MockTransport(server.handle))
    with pytest.raises(FHIRUnavailableError, match="sign in"):
        await fhir.read("Patient", "1")
    await fhir.aclose()
    secure = FHIRClient(FHIRSettings(base_url=BASE, smart=smart), httpx.MockTransport(AuthServer(None).handle),
                        require_https=True)
    with pytest.raises(FHIRUnavailableError, match="sign in"):  # discovered endpoint is http
        await secure.read("Patient", "1")
    await secure.aclose()


async def test_es384_keys_work() -> None:
    key = ec.generate_private_key(ec.SECP384R1())
    s = SMARTBackendSettings(client_id="som-agent", private_key=SecretStr(pem(key)), key_id="k1", algorithm="ES384")
    server = AuthServer(key.public_key())
    fhir = FHIRClient(FHIRSettings(base_url=BASE, smart=s), httpx.MockTransport(server.handle))
    assert (await fhir.read("Patient", "1"))["id"] == "1"
    await fhir.aclose()


# --- keys, JWKS and settings ---

def test_key_checks(rsa_key: rsa.RSAPrivateKey, tmp_path: Path) -> None:
    ec_pem = pem(ec.generate_private_key(ec.SECP384R1()))
    with pytest.raises(ConfigurationError, match="RSA key"):
        load_private_key(SMARTBackendSettings(client_id="c", private_key=SecretStr(ec_pem), key_id="k"))
    with pytest.raises(ConfigurationError, match="P-384"):
        load_private_key(SMARTBackendSettings(client_id="c", private_key=SecretStr(pem(rsa_key)), key_id="k", algorithm="ES384"))
    with pytest.raises(ConfigurationError, match="unreadable"):
        load_private_key(SMARTBackendSettings(client_id="c", private_key_file=tmp_path / "missing.pem", key_id="k"))
    with pytest.raises(ConfigurationError, match="unreadable"):
        load_private_key(SMARTBackendSettings(client_id="c", private_key=SecretStr("not a key"), key_id="k"))


def test_jwks_command_prints_only_the_public_key(
    rsa_key: rsa.RSAPrivateKey, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key_file = tmp_path / "k.pem"
    key_file.write_text(pem(rsa_key))
    assert main(["jwks", "--key", str(key_file), "--kid", "k1"]) == 0
    jwks = json.loads(capsys.readouterr().out)
    (jwk,) = jwks["keys"]
    assert jwk["kid"] == "k1" and jwk["alg"] == "RS384" and jwk["kty"] == "RSA" and "d" not in jwk
    assert jwks == public_jwks(rsa_key, "k1", "RS384")
    signed = jwt.encode({"x": 1}, rsa_key, algorithm="RS384")
    assert jwt.decode(signed, jwt.PyJWK(jwk).key, algorithms=["RS384"]) == {"x": 1}
    assert main(["jwks", "--key", str(tmp_path / "nope.pem"), "--kid", "k1"]) == 2


def test_settings_validation(rsa_key: rsa.RSAPrivateKey, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        SMARTBackendSettings(client_id="c", key_id="k")
    with pytest.raises(ValidationError, match="exactly one"):
        SMARTBackendSettings(client_id="c", key_id="k", private_key=SecretStr("x"), private_key_file=tmp_path / "k.pem")
    with pytest.raises(ValidationError, match="key_id"):
        SMARTBackendSettings(client_id="c", private_key=SecretStr("x"))
    with pytest.raises(ValidationError, match="client_secret"):
        SMARTBackendSettings(client_id="c", auth_method="client_secret")
    smart = SMARTBackendSettings(client_id="c", private_key=SecretStr(pem(rsa_key)), key_id="k")
    with pytest.raises(ValidationError, match="not both"):
        FHIRSettings(bearer_token=SecretStr("t"), smart=smart)
    assert SMARTBackendSettings().client_id is None  # off by default


def test_production_refuses_weak_sign_in() -> None:
    secret = SMARTBackendSettings(client_id="c", auth_method="client_secret", client_secret=SecretStr("s"),
                                  token_url="http://auth.test/token")
    s = Settings(environment=Environment.PRODUCTION, fhir=FHIRSettings(smart=secret))
    with pytest.raises(ConfigurationError) as exc:
        s.assert_safe_for_environment()
    assert "private_key_jwt" in str(exc.value) and "https" in str(exc.value)


def test_settings_from_environment(monkeypatch: pytest.MonkeyPatch, rsa_key: rsa.RSAPrivateKey) -> None:
    monkeypatch.setenv("SOM_FHIR__SMART__CLIENT_ID", "som-agent")
    monkeypatch.setenv("SOM_FHIR__SMART__KEY_ID", "k1")
    monkeypatch.setenv("SOM_FHIR__SMART__PRIVATE_KEY", pem(rsa_key))
    smart = Settings().fhir.smart
    assert smart.client_id == "som-agent" and smart.key_id == "k1" and "system/Patient.rs" in smart.scope
