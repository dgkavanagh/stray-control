"""Authentication for the API.

Every ``/api`` route except ``/api/health`` requires a :class:`Principal`, produced by an
:class:`AuthProvider`. Local mode uses :class:`SessionTokenAuth`: a random token generated at
startup and handed to the browser in the URL fragment (never sent to the server or logged).
Server mode will plug an OIDC provider into the same interface.
"""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass
from typing import Protocol

from fastapi import HTTPException, Request


@dataclass(frozen=True)
class Principal:
    name: str
    roles: frozenset[str]


class AuthProvider(Protocol):
    def authenticate(self, request: Request) -> Principal | None:
        """Return the caller's identity, or None when the request is not authenticated."""


LOCAL_PRINCIPAL = Principal(name="local", roles=frozenset({"admin"}))


class SessionTokenAuth:
    """A per-run bearer token, for single-user local mode."""

    def __init__(self, token: str | None = None) -> None:
        self.token = token or secrets.token_urlsafe(32)

    def authenticate(self, request: Request) -> Principal | None:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and value and hmac.compare_digest(value.encode(), self.token.encode()):
            return LOCAL_PRINCIPAL
        return None


def make_require_auth(provider: AuthProvider):  # type: ignore[no-untyped-def]
    def require_auth(request: Request) -> Principal:
        principal = provider.authenticate(request)
        if principal is None:
            raise HTTPException(
                401,
                "Missing or invalid session token. Open the URL printed by 'strayctl serve'.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.principal = principal
        return principal

    return require_auth
