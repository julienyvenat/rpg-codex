"""Médias préparés du Studio (CDC « Préparation du scénario en amont », lot 3 : PS-5).

Les fichiers des éléments préparés (voix, image, ambiance) restent dans rpg-media. Le navigateur du Studio ne reçoit aucun
jeton : le codex vérifie la vue MJ complète du lecteur, puis relaie le fichier avec son propre jeton de service
`media:read media:prepare` (CODEX_MEDIA_ORIGIN, secret du hub CODEX_HUB_SECRET_FILE). Le créateur qui remplace un fichier
passe par la même voie : `POST /api/v1/preparation-assets` de rpg-media, puis correction de l'élément.

Jeton détouré d'un portrait confirmé (CDC « Identité visuelle et sonore des PNJ » v1.2, ID-12) : `PreparedMedia.cutout_token`
demande à rpg-media (`POST /api/v1/preparation-assets/{id}/token`) la version sans fond du portrait, faite par le PC de
calcul local ; PC éteint ou à mettre à jour, ``token_unavailable``.

Cartes d'univers générées (CDC « Créer un univers par chat », lot 6, UC-19) : `MediaMaps` appelle les routes déléguées
``/api/v1/universe-maps/*`` de rpg-media avec un jeton de service `media:generate media:read`, pour le membre que le codex
vient d'autoriser à écrire dans l'univers. L'image produite est rapatriée dans le codex ; rpg-media garde le job et l'asset
du membre. Une génération répétée à l'identique retrouve le même job côté rpg-media : réessayer après
``map_generation_pending`` ne relance rien.
"""
from __future__ import annotations

import base64
import re
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from rpg_codex.domain.repository import DomainError
from .observability import current_request_id

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MIMES = {"image/png", "image/jpeg", "audio/wav", "audio/mpeg", "video/webm"}  # WebM : portrait animé (ID-14)
REF = re.compile(r"media:asset/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


def asset_uuid(ref) -> str:
    match = REF.fullmatch(ref) if isinstance(ref, str) else None
    if match is None or str(UUID(match.group(1))) != match.group(1):
        raise DomainError("not_found")
    return match.group(1)


class PreparedMedia:
    def __init__(self, origin, token_provider, *, development=False, transport=None, timeout=15.0, cutout_timeout=180.0):
        parts = urlsplit(origin or "")
        loopback = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if (parts.scheme not in ("https", "http") or (parts.scheme == "http" and not (development and loopback))
                or not parts.hostname or parts.username or parts.password or parts.path not in ("", "/")
                or parts.query or parts.fragment):
            raise ValueError("Invalid media origin")
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.token, self.transport, self.timeout = token_provider, transport, timeout
        self.cutout_timeout = cutout_timeout  # premier jeton : rembg télécharge son modèle (~180 Mo) sur le PC

    def _headers(self, **extra):
        try:
            token = self.token()
        except Exception:
            raise DomainError("service_unavailable") from None
        headers = {"Authorization": "Bearer " + token, **extra}
        if current_request_id():
            headers["X-Request-ID"] = current_request_id()
        return headers

    def _client(self, timeout=None):
        return httpx.Client(timeout=timeout or self.timeout, trust_env=False, follow_redirects=False,
                            transport=self.transport)

    def _same_universe(self, client, ident, universe_id):
        meta = client.get(f"{self.origin}/api/v1/assets/{ident}", headers=self._headers())
        if meta.status_code in (403, 404):
            raise DomainError("not_found")
        if meta.status_code != 200 or len(meta.content) > 65536:
            raise DomainError("service_unavailable")
        if meta.json().get("universe_ref") != "codex:" + universe_id:
            raise DomainError("not_found")

    def file(self, ref, universe_id) -> tuple[bytes, str]:
        """Contenu et type d'un fichier préparé de cet univers ; `not_found` si media ne le sert pas (droits, absence,
        type) ou si l'asset appartient à un autre univers : le jeton du codex lit tous les univers, une référence écrite
        dans un élément ne doit ouvrir que les fichiers de son propre univers."""
        ident = asset_uuid(ref)
        try:
            with self._client() as client:
                self._same_universe(client, ident, universe_id)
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

    def cutout_token(self, ref, universe_id) -> dict:
        """Jeton détouré du portrait `ref` de cet univers : `{asset_ref, model}`. Une seconde demande rend le même."""
        ident = asset_uuid(ref)
        try:
            with self._client(self.cutout_timeout) as client:
                self._same_universe(client, ident, universe_id)
                response = client.post(f"{self.origin}/api/v1/preparation-assets/{ident}/token", headers=self._headers())
        except DomainError:
            raise
        except Exception:
            raise DomainError("token_unavailable") from None
        if response.status_code in (404, 422):
            raise DomainError("not_found")
        if response.status_code != 201 or len(response.content) > 65536:
            raise DomainError("token_unavailable")
        try:
            body = response.json()
            asset_uuid(body["asset_ref"])
            model = body.get("model")
            return {"asset_ref": body["asset_ref"], "model": model[:120] if isinstance(model, str) and model else None}
        except Exception:
            raise DomainError("token_unavailable") from None

    # ---------- musique générée (CDC « Musique générée en local », lot 2 ; docs/music.md) ----------
    def submit_music(self, universe_id, music, provider="default") -> str:
        """Soumet le job `music` (MG-3 : rpg-media le passe en dernière priorité, jamais pendant une partie) ; rend
        `media:job/<uuid>`. PC de calcul absent : `service_unavailable`, la bibliothèque libre reste la source."""
        body = {"music": music, "provider": provider, "universe_ref": "codex:" + universe_id}
        try:
            with self._client() as client:
                response = client.post(f"{self.origin}/api/v1/music", json=body, headers=self._headers())
        except Exception:
            raise DomainError("service_unavailable") from None
        if response.status_code == 422:
            raise DomainError("validation_error")
        if response.status_code not in (200, 202) or len(response.content) > 65536:
            raise DomainError("service_unavailable")
        try:
            return "media:job/" + uuid_of(response.json()["id"], "job/")
        except Exception:
            raise DomainError("service_unavailable") from None

    # ---------- portrait animé d'une réplique (CDC « Identité visuelle et sonore des PNJ » v1.2, ID-14) ----------
    def submit_animation(self, universe_id, portrait_ref, audio_ref, provider="default") -> str:
        """Soumet le job `animation` (rpg-media le passe en dernière priorité, la nuit, jamais pendant une partie) ;
        rend `media:job/<uuid>`, le même pour le même portrait et le même audio. Assets inconnus : `validation_error` ;
        rpg-media injoignable ou sans PC de calcul : `service_unavailable`."""
        body = {"animation": {"portrait_asset_id": asset_uuid(portrait_ref), "voice_asset_id": asset_uuid(audio_ref)},
                "provider": provider, "universe_ref": "codex:" + universe_id}
        try:
            with self._client() as client:
                response = client.post(f"{self.origin}/api/v1/animations", json=body, headers=self._headers())
        except Exception:
            raise DomainError("service_unavailable") from None
        if response.status_code in (404, 422):
            raise DomainError("validation_error")
        if response.status_code not in (200, 202) or len(response.content) > 65536:
            raise DomainError("service_unavailable")
        try:
            return "media:job/" + uuid_of(response.json()["id"], "job/")
        except Exception:
            raise DomainError("service_unavailable") from None

    def music_job(self, job_ref) -> dict:
        """État du job : `{status, asset_ids, error_code}` (lisible par le codex seul, qui l'a soumis)."""
        ident = uuid_of(job_ref, "media:job/")
        try:
            with self._client() as client:
                response = client.get(f"{self.origin}/api/v1/jobs/{ident}", headers=self._headers())
            if response.status_code == 404:
                return {"status": "failed", "asset_ids": [], "error_code": "job_not_found"}
            if response.status_code != 200 or len(response.content) > 65536:
                raise DomainError("service_unavailable")
            body = response.json()
            assets = [uuid_of(value, "asset/") for value in body.get("asset_ids") or []]
            status = body["status"] if body.get("status") in ("queued", "running", "done", "failed") else None
            if status is None:
                raise DomainError("service_unavailable")
            code = body.get("error_code")
            return {"status": status, "asset_ids": assets[:3],
                    "error_code": code[:60] if isinstance(code, str) else None}
        except DomainError:
            raise
        except Exception:
            raise DomainError("service_unavailable") from None

    def art_directions(self, universe_id, refs) -> dict:
        """Révision de fiche avec laquelle chaque image a été faite (DAU-8), en une requête (changement de style, lot 4) :
        `{ref: {revision, source, precision_revision} | None}` ; un asset d'un autre univers ou inconnu n'y est pas."""
        assets = {"asset/" + uuid_of(ref, "media:asset/"): ref for ref in refs}
        try:
            with self._client() as client:
                response = client.post(f"{self.origin}/api/v1/assets/art-directions", headers=self._headers(),
                                       json={"universe_ref": "codex:" + universe_id, "asset_ids": list(assets)})
            if response.status_code != 200 or len(response.content) > 262144:
                raise DomainError("service_unavailable")
            items = response.json().get("items")
            if not isinstance(items, dict):
                raise DomainError("service_unavailable")
        except DomainError:
            raise
        except Exception:
            raise DomainError("service_unavailable") from None
        number = lambda value: value if type(value) is int else None
        return {assets[ident]: None if not isinstance(used, dict) else {
            "revision": number(used.get("revision")), "source": used.get("source") if used.get("source") in (
                "universe", "campaign") else None, "precision_revision": number(used.get("precision_revision"))}
            for ident, used in items.items() if ident in assets}

    def music_asset(self, ident, universe_id) -> dict:
        """Modèle, licence et durée d'une version (§9). La durée vient de l'en-tête du WAV : seuls ses premiers octets
        sont lus. Un asset d'un autre univers ou qui n'est pas une musique : `not_found`."""
        try:
            with self._client() as client:
                meta = client.get(f"{self.origin}/api/v1/assets/{ident}", headers=self._headers())
                if meta.status_code in (403, 404):
                    raise DomainError("not_found")
                if meta.status_code != 200 or len(meta.content) > 65536:
                    raise DomainError("service_unavailable")
                body = meta.json()
                if body.get("universe_ref") != "codex:" + universe_id or body.get("type") != "music":
                    raise DomainError("not_found")
                head = bytearray()
                with client.stream("GET", f"{self.origin}/api/v1/assets/{ident}/file", headers=self._headers()) as response:
                    if response.status_code == 200:
                        for chunk in response.iter_bytes():
                            head.extend(chunk)
                            if len(head) >= 4096:
                                break
        except DomainError:
            raise
        except Exception:
            raise DomainError("service_unavailable") from None
        provenance = body.get("provenance") if isinstance(body.get("provenance"), dict) else {}
        license = {key: provenance[key][:300] for key in ("source", "license") if isinstance(provenance.get(key), str)}
        text = lambda value: value[:120] if isinstance(value, str) and value else None
        return {"provider": text(body.get("provider")), "model": text(body.get("model")), "license": license or None,
                "duration_seconds": wav_seconds(bytes(head))}


def wav_seconds(head: bytes) -> float | None:
    """Durée d'un WAV PCM d'après son en-tête (`fmt ` puis taille de `data`) ; None si l'en-tête n'est pas lisible."""
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    position, rate = 12, None
    while position + 8 <= len(head):
        name, size = head[position:position + 4], int.from_bytes(head[position + 4:position + 8], "little")
        if name == b"fmt " and position + 20 <= len(head):
            rate = int.from_bytes(head[position + 16:position + 20], "little")  # octets par seconde
        elif name == b"data":
            return round(size / rate, 2) if rate else None
        position += 8 + size + (size & 1)
    return None


def uuid_of(value, prefix):
    """Identifiant rpg-media réécrit sous sa forme canonique : jamais un segment de chemin arbitraire."""
    try:
        if not isinstance(value, str) or not value.startswith(prefix):
            raise ValueError()
        return str(UUID(value.removeprefix(prefix)))
    except ValueError:
        raise DomainError("service_unavailable") from None


class UnavailableMedia:
    def generate_map(self, owner_sub, universe_id, prompt, *, width, height, lang="en", style_id="style/world-map"):
        raise DomainError("service_unavailable")

    def detect_walls(self, owner_sub, universe_id, image):
        raise DomainError("service_unavailable")

    def submit_map(self, owner_sub, universe_id, prompt, *, width, height, lang="en", style_id="style/world-map"):
        raise DomainError("service_unavailable")

    def map_result(self, owner_sub, universe_id, job_ref):
        raise DomainError("service_unavailable")


class MediaMaps:
    def __init__(self, origin, token, *, development=False, transport=None, timeout=10, wait_seconds=25.0,
                 sleep=time.sleep, clock=time.monotonic, detect_timeout=180):
        url = urlsplit(origin)
        try:
            url.port
        except ValueError:
            raise ValueError("Invalid media origin") from None
        if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ("", "/")
                or url.scheme != "https" and not (development and url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ValueError("Invalid media origin")
        self.origin, self.token, self.transport = origin.rstrip("/"), token, transport
        self.timeout, self.wait_seconds, self.sleep, self.clock = timeout, wait_seconds, sleep, clock
        self.detect_timeout = detect_timeout

    def _call(self, client, path, body, *, binary=False, unavailable=None):
        """``unavailable`` : codes du codex pour les raisons d'un 503 de rpg-media (sinon ``service_unavailable``)."""
        try:
            token = self.token()
        except Exception:
            raise DomainError("service_unavailable") from None
        request_id = str(UUID(current_request_id())) if current_request_id() else str(uuid4())
        try:
            with client.stream("POST", self.origin + path, json=body, headers={
                    "Authorization": "Bearer " + token, "X-Request-ID": request_id,
                    "Accept": "image/*" if binary else "application/json"}) as response:
                if response.status_code in (401, 403, 404):
                    raise DomainError("service_unavailable")
                if response.status_code == 422:
                    raise DomainError("validation_error")
                if response.status_code == 503 and unavailable:
                    response.read()
                    try:
                        reason = response.json()["error"]["details"][0]["code"]
                    except Exception:
                        reason = None
                    raise DomainError(unavailable.get(reason, "service_unavailable"))
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_IMAGE_BYTES:
                        raise DomainError("map_too_large")
                mime = response.headers.get("content-type", "").split(";")[0].strip()
        except DomainError:
            raise
        except Exception:
            raise DomainError("service_unavailable") from None
        if binary:
            return bytes(content), mime
        try:
            return httpx.Response(200, content=bytes(content)).json()
        except Exception:
            raise DomainError("service_unavailable") from None

    def submit_map(self, owner_sub, universe_id, prompt, *, width, height, lang="en", style_id="style/world-map"):
        """Job de carte sans attendre son image (changement de style, lot 4) : rend sa référence ``media:job/…``."""
        body = {"owner_sub": owner_sub, "universe_ref": "codex:" + universe_id, "style_id": style_id,
                "image": {"type": "map", "prompt": prompt, "width": width, "height": height, "lang": lang}}
        with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
            job = self._call(client, "/api/v1/universe-maps/jobs", body)
        return "media:job/" + uuid_of(job.get("id") if isinstance(job, dict) else None, "job/")

    def map_result(self, owner_sub, universe_id, job_ref):
        """État d'un job de ``submit_map`` : None tant qu'il tourne, ``{status: failed}``, ou l'image finie."""
        identity = {"owner_sub": owner_sub, "universe_ref": "codex:" + universe_id}
        ident = uuid_of(job_ref, "media:job/")
        with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
            job = self._call(client, f"/api/v1/universe-maps/jobs/{ident}/status", identity)
            if not isinstance(job, dict) or job.get("status") in ("queued", "running"):
                return None
            if job.get("status") != "done":
                return {"status": "failed"}
            assets = job.get("asset_ids")
            if not isinstance(assets, list) or len(assets) != 1 or not isinstance(assets[0], str):
                return {"status": "failed"}
            asset = uuid_of(assets[0], "asset/")
            content, _ = self._call(client, f"/api/v1/universe-maps/jobs/{ident}/assets/{asset}/file", identity, binary=True)
        return {"status": "done", "content": content, "asset_ref": "media:asset/" + asset,
                "provider": job.get("provider"), "model": job.get("model")}

    def generate_map(self, owner_sub, universe_id, prompt, *, width, height, lang="en", style_id="style/world-map"):
        """``style_id`` : préréglage de rpg-media selon le niveau de la carte (monde vu de dessus, région en vue oblique
        peinte, plan de lieu)."""
        identity = {"owner_sub": owner_sub, "universe_ref": "codex:" + universe_id}
        body = {**identity, "style_id": style_id,
                "image": {"type": "map", "prompt": prompt, "width": width, "height": height, "lang": lang}}
        with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
            job = self._call(client, "/api/v1/universe-maps/jobs", body)
            deadline = self.clock() + self.wait_seconds
            while True:
                ident = "job/" + uuid_of(job.get("id") if isinstance(job, dict) else None, "job/")
                if job.get("status") == "failed":
                    raise DomainError("service_unavailable")
                if job.get("status") == "done":
                    break
                if self.clock() >= deadline:
                    raise DomainError("map_generation_pending")
                self.sleep(0.5)
                job = self._call(client, f"/api/v1/universe-maps/jobs/{ident.removeprefix('job/')}/status", identity)
            assets = job.get("asset_ids")
            if not isinstance(assets, list) or len(assets) != 1 or not isinstance(assets[0], str):
                raise DomainError("service_unavailable")
            asset = uuid_of(assets[0], "asset/")
            content, mime = self._call(client, f"/api/v1/universe-maps/jobs/{ident.removeprefix('job/')}/assets/{asset}/file",
                                       identity, binary=True)
        return {"content": content, "mime": mime, "asset_ref": "media:asset/" + asset, "job_ref": "media:" + ident,
                "provider": job.get("provider"), "model": job.get("model")}

    def detect_walls(self, owner_sub, universe_id, image):
        """Murs et portes proposés par le PC de calcul de rpg-media (CDC Murs, lot 2) ; rien n'est enregistré nulle part."""
        body = {"owner_sub": owner_sub, "universe_ref": "codex:" + universe_id,
                "image_base64": base64.b64encode(image).decode()}
        with httpx.Client(timeout=self.detect_timeout, trust_env=False, follow_redirects=False,
                          transport=self.transport) as client:
            return self._call(client, "/api/v1/universe-maps/walls", body, unavailable={
                "provider_unavailable": "wall_detection_unavailable", "provider_outdated": "wall_detection_unavailable",
                "provider_busy": "wall_detection_busy"})
