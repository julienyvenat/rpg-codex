"""Médias préparés du Studio (CDC « Préparation du scénario en amont », lot 3 : PS-5).

Les fichiers des éléments préparés (voix, image, ambiance) restent dans rpg-media. Le navigateur du Studio ne reçoit aucun
jeton : le codex vérifie la vue MJ complète du lecteur, puis relaie le fichier avec son propre jeton de service
`media:read media:prepare` (CODEX_MEDIA_ORIGIN, secret du hub CODEX_HUB_SECRET_FILE). Le créateur qui remplace un fichier
passe par la même voie : `POST /api/v1/preparation-assets` de rpg-media, puis correction de l'élément.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from rpg_codex.domain.repository import DomainError
from .observability import REQUEST_ID

MAX_FILE_BYTES = 20 * 1024 * 1024
MIMES = {"image/png", "image/jpeg", "audio/wav", "audio/mpeg"}
REF = re.compile(r"media:asset/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


def asset_uuid(ref) -> str:
    match = REF.fullmatch(ref) if isinstance(ref, str) else None
    if match is None or str(UUID(match.group(1))) != match.group(1):
        raise DomainError("not_found")
    return match.group(1)


class PreparedMedia:
    def __init__(self, origin, token_provider, *, development=False, transport=None, timeout=15.0):
        parts = urlsplit(origin or "")
        loopback = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if (parts.scheme not in ("https", "http") or (parts.scheme == "http" and not (development and loopback))
                or not parts.hostname or parts.username or parts.password or parts.path not in ("", "/")
                or parts.query or parts.fragment):
            raise ValueError("Invalid media origin")
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.token, self.transport, self.timeout = token_provider, transport, timeout

    def _headers(self, **extra):
        try:
            token = self.token()
        except Exception:
            raise DomainError("service_unavailable") from None
        headers = {"Authorization": "Bearer " + token, **extra}
        if REQUEST_ID.get(None):
            headers["X-Request-ID"] = REQUEST_ID.get()
        return headers

    def _client(self):
        return httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport)

    def file(self, ref, universe_id) -> tuple[bytes, str]:
        """Contenu et type d'un fichier préparé de cet univers ; `not_found` si media ne le sert pas (droits, absence,
        type) ou si l'asset appartient à un autre univers : le jeton du codex lit tous les univers, une référence écrite
        dans un élément ne doit ouvrir que les fichiers de son propre univers."""
        ident = asset_uuid(ref)
        try:
            with self._client() as client:
                meta = client.get(f"{self.origin}/api/v1/assets/{ident}", headers=self._headers())
                if meta.status_code in (403, 404):
                    raise DomainError("not_found")
                if meta.status_code != 200 or len(meta.content) > 65536:
                    raise DomainError("service_unavailable")
                if meta.json().get("universe_ref") != "codex:" + universe_id:
                    raise DomainError("not_found")
                with client.stream("GET", f"{self.origin}/api/v1/assets/{ident}/file", headers=self._headers()) as response:
                    if response.status_code in (403, 404):
                        raise DomainError("not_found")
                    if response.status_code != 200:
                        raise DomainError("service_unavailable")
                    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if mime not in MIMES:
                        raise DomainError("not_found")
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > MAX_FILE_BYTES:
                            raise DomainError("service_unavailable")
        except DomainError:
            raise
        except Exception:
            raise DomainError("service_unavailable") from None
        return bytes(content), mime

    def upload(self, universe_id, kind, content, mime, title, operation_id) -> str:
        """Envoie le fichier choisi par le créateur ; rend la référence `media:asset/…` de l'asset de préparation."""
        params = {"universe_ref": "codex:" + universe_id, "kind": kind, "title": title[:200], "operation_id": operation_id,
                  "lang": "fr"}
        try:
            with self._client() as client:
                response = client.post(f"{self.origin}/api/v1/preparation-assets", params=params, content=content,
                                       headers=self._headers(**{"Content-Type": mime}))
        except Exception:
            raise DomainError("service_unavailable") from None
        if response.status_code in (413, 422):
            raise DomainError("validation_error")
        if response.status_code == 409:
            raise DomainError("conflict")
        if response.status_code != 201:
            raise DomainError("service_unavailable")
        try:
            ref = response.json()["asset_ref"]
            asset_uuid(ref)
        except Exception:
            raise DomainError("service_unavailable") from None
        return ref
