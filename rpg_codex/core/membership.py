"""Current hub membership; service credentials are supplied by a server-side provider."""
from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from rpg_codex.domain.repository import DomainError


class HubMembership:
    def __init__(self, hub_origin, token_provider, *, development=False, transport=None):
        url = urlsplit(hub_origin)
        if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ("", "/")
                or url.scheme != "https" and not (development and url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1"))):
            raise ValueError("Invalid hub origin")
        self.origin = hub_origin.rstrip("/")
        self.token_provider = token_provider
        self.transport = transport

    def check(self, subject, campaign_ref=None):
        try:
            token = self.token_provider()
            if not isinstance(token, str) or not token:
                raise ValueError()
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("GET", self.origin + "/api/v1/identity/check",
                                   params={"subject": subject, "campaign_ref": campaign_ref or ""},
                                   headers={"Authorization": "Bearer " + token}) as response:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > 65536:
                            raise ValueError()
                    import json
                    result = json.loads(content)
            if (not isinstance(result, dict) or result.get("subject") != subject
                    or result.get("campaign_ref") != (campaign_ref or "") or type(result.get("active")) is not bool
                    or result.get("role") not in (None, "gm", "player")):
                raise ValueError()
            return result
        except Exception:
            raise DomainError("service_unavailable") from None


class UnavailableMembership:
    def check(self, subject, campaign_ref=None):
        raise DomainError("service_unavailable")
