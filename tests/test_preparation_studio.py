"""Préparation du scénario, lot 3 (CDC v1.0, PS-5, PS-6 ; §14.2) : avancement par scène dans le Studio, écoute et
aperçu des médias préparés, regénération, correction d'un texte ou remplacement d'un fichier, toujours conservés.

Les fichiers restent dans rpg-media ; le codex les relaie au Studio (jeton de service `media:prepare`) après avoir
vérifié la vue MJ complète du lecteur. rpg-media est simulé ici au contrat de sa PR « préparation » (docs/preparation.md).
"""
import base64
import json
from uuid import UUID

import httpx
import pytest

from rpg_codex.core.media import PreparedMedia
from rpg_codex.core.service_token import ServiceTokenProvider
from rpg_codex.domain.preparation import PreparedCorrection
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_preparation import U, five, preparer, queue, submit, world
from tests.test_rest import http  # noqa: F401
from tests.test_service_token import SECRET, Clock, Hub, secret_file

ASSET = "media:asset/0f6a8a3e-1111-4222-8333-444455556666"


def png():
    """PNG 1×1 ; rpg-media (simulé ici) le normalise et le valide à l'import."""
    return base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class FakeMedia:
    """Le relais du Studio vers rpg-media, au contrat de PreparedMedia."""

    def __init__(self):
        self.files = {ASSET: (b"RIFFfake-wav", "audio/wav")}
        self.uploads = []

    def file(self, ref, universe_id):
        if ref not in self.files or universe_id != U:
            raise DomainError("not_found")
        return self.files[ref]

    def upload(self, universe_id, kind, content, mime, title, operation_id):
        ref = f"media:asset/{UUID(operation_id)}"
        self.uploads.append((universe_id, kind, mime, title, operation_id))
        self.files[ref] = (content, mime)
        return ref

    def cutout_token(self, ref, universe_id):
        raise DomainError("token_unavailable")  # PC de calcul éteint (jeton détouré, ID-12)


def prepared(access, actors, owner):
    world(access, owner)
    agent = preparer(actors)
    elements = five()
    elements[0] = {**elements[0], "media": {"input": "a" * 64, "job": "job/x", "assets": [ASSET]}}
    access.store_prepared_elements(agent, U, "scene/dock", submit(queue(access, agent)["scene/dock"]["revision"], *elements))
    return agent, {e["kind"]: e for e in access.list_prepared_elements(owner, U, owner_id="scene/dock")["items"]}


def test_correcting_a_spoken_text_drops_its_stale_voice(setup, actors):
    access, _, owner = setup
    _, elements = prepared(access, actors, owner)
    narration = elements["narration"]
    assert narration["media"]["assets"] == [ASSET]
    corrected = access.correct_prepared_element(owner, U, narration["id"], PreparedCorrection(
        expected_revision=narration["revision"], text={"fr": "Le bac accoste dans un silence de mort."}))
    # La voix enregistrée ne dit plus ce texte : elle est retirée ; la table lira le texte corrigé (voix en direct).
    assert corrected["corrected"] and corrected["media"] is None
    # Une correction qui fournit aussi son média le garde.
    again = access.correct_prepared_element(owner, U, narration["id"], PreparedCorrection(
        expected_revision=corrected["revision"], text={"fr": "Autre texte."}, media={"assets": [ASSET]}))
    assert again["media"] == {"assets": [ASSET]}
    # Un texte d'attente n'a pas de voix : rien à retirer, rien ne casse.
    wait = elements["waiting_text"]
    assert access.correct_prepared_element(owner, U, wait["id"], PreparedCorrection(
        expected_revision=wait["revision"], text={"fr": "…"}))["media"] is None


def test_service_token_provider_for_media_preparation(tmp_path):
    hub = Hub()
    get = ServiceTokenProvider("https://hub.test", secret_file(tmp_path), transport=httpx.MockTransport(hub), clock=Clock(),
                               audience="rpg-media", scopes=["media:read", "media:prepare"])
    assert get() == "JWT1"
    assert json.loads(hub.tokens[0].content) == {"service": "codex", "secret": SECRET, "audience": "rpg-media",
                                                 "scopes": ["media:read", "media:prepare"]}
    with pytest.raises(ValueError):
        ServiceTokenProvider("https://hub.test", secret_file(tmp_path), audience="rpg-media", scopes=["media:generate"])


def test_prepared_media_client_contract():
    calls = []

    def handler(request):
        calls.append(request)
        if not request.url.path.endswith("/file") and request.url.path.startswith("/api/v1/assets/"):
            other = "other" if "66667777" in request.url.path else "coast"
            return httpx.Response(200, json={"universe_ref": "codex:universe/" + other, "campaign_ref": None})
        if request.url.path.endswith("/file"):
            if "bad" in request.url.path:
                return httpx.Response(200, content=b"<html>", headers={"Content-Type": "text/html"})
            return httpx.Response(200, content=b"RIFFx", headers={"Content-Type": "audio/wav"})
        if request.url.path == "/api/v1/preparation-assets":
            return httpx.Response(201, json={"asset_ref": ASSET, "type": "scene", "mime": "image/png", "label": "x"})
        return httpx.Response(404)

    media = PreparedMedia("https://media.test", lambda: "TOKEN", transport=httpx.MockTransport(handler))
    assert media.file(ASSET, U) == (b"RIFFx", "audio/wav")
    assert str(calls[0].url) == "https://media.test/api/v1/assets/0f6a8a3e-1111-4222-8333-444455556666"
    assert str(calls[1].url) == "https://media.test/api/v1/assets/0f6a8a3e-1111-4222-8333-444455556666/file"
    assert calls[1].headers["Authorization"] == "Bearer TOKEN"
    # un asset d'un autre univers n'est jamais relayé, même si sa référence a été écrite dans un élément
    with pytest.raises(DomainError):
        media.file("media:asset/0f6a8a3e-1111-4222-8333-555566667777", U)
    with pytest.raises(DomainError):
        media.file("media:asset/../../etc", U)
    with pytest.raises(DomainError):
        media.file("media:asset/0f6a8a3e-1111-4222-8333-444455550bad", U)  # media répond autre chose qu'un fichier attendu
    ref = media.upload(U, "scene", png(), "image/png", "Phare", "9d7d6c4e-5555-4666-8777-888899990000")
    upload = calls[-1]
    assert ref == ASSET and upload.method == "POST" and upload.headers["Content-Type"] == "image/png"
    assert dict(upload.url.params) == {"universe_ref": "codex:universe/coast", "kind": "scene", "title": "Phare",
                                       "operation_id": "9d7d6c4e-5555-4666-8777-888899990000", "lang": "fr"}
    with pytest.raises(ValueError):
        PreparedMedia("http://media.example", lambda: "T")  # https obligatoire hors développement


@pytest.fixture
def studio(http):
    client, token, access, membership, owner = http
    media = FakeMedia()
    client.app.state.prepared_media = media
    return client, token, access, owner, media


def slug_of(element):
    return element["id"].split("/", 1)[1]


def test_studio_listens_to_a_prepared_voice_through_the_codex(studio, actors):
    client, token, access, owner, media = studio
    _, elements = prepared(access, actors, owner)
    url = f"/api/v1/universes/coast/prepared/{slug_of(elements['narration'])}/media/0"
    response = client.get(url)
    assert response.status_code == 200 and response.content == b"RIFFfake-wav"
    assert response.headers["content-type"] == "audio/wav" and response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get(url.replace("/media/0", "/media/1")).status_code == 404
    assert client.get(f"/api/v1/universes/coast/prepared/{slug_of(elements['image'])}/media/0").status_code == 404
    # MJ seul : un joueur n'entend jamais un contenu préparé avant sa diffusion
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    assert client.get(url + "?campaign_ref=campaign/a").status_code in (403, 404)
    client.headers["Authorization"] = "Bearer " + token()
    client.app.state.prepared_media = None
    assert client.get(url).status_code == 503


def test_creator_replaces_an_image_and_corrects_a_narration_and_both_are_kept(studio, actors):
    """§14.2 : le créateur corrige une image et une narration après coup ; ses corrections sont conservées."""
    client, _, access, owner, media = studio
    agent, elements = prepared(access, actors, owner)
    image = elements["image"]
    replaced = client.post(f"/api/v1/universes/coast/prepared/{slug_of(image)}/media?expected_revision={image['revision']}",
                           content=png(), headers={"Content-Type": "image/png"})
    assert replaced.status_code == 200, replaced.text
    body = replaced.json()
    assert body["corrected"] and body["status"] == "ready" and body["origin"] == "creator"
    assert body["media"]["assets"][0] in media.files and media.uploads[0][:3] == ("universe/coast", "scene", "image/png")
    assert client.get(f"/api/v1/universes/coast/prepared/{slug_of(image)}/media/0").content == png()
    narration = elements["narration"]
    patched = client.patch(f"/api/v1/universes/coast/prepared/{slug_of(narration)}",
                           json={"expected_revision": narration["revision"], "text": {"fr": "Texte de la créatrice."}})
    assert patched.status_code == 200 and patched.json()["corrected"]
    # L'agent repasse (la scène a changé) : il ne peut écraser aucune des deux corrections.
    access.update_entity(owner, U, "location/port", EntityPatch(expected_revision=1, body={"en": "A burning harbor"}))
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(queue(access, agent)["scene/dock"]["revision"],
                                                                           *five("v2")))
    assert set(report["skipped_corrected"]) == {image["id"], narration["id"]}
    kept = {e["kind"]: e for e in access.list_prepared_elements(owner, U, owner_id="scene/dock")["items"]}
    assert kept["image"]["media"] == body["media"] and kept["narration"]["text"] == {"fr": "Texte de la créatrice."}


def test_replacement_checks_kind_type_revision_and_rights(studio, actors):
    client, token, access, owner, media = studio
    _, elements = prepared(access, actors, owner)
    image, wait, music = elements["image"], elements["waiting_text"], elements["music"]
    path = f"/api/v1/universes/coast/prepared/{slug_of(image)}/media?expected_revision={image['revision']}"
    assert client.post(path, content=b"RIFFx", headers={"Content-Type": "audio/wav"}).status_code == 422
    assert client.post(path.replace(f"={image['revision']}", "=99"), content=png(),
                       headers={"Content-Type": "image/png"}).status_code == 409
    wait_path = f"/api/v1/universes/coast/prepared/{slug_of(wait)}/media?expected_revision={wait['revision']}"
    assert client.post(wait_path, content=png(), headers={"Content-Type": "image/png"}).status_code == 422
    music_path = f"/api/v1/universes/coast/prepared/{slug_of(music)}/media?expected_revision={music['revision']}"
    sound = client.post(music_path, content=b"ID3fake", headers={"Content-Type": "audio/mp3"})  # alias d'un navigateur
    assert sound.status_code == 200 and sound.json()["origin"] == "creator" and sound.json()["license"] is None
    assert media.uploads[-1][1:3] == ("music", "audio/mpeg")
    client.headers["Authorization"] = "Bearer " + token(scopes=["codex:read"])
    assert client.post(path, content=png(), headers={"Content-Type": "image/png"}).status_code == 403
    assert len(media.uploads) == 1  # seul le son accepté est parti vers media : aucun envoi pour un refus


def test_the_studio_requests_of_the_preparation_view_are_accepted(studio, actors):
    """Mêmes appels que l'écran « Préparation » du Studio (studio.js)."""
    client, _, access, owner, _ = studio
    prepared(access, actors, owner)
    progress = client.get("/api/v1/universes/coast/preparation/progress")
    assert progress.status_code == 200 and progress.json()["scenes"][0]["state"] in ("ready", "in_progress")
    for owner_id in ("scene/dock", "universe/coast"):
        listed = client.get(f"/api/v1/universes/coast/prepared?owner_id={owner_id}&limit=200")
        assert listed.status_code == 200, listed.text
    assert client.get("/api/v1/universes/coast/prepared?owner_id=scene/dock&limit=200&lang=fr").status_code == 422


def test_studio_shell_has_the_preparation_view_and_allows_same_origin_media(http):
    client, *_ = http
    script = client.get("/studio/assets/studio.js").text
    assert "text:{...(row.text||{}),[lang]:area.value}" in script  # corriger une langue garde les autres
    assert "showPreparation" in script and "preparation:'Préparation'" in script
    from rpg_codex.api.studio import HEADERS
    assert "media-src 'self'" in HEADERS["Content-Security-Policy"] and "img-src 'self'" in HEADERS["Content-Security-Policy"]
