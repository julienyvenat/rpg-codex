from __future__ import annotations

from time import monotonic

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from rpg_kit.identity import require_scope
from rpg_kit.jwks import JwksCache

from rpg_codex.config import Settings
from rpg_codex.core.observability import bind


class IdentityVerifier:
    """Codex audience over the shared rpg-kit JWKS cache.

    rpg-kit enforces the identity-v1 contract: strict 300 s TTL (no stale keys while the source
    is down), refresh only for a well-formed token with an unknown ``kid``, at most one download
    per 30 s, JWKS file only in development."""

    def __init__(self, settings: Settings, *, transport=None, clock=monotonic):
        self.settings = settings
        if settings.jwks_file and not settings.development:
            raise ValueError("File JWKS requires development mode")
        try:
            self.cache = JwksCache(None if settings.jwks_file else settings.jwks_url, file=settings.jwks_file,
                                   development=settings.development, transport=transport, clock=clock)
        except ValueError:
            raise ValueError("Invalid JWKS URL") from None

    def actor(self, token: str):
        from .actor import _from_verified_claims
        return _from_verified_claims(self.verify(token))

    def verify(self, token: str) -> dict:
        claims = self.cache.verify(token, issuer=self.settings.issuer, audience="rpg-codex")
        bind(user_id=claims.get("sub"))
        return claims


def authenticated_principal(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))) -> dict:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if 'authorization' not in request.headers and hasattr(request.app.state, 'sso'):
        return request.app.state.sso.principal(request.cookies.get(request.app.state.sso.settings.cookie))
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, headers={"WWW-Authenticate":"Bearer"})
    try:
        principal = request.app.state.identity.verify(token)
    except Exception:
        raise HTTPException(401, headers={"WWW-Authenticate":"Bearer"}) from None
    return principal


def read_principal(principal: dict = Depends(authenticated_principal)) -> dict:
    try:
        require_scope(principal, "codex:read")
    except PermissionError:
        raise HTTPException(403) from None
    return principal


def verified_actor(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
    """Business facades receive a sealed actor, not a user-supplied claims dict."""
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if 'authorization' not in request.headers and hasattr(request.app.state, "sso"):
        return request.app.state.sso.actor(request.cookies.get(request.app.state.sso.settings.cookie))
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
    try:
        return request.app.state.identity.actor(token)
    except Exception:
        raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"}) from None


def member_token(request: Request) -> str:
    """Jeton utilisateur du codex de l'appelant (en-tête Bearer, ou session Studio), déjà vérifié par `verified_actor` :
    relayé tel quel à rpg-gm-agents pour l'IA intégrée au Studio (lot 7), jamais journalisé."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if 'authorization' not in request.headers and hasattr(request.app.state, "sso"):
        return request.app.state.sso._session_token(request.cookies.get(request.app.state.sso.settings.cookie))
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
    return token
