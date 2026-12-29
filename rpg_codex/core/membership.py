"""Current hub membership through rpg-kit; service credentials are supplied by a server-side provider."""
from __future__ import annotations

from dataclasses import asdict
import json
import httpx
from uuid import UUID, uuid4

from rpg_kit.hub import HubClient

from rpg_codex.domain.repository import DomainError
from .service_token import ServiceTokenProvider
from .observability import current_request_id


class HubMembership:
    """Codex adapter over ``rpg_kit.hub.HubClient``: any hub failure is ``service_unavailable``."""

    def __init__(self, hub_origin, token_provider=None, *, secret_file=None, development=False, transport=None):
        """``secret_file``: codex obtains and renews its own service tokens (``service_token.py``); otherwise
        ``token_provider()`` supplies a deployment-managed token. The secret wins when both are given."""
        self.transport = transport
        self.provider = None
        self.read_provider = None
        try:
            self.client = HubClient(hub_origin, self._token, development=development, transport=transport)
        except ValueError:
            raise ValueError("Invalid hub origin") from None
        self._token_provider = token_provider
        if secret_file:
            self.provider = ServiceTokenProvider(self.client.origin, secret_file, transport=transport)
            self.read_provider = ServiceTokenProvider(self.client.origin, secret_file, transport=transport, scopes=["hub:read"])

    def _token(self):
        if self.provider is not None:
            return self.provider()
        if self._token_provider is None:
            raise DomainError("service_unavailable")
        return self._token_provider()

    def check(self, subject, campaign_ref=None):
        try:
            return asdict(self.client.check(subject, campaign_ref, request_id=current_request_id()))
        except Exception:
            # HubUnavailable.reason (hub_forbidden, token_insecure...) is not exposed to clients.
            raise DomainError("service_unavailable") from None

    def co_creator(self, subject, universe_id):
        """Rôle courant d'un invité sur un univers, co-créateur ou contributeur, lu au hub
        (GET /api/v1/identity/universe-check)."""
        try:
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream('GET', self.client.origin+'/api/v1/identity/universe-check',
                                   params={'subject': subject, 'universe_id': universe_id},
                                   headers={'Authorization': 'Bearer '+self._token(),
                                            'X-Request-ID': current_request_id() or str(uuid4())}) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for part in response.iter_bytes():
                        raw.extend(part)
                        if len(raw) > 4096:
                            raise ValueError()
            return json.loads(raw)
        except Exception:
            raise DomainError("service_unavailable") from None

    def choices(self, actor, lang='fr'):
        if actor.token_use != 'user': raise DomainError('forbidden')
        if not actor.campaigns: return {'items':[]}
        if self.read_provider is None: raise DomainError('service_unavailable')
        result=[]
        for ref, role in actor.campaigns.items():
            try: ident=str(UUID(ref.removeprefix('campaign/')))
            except ValueError: continue
            if ref != 'campaign/'+ident or role not in ('gm','player'): continue
            current=self.check(actor.sub,ref)
            if not current['active'] or current['role']!=role: continue
            try:
                with httpx.Client(timeout=5,trust_env=False,follow_redirects=False,transport=self.transport) as client:
                    with client.stream('GET',self.client.origin+'/api/v1/campaigns/'+ident,params={'lang':lang},
                         headers={'Authorization':'Bearer '+self.read_provider(),'X-Request-ID':current_request_id() or str(uuid4())}) as response:
                        response.raise_for_status();raw=bytearray()
                        for part in response.iter_bytes():
                            raw.extend(part)
                            if len(raw)>262144: raise ValueError()
                        body=json.loads(raw)
                if body.get('id')!=ref or not isinstance(body.get('name'),str): raise ValueError()
            except Exception: raise DomainError('service_unavailable') from None
            latest=self.check(actor.sub,ref)
            if latest['active'] and latest['role']==role:
                result.append({'ref':ref,'label':body['name'],'role':role})
        return {'items':result}


class UnavailableMembership:
    def choices(self, actor, lang="fr"):
        raise DomainError("service_unavailable")

    def check(self, subject, campaign_ref=None):
        raise DomainError("service_unavailable")

    def co_creator(self, subject, universe_id):
        raise DomainError("service_unavailable")
