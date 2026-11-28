from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from services.common.auth import (
    PatientAccessContext,
    Principal,
    Role,
    TokenVerifier,
    can_access_patient,
    ensure_patient_access,
    principal_from_claims,
    require_any_role,
    require_scope,
)
from services.common.config import AuthSettings
from services.common.errors import AuthenticationError, AuthorizationError

SETTINGS = AuthSettings(issuer="https://idp.test/realms/som", audience="som-polypharmacy", jwks_url="https://idp.test/jwks")
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _FakeJWKS:
    def get_signing_key_from_jwt(self, _token: str) -> Any:
        class _K:
            key = _KEY.public_key()

        return _K()


def _token(key: rsa.RSAPrivateKey = _KEY, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": "doc-1", "tenant_id": "t1", "iss": SETTINGS.issuer, "aud": SETTINGS.audience,
        "iat": now, "exp": now + 300,
        "realm_access": {"roles": ["doctor", "unknown-role"]},
        "facility_ids": ["f1"], "scope": "openid patient/MedicationRequest.rs",
    }
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256")


verifier = TokenVerifier(SETTINGS, jwks_client=_FakeJWKS())  # type: ignore[arg-type]


def test_valid_token_maps_to_principal() -> None:
    p = verifier.verify(_token())
    assert p.user_id == "doc-1"
    assert p.roles == frozenset({Role.DOCTOR})
    assert p.facility_ids == frozenset({"f1"})
    assert "patient/MedicationRequest.rs" in p.scopes


@pytest.mark.parametrize("overrides", [
    {"exp": int(time.time()) - 3600},
    {"aud": "someone-else"},
    {"iss": "https://evil.test"},
])
def test_invalid_claims_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(AuthenticationError):
        verifier.verify(_token(**overrides))


def test_wrong_signature_rejected() -> None:
    with pytest.raises(AuthenticationError):
        verifier.verify(_token(key=_OTHER_KEY))


def test_missing_tenant_rejected() -> None:
    with pytest.raises(AuthenticationError):
        principal_from_claims({"sub": "x"})


def test_malformed_optional_claims_tolerated() -> None:
    p = principal_from_claims({"sub": "x", "tenant_id": "t", "facility_ids": "f1", "scope": 5})
    assert p.facility_ids == frozenset()
    assert p.scopes == frozenset()


def test_rbac(make_principal: Callable[..., Principal]) -> None:
    require_any_role(make_principal("u", Role.PHARMACIST), [Role.PHARMACIST, Role.ADMIN])
    with pytest.raises(AuthorizationError):
        require_any_role(make_principal("u", Role.DOCTOR), [Role.ADMIN])


@pytest.mark.parametrize(("granted", "wanted", "ok"), [
    ({"patient/MedicationRequest.rs"}, "patient/MedicationRequest.rs", True),
    ({"patient/MedicationRequest.cruds"}, "patient/MedicationRequest.rs", True),
    ({"patient/*.rs"}, "patient/Observation.r", True),
    ({"patient/MedicationRequest.r"}, "patient/MedicationRequest.rs", False),
    ({"user/Observation.rs"}, "patient/Observation.r", False),
    (set(), "patient/Observation.r", False),
])
def test_smart_scopes(granted: set[str], wanted: str, ok: bool) -> None:
    p = Principal(user_id="u", tenant_id="t", scopes=frozenset(granted))
    if ok:
        require_scope(p, wanted)
    else:
        with pytest.raises(AuthorizationError):
            require_scope(p, wanted)


PATIENT = PatientAccessContext(tenant_id="t1", facility_id="f1", care_team_user_ids=frozenset({"doc-1"}))


@pytest.mark.parametrize(("principal", "allowed"), [
    (Principal(user_id="doc-1", tenant_id="t1", roles=frozenset({Role.DOCTOR}), facility_ids=frozenset({"f1"})), True),
    (Principal(user_id="doc-1", tenant_id="t2", roles=frozenset({Role.DOCTOR}), facility_ids=frozenset({"f1"})), False),
    (Principal(user_id="doc-1", tenant_id="t1", roles=frozenset({Role.DOCTOR}), facility_ids=frozenset({"f9"})), False),
    (Principal(user_id="doc-2", tenant_id="t1", roles=frozenset({Role.DOCTOR}), facility_ids=frozenset({"f1"})), False),
    (Principal(user_id="adm", tenant_id="t1", roles=frozenset({Role.ADMIN}), facility_ids=frozenset({"f1"})), False),
    (Principal(user_id="svc", tenant_id="t1", roles=frozenset({Role.SYSTEM})), True),
    (Principal(user_id="svc", tenant_id="t2", roles=frozenset({Role.SYSTEM})), False),
])
def test_abac_matrix(principal: Principal, allowed: bool) -> None:
    assert can_access_patient(principal, PATIENT) is allowed
    if allowed:
        ensure_patient_access(principal, PATIENT)
    else:
        with pytest.raises(AuthorizationError):
            ensure_patient_access(principal, PATIENT)
