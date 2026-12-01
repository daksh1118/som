"""SMART Backend Services sign-in for the FHIR server (OAuth 2.0 client-credentials grant).

The service needs patient records without a user present (background rechecks, the outbox), so it
signs in as itself, following SMART App Launch 2.x "Backend Services":

1. Find the token endpoint: ``fhir.smart.token_url``, or ``[fhir base]/.well-known/smart-configuration``.
2. Sign a short-lived assertion JWT with our private key (``iss`` = ``sub`` = client id,
   ``aud`` = token endpoint, ``exp`` at most 5 minutes ahead, unique ``jti``, header ``kid``).
3. POST ``grant_type=client_credentials`` with the scope and the assertion, and receive an access token.
4. Use the token on every FHIR request until ``refresh_margin_s`` before it expires. One renewal at a
   time (single flight). If renewal fails while the current token is still valid, keep using it.
5. On a 401 from the FHIR server (token revoked early), get a new token and retry that request once.

Failures raise :class:`SMARTAuthError` (an ``httpx.HTTPError``). The FHIR client turns it into
"patient history unavailable", so a check degrades instead of failing. Tokens, assertions and
response bodies are never logged; only status codes and the OAuth ``error`` code are.

The hospital registers our public key with its authorization server: ``som-smart jwks``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from services.common import metrics
from services.common.config import SMARTBackendSettings
from services.common.errors import ConfigurationError
from services.common.logs import get_logger

log = get_logger(__name__)

ASSERTION_TYPE: Final = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
#: SMART: the assertion must expire no more than five minutes after it is issued.
ASSERTION_LIFETIME_S: Final = 300
#: Used when the token response leaves out ``expires_in`` (cautious: renew soon).
DEFAULT_EXPIRES_S: Final = 300

PrivateKey = rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey


class SMARTAuthError(httpx.HTTPError):
    """Signing in to the FHIR server's authorization server failed."""


@dataclass(frozen=True, slots=True)
class AccessToken:
    """An access token and when to stop using it (monotonic clock)."""

    value: str
    expires_at: float
    scope: str


def load_private_key(settings: SMARTBackendSettings) -> PrivateKey:
    """The configured signing key, checked against the algorithm.

    Raises:
        ConfigurationError: missing, unreadable, or the wrong key type for the algorithm.
    """
    try:
        if settings.private_key_file is not None:
            pem = settings.private_key_file.read_bytes()
        elif settings.private_key is not None:
            pem = settings.private_key.get_secret_value().encode()
        else:
            raise ConfigurationError("fhir.smart has no private key")
        key = serialization.load_pem_private_key(pem, password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigurationError(f"fhir.smart private key unreadable ({type(exc).__name__})") from exc
    if settings.algorithm == "RS384":
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
            raise ConfigurationError("fhir.smart.algorithm RS384 needs an RSA key of at least 2048 bits")
        return key
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP384R1):
        raise ConfigurationError("fhir.smart.algorithm ES384 needs an EC P-384 key")
    return key


def public_jwks(key: PrivateKey, key_id: str, algorithm: str) -> dict[str, Any]:
    """The JWK Set the hospital registers for this client (public part only)."""
    public = key.public_key()
    jwk: dict[str, Any] = (
        RSAAlgorithm.to_jwk(public, as_dict=True) if isinstance(public, rsa.RSAPublicKey)
        else ECAlgorithm.to_jwk(public, as_dict=True)
    )
    return {"keys": [jwk | {"kid": key_id, "alg": algorithm, "use": "sig", "key_ops": ["verify"]}]}


class SMARTBackendAuth(httpx.Auth):
    """httpx auth flow that adds (and renews) a SMART backend-services access token."""

    requires_request_body = True  # a request may be sent twice (after a 401)

    def __init__(
        self,
        settings: SMARTBackendSettings,
        fhir_base_url: str,
        *,
        require_https: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if settings.client_id is None:
            raise ConfigurationError("fhir.smart.client_id is not set")
        self._s = settings
        self._client_id = settings.client_id
        self._base = fhir_base_url.rstrip("/")
        self._key = load_private_key(settings) if settings.auth_method == "private_key_jwt" else None
        self._require_https = require_https
        self._clock = clock
        self._wall = wall_clock
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(settings.timeout_s), transport=transport)
        self._lock = asyncio.Lock()
        self._token: AccessToken | None = None
        self._endpoint: str | None = settings.token_url

    async def aclose(self) -> None:
        """Close the token endpoint connection pool."""
        await self._http.aclose()

    # --- httpx.Auth ---

    def sync_auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        raise RuntimeError("SMARTBackendAuth works with httpx.AsyncClient only")

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        token = await self.token()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:  # revoked or expired early: one fresh token, one retry
            log.info("smart.token_rejected")
            self.invalidate(token)
            request.headers["Authorization"] = f"Bearer {await self.token()}"
            yield request

    # --- tokens ---

    def _fresh(self, t: AccessToken) -> bool:
        return self._clock() < t.expires_at - self._s.refresh_margin_s

    async def token(self) -> str:
        """A valid access token value (see :meth:`access_token`)."""
        return (await self.access_token()).value

    async def access_token(self) -> AccessToken:
        """A valid access token, renewing it when it is close to expiry.

        Raises:
            SMARTAuthError: no valid token could be obtained.
        """
        current = self._token
        if current is not None and self._fresh(current):
            return current
        async with self._lock:
            current = self._token
            if current is not None and self._fresh(current):
                return current
            try:
                new = await self._request_token()
            except SMARTAuthError:
                if current is not None and self._clock() < current.expires_at:
                    metrics.SMART_TOKENS.labels(outcome="stale_reused").inc()
                    return current
                metrics.SMART_TOKENS.labels(outcome="failed").inc()
                raise
            metrics.SMART_TOKENS.labels(outcome="issued").inc()
            self._token = new
            return new

    def invalidate(self, value: str) -> None:
        """Forget a token the FHIR server rejected."""
        if self._token is not None and self._token.value == value:
            self._token = None

    async def token_endpoint(self) -> str:
        """The configured token URL, or the one in the server's SMART configuration (cached)."""
        if self._endpoint is None:
            url = f"{self._base}/.well-known/smart-configuration"
            try:
                resp = await self._http.get(url, headers={"Accept": "application/json"})
                resp.raise_for_status()
                endpoint = resp.json()["token_endpoint"]
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                log.warning("smart.discovery_failed", error_type=type(exc).__name__)
                raise SMARTAuthError("SMART configuration unavailable") from exc
            if not isinstance(endpoint, str) or not endpoint.startswith(("https://", "http://")):
                raise SMARTAuthError("SMART configuration has no usable token_endpoint")
            self._endpoint = endpoint
        if self._require_https and not self._endpoint.startswith("https://"):
            raise SMARTAuthError("token endpoint is not https")
        return self._endpoint

    def assertion(self, audience: str) -> str:
        """The signed client assertion JWT (private_key_jwt)."""
        if self._key is None:
            raise ConfigurationError("fhir.smart.auth_method is not private_key_jwt")
        now = int(self._wall())
        claims = {"iss": self._client_id, "sub": self._client_id, "aud": audience, "iat": now,
                  "exp": now + ASSERTION_LIFETIME_S, "jti": uuid.uuid4().hex}
        return jwt.encode(claims, self._key, algorithm=self._s.algorithm,
                          headers={"kid": self._s.key_id, "typ": "JWT"})

    async def _request_token(self) -> AccessToken:
        endpoint = await self.token_endpoint()
        form = {"grant_type": "client_credentials", "scope": self._s.scope}
        basic: httpx.Auth | httpx.USE_CLIENT_DEFAULT = httpx.USE_CLIENT_DEFAULT  # type: ignore[valid-type]
        if self._key is not None:
            form |= {"client_assertion_type": ASSERTION_TYPE, "client_assertion": self.assertion(endpoint)}
        elif self._s.client_secret is not None:
            basic = httpx.BasicAuth(self._client_id, self._s.client_secret.get_secret_value())
        try:
            resp = await self._http.post(endpoint, data=form, auth=basic, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            log.warning("smart.token_transport_error", error_type=type(exc).__name__)
            raise SMARTAuthError("authorization server unreachable or timed out") from exc
        body = _json(resp)
        if resp.status_code != 200:
            error = body.get("error") if isinstance(body.get("error"), str) else None
            log.warning("smart.token_refused", status=resp.status_code, error=(error or "")[:64])
            raise SMARTAuthError(f"authorization server refused the sign-in ({resp.status_code})")
        value, kind = body.get("access_token"), body.get("token_type")
        expires = body.get("expires_in", DEFAULT_EXPIRES_S)
        if not isinstance(value, str) or not value or not isinstance(kind, str) or kind.lower() != "bearer":
            raise SMARTAuthError("authorization server sent no bearer access token")
        if isinstance(expires, bool) or not isinstance(expires, int | float) or expires <= 0:
            raise SMARTAuthError("authorization server sent an invalid expires_in")
        scope = body.get("scope")
        return AccessToken(value=value, expires_at=self._clock() + float(expires),
                           scope=scope if isinstance(scope, str) else self._s.scope)


def _json(resp: httpx.Response) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


# --- som-smart CLI ---

def main(argv: list[str] | None = None) -> int:
    """``som-smart jwks`` prints the public key set to register; ``som-smart check`` tries a sign-in."""
    from services.common.config import Environment, get_settings  # noqa: PLC0415 (CLI only)

    ap = argparse.ArgumentParser(prog="som-smart", description=main.__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("jwks", help="print the public JWK Set for a private key (give it to the hospital)")
    j.add_argument("--key", type=Path, required=True, help="PEM private key file")
    j.add_argument("--kid", required=True, help="key id the service will send (fhir.smart.key_id)")
    j.add_argument("--alg", choices=("RS384", "ES384"), default="RS384")
    sub.add_parser("check", help="sign in with the configured settings (prints scope and lifetime only)")
    a = ap.parse_args(argv)

    if a.cmd == "jwks":
        s = SMARTBackendSettings(client_id="jwks", private_key_file=a.key, key_id=a.kid, algorithm=a.alg)
        try:
            print(json.dumps(public_jwks(load_private_key(s), a.kid, a.alg), indent=2))  # noqa: T201
        except ConfigurationError as exc:
            print(str(exc), file=sys.stderr)  # noqa: T201
            return 2
        return 0

    settings = get_settings()
    if settings.fhir.smart.client_id is None:
        print("SOM_FHIR__SMART__CLIENT_ID is not set", file=sys.stderr)  # noqa: T201
        return 2

    async def run() -> AccessToken:
        auth = SMARTBackendAuth(settings.fhir.smart, settings.fhir.base_url,
                                require_https=settings.environment is Environment.PRODUCTION)
        try:
            return await auth.access_token()
        finally:
            await auth.aclose()

    try:
        tok = asyncio.run(run())
    except (SMARTAuthError, ConfigurationError) as exc:
        print(f"sign-in failed: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    print(f"signed in; scope: {tok.scope}; valid for {int(tok.expires_at - time.monotonic())} s")  # noqa: T201
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
