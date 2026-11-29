"""Authentication (OIDC / Keycloak JWT) and authorisation (RBAC + ABAC).

* Authentication: bearer JWTs issued by Keycloak, verified against the realm JWKS.
* RBAC: realm roles ``doctor``, ``pharmacist``, ``admin``, ``auditor``, ``system``.
* ABAC: access to a patient requires the same tenant, a facility the user is assigned
  to, and (for clinical roles) an active care relationship. These are pure functions
  so they can be unit-tested exhaustively.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

import jwt
from pydantic import BaseModel, ConfigDict, Field

from services.common.config import AuthSettings
from services.common.errors import AuthenticationError, AuthorizationError


class Role(StrEnum):
    """RBAC roles (Keycloak realm roles)."""

    DOCTOR = "doctor"
    PHARMACIST = "pharmacist"
    ADMIN = "admin"
    AUDITOR = "auditor"
    SYSTEM = "system"  # service accounts (event worker, CDS client)


CLINICAL_ROLES: frozenset[Role] = frozenset({Role.DOCTOR, Role.PHARMACIST})


class Principal(BaseModel):
    """The authenticated caller."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    tenant_id: str
    roles: frozenset[Role] = Field(default_factory=frozenset)
    facility_ids: frozenset[str] = Field(default_factory=frozenset)
    scopes: frozenset[str] = Field(default_factory=frozenset)
    #: SMART ``fhirUser`` claim, e.g. ``Practitioner/123`` (matched against CareTeam participants).
    fhir_user: str | None = None
    #: Department / unit claim (override analytics only; never used for authorisation).
    department: str | None = None

    def has_role(self, role: Role) -> bool:
        """True if the principal holds ``role``."""
        return role in self.roles


class PatientAccessContext(BaseModel):
    """Attributes of the patient record being accessed (for ABAC)."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    facility_id: str
    care_team_user_ids: frozenset[str] = Field(default_factory=frozenset)


def principal_from_claims(claims: Mapping[str, Any]) -> Principal:
    """Map verified Keycloak claims to a :class:`Principal`.

    Expected claims: ``sub``, ``tenant_id``, ``realm_access.roles``, ``facility_ids``,
    ``scope`` (space-separated, SMART v2 style e.g. ``patient/MedicationRequest.rs``).
    """
    sub = claims.get("sub")
    tenant = claims.get("tenant_id")
    if not isinstance(sub, str) or not isinstance(tenant, str):
        raise AuthenticationError("Token is missing required subject or tenant claims.")
    raw_roles = claims.get("realm_access", {}).get("roles", [])
    roles = frozenset(Role(r) for r in raw_roles if r in Role._value2member_map_)
    facilities = claims.get("facility_ids", [])
    scope = claims.get("scope", "")
    fhir_user = claims.get("fhirUser")
    department = claims.get("department")
    return Principal(
        user_id=sub,
        tenant_id=tenant,
        roles=roles,
        facility_ids=frozenset(str(f) for f in facilities) if isinstance(facilities, list) else frozenset(),
        scopes=frozenset(scope.split()) if isinstance(scope, str) else frozenset(),
        fhir_user=fhir_user if isinstance(fhir_user, str) else None,
        department=department if isinstance(department, str) else None,
    )


class TokenVerifier:
    """Verifies bearer JWTs against the issuer's JWKS (keys cached by PyJWKClient)."""

    def __init__(self, settings: AuthSettings, jwks_client: jwt.PyJWKClient | None = None) -> None:
        self._settings = settings
        self._jwks = jwks_client or jwt.PyJWKClient(settings.jwks_url, cache_keys=True)

    def verify(self, token: str) -> Principal:
        """Verify signature, issuer, audience and expiry; return the principal.

        Raises:
            AuthenticationError: for any invalid token (the reason is not leaked).
        """
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=list(self._settings.algorithms),
                audience=self._settings.audience,
                issuer=self._settings.issuer,
                leeway=self._settings.leeway_seconds,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid or expired access token.") from exc
        return principal_from_claims(claims)


def require_any_role(principal: Principal, roles: Iterable[Role]) -> None:
    """RBAC gate: raise unless the principal holds at least one of ``roles``."""
    wanted = frozenset(roles)
    if not principal.roles & wanted:
        raise AuthorizationError(
            "Caller lacks a required role.", required_roles=sorted(r.value for r in wanted)
        )


def require_scope(principal: Principal, scope: str) -> None:
    """SMART-on-FHIR v2 scope gate (exact match, or ``.cruds`` superset of the action letters)."""
    if scope in principal.scopes:
        return
    resource, _, actions = scope.rpartition(".")
    for granted in principal.scopes:
        g_resource, _, g_actions = granted.rpartition(".")
        if g_resource in (resource, resource.split("/")[0] + "/*") and set(actions) <= set(g_actions):
            return
    raise AuthorizationError("Caller lacks a required SMART scope.", required_scope=scope)


def can_access_patient(principal: Principal, patient: PatientAccessContext) -> bool:
    """ABAC decision for reading a patient's medication data.

    * tenant must match (hard multi-tenancy boundary);
    * ``system`` service accounts may access any patient in their tenant;
    * clinical users need facility assignment *and* care-team membership;
    * admins/auditors never get clinical patient access through this path.
    """
    if principal.tenant_id != patient.tenant_id:
        return False
    if principal.has_role(Role.SYSTEM):
        return True
    if not principal.roles & CLINICAL_ROLES:
        return False
    if patient.facility_id not in principal.facility_ids:
        return False
    return principal.user_id in patient.care_team_user_ids


def ensure_patient_access(principal: Principal, patient: PatientAccessContext) -> None:
    """Raise :class:`AuthorizationError` unless :func:`can_access_patient` allows it."""
    if not can_access_patient(principal, patient):
        raise AuthorizationError("Caller has no care relationship with this patient.")
