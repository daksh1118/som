"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from services.common.auth import Principal, TokenVerifier
from services.common.errors import AuthenticationError

_bearer = HTTPBearer(auto_error=False)


async def get_principal(
    request: Request, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Principal:
    """Verify the bearer token (Keycloak / SMART)."""
    if creds is None or creds.scheme.lower() != "bearer":
        raise AuthenticationError("Bearer token required.")
    verifier: TokenVerifier = request.app.state.verifier
    return verifier.verify(creds.credentials)


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
