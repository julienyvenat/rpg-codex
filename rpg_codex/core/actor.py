"""Immutable identity created only after verification, never from request claims."""
from __future__ import annotations

import re
from time import time
from types import MappingProxyType

from rpg_kit.identity import InvalidIdentity

_SEAL = object()
UNIVERSE = re.compile(r"universe/[a-z0-9]+(?:[_-][a-z0-9]+)*\Z")
MAX_CO_CREATED = 100


class VerifiedActor:
    __slots__ = ("_claims", "_seal")

    def __init__(self, *args, **kwargs):
        raise TypeError("Use IdentityVerifier.actor with a signed token")

    def __setattr__(self, name, value):
        raise TypeError("Verified actors are immutable")

    def __delattr__(self, name):
        raise TypeError("Verified actors are immutable")

    @property
    def sub(self):
        return self._claims["sub"]

    @property
    def token_use(self):
        return self._claims["token_use"]

    @property
    def campaigns(self):
        return self._claims["campaigns"]

    @property
    def co_created(self):
        """Univers dont le hub dit l'utilisateur co-créateur (claim `universes`) ; le rôle COURANT est revérifié."""
        return self._claims["universes"]

    @property
    def universe_scope(self):
        """Jeton limité à un seul univers (claim `universe`, jetons de la passerelle Claude) ; None sinon."""
        return self._claims["universe"]

    def require(self, scope):
        if self._seal is not _SEAL or self._claims["exp"] <= time():
            raise InvalidIdentity("Invalid identity")
        if scope not in self._claims["scope"]:
            raise PermissionError("forbidden")


def _from_verified_claims(claims):
    # Called only by IdentityVerifier after signature/issuer/audience/claim validation.
    copied = dict(claims)
    copied["campaigns"] = MappingProxyType(dict(claims["campaigns"]))
    copied["scope"] = tuple(claims["scope"])
    copied["roles"] = tuple(claims["roles"])
    # Claims facultatifs de la co-création d'univers : une forme inattendue invalide le jeton entier.
    universes = claims.get("universes", {})
    scope = claims.get("universe")
    if (not isinstance(universes, dict) or len(universes) > MAX_CO_CREATED
            or any(not isinstance(k, str) or not UNIVERSE.match(k) or v != "co_creator" for k, v in universes.items())
            or scope is not None and (not isinstance(scope, str) or not UNIVERSE.match(scope))
            or (universes or scope is not None) and claims["token_use"] != "user"):
        raise InvalidIdentity("Invalid identity")
    copied["universes"] = frozenset(universes)
    copied["universe"] = scope
    actor = object.__new__(VerifiedActor)
    object.__setattr__(actor, "_claims", MappingProxyType(copied))
    object.__setattr__(actor, "_seal", _SEAL)
    return actor
