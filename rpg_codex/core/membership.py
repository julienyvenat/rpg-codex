"""Current hub membership through rpg-kit; service credentials are supplied by a server-side provider."""
from __future__ import annotations

from dataclasses import asdict

from rpg_kit.hub import HubClient

from rpg_codex.domain.repository import DomainError
from .service_token import ServiceTokenProvider
from .observability import REQUEST_ID


class HubMembership:
    """Codex adapter over ``rpg_kit.hub.HubClient``: any hub failure is ``service_unavailable``."""

    def __init__(self, hub_origin, token_provider=None, *, secret_file=None, development=False, transport=None):
        """``secret_file``: codex obtains and renews its own service tokens (``service_token.py``); otherwise
        ``token_provider()`` supplies a deployment-managed token. The secret wins when both are given."""
        self.provider = None
        try:
            self.client = HubClient(hub_origin, self._token, development=development, transport=transport)
        except ValueError:
            raise ValueError("Invalid hub origin") from None
        self._token_provider = token_provider
        if secret_file:
            self.provider = ServiceTokenProvider(self.client.origin, secret_file, transport=transport)

    def _token(self):
        if self.provider is not None:
            return self.provider()
        if self._token_provider is None:
            raise DomainError("service_unavailable")
        return self._token_provider()

    def check(self, subject, campaign_ref=None):
        try:
            return asdict(self.client.check(subject, campaign_ref, request_id=REQUEST_ID.get()))
        except Exception:
            # HubUnavailable.reason (hub_forbidden, token_insecure...) is not exposed to clients.
            raise DomainError("service_unavailable") from None


class UnavailableMembership:
    def check(self, subject, campaign_ref=None):
        raise DomainError("service_unavailable")
