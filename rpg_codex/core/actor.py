"""Immutable identity created only after verification, never from request claims."""
from __future__ import annotations

import re
from time import time
from types import MappingProxyType

from rpg_kit.identity import InvalidIdentity

_SEAL = object()
UNIVERSE = re.compile(r"universe/[a-z0-9]+(?:[_-][a-z0-9]+)*\Z")
MAX_CO_CREATED = 100
ROLES = ("co_creator", "contributor")  # rôles d'un invité sur un univers (partage d'univers, lot 2 : PU-17)
MAX_NAME = 100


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
        """Univers dont le hub dit l'utilisateur co-créateur ou contributeur (claim `universes`) ; le rôle COURANT est
        revérifié."""
        return self._claims["universes"]

    @property
    def name(self):
        """Nom affiché du membre (claim `name` des jetons du codex émis par le hub), None s'il manque : qui modifie quoi
        et auteur de l'historique (PU-18, PU-19). Jamais une preuve d'identité, seulement un libellé."""
        return self._claims["name"]

    @property
    def roles(self):
        """Rôles globaux du hub (`user`, `admin`, `service`) : `admin` ne sert qu'à la modération (retrait de la
        bibliothèque), jamais à lire le contenu d'un univers ou d'une campagne."""
        return self._claims["roles"]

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
    name = claims.get("name")
    if (not isinstance(universes, dict) or len(universes) > MAX_CO_CREATED
            or any(not isinstance(k, str) or not UNIVERSE.match(k) or v not in ROLES for k, v in universes.items())
            or name is not None and (not isinstance(name, str) or not 0 < len(name) <= MAX_NAME or not name.isprintable())
            or scope is not None and (not isinstance(scope, str) or not UNIVERSE.match(scope))
            or (universes or scope is not None) and claims["token_use"] != "user"):
        raise InvalidIdentity("Invalid identity")
    copied["universes"] = frozenset(universes)
    copied["universe"] = scope
    copied["name"] = name
    actor = object.__new__(VerifiedActor)
    object.__setattr__(actor, "_claims", MappingProxyType(copied))
    object.__setattr__(actor, "_seal", _SEAL)
    return actor


def delegated(actor, seconds):
    """Identité rejouée à l'envoi d'un paquet de carte 3D à une adresse à usage unique (YVE-557) : les claims vérifiés du
    membre qui a demandé l'adresse, valables ``seconds`` à partir de maintenant, le temps de recevoir le paquet. Seul le
    domaine l'appelle, sur une identité vérifiée ; les droits sur l'univers restent revérifiés à l'envoi."""
    if type(actor) is not VerifiedActor or actor._seal is not _SEAL or not 0 < seconds <= 900:
        raise InvalidIdentity("Invalid identity")
    claims = dict(actor._claims)
    claims["exp"] = int(time()) + seconds
    renewed = object.__new__(VerifiedActor)
    object.__setattr__(renewed, "_claims", MappingProxyType(claims))
    object.__setattr__(renewed, "_seal", _SEAL)
    return renewed
