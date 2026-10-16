"""Current hub membership through rpg-kit; service credentials are supplied by a server-side provider."""
from __future__ import annotations

from dataclasses import asdict

from rpg_kit.hub import HubClient

from rpg_codex.domain.repository import DomainError
from .observability import REQUEST_ID


class HubMembership:
    """Codex adapter over ``rpg_kit.hub.HubClient``: any hub failure is ``service_unavailable``."""

    def __init__(self, hub_origin, token_provider, *, development=False, transport=None):
        try:
            self.client = HubClient(hub_origin, token_provider, development=development, transport=transport)
        except ValueError:
            raise ValueError("Invalid hub origin") from None

    def check(self, subject, campaign_ref=None):
        try:
            return asdict(self.client.check(subject, campaign_ref, request_id=REQUEST_ID.get()))
        except Exception:
            # HubUnavailable.reason (hub_forbidden, token_insecure...) is not exposed to clients.
            raise DomainError("service_unavailable") from None


class UnavailableMembership:
    def check(self, subject, campaign_ref=None):
        raise DomainError("service_unavailable")
