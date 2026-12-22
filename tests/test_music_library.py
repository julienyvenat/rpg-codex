"""Bibliothèque musicale de l'univers (CDC « Musique générée en local » v1.1, lot 2 : MG-4, MG-5, MG-10, §13) : demande
soumise à rpg-media par le codex, versions « à écouter », garder / rejeter / autre version par un humain du Studio
seulement, rejeté jamais relayé, joueur jamais servi. rpg-media est simulé (FakeMedia) ; le fournisseur réel est testé dans
rpg-media (tests/test_music.py)."""
from datetime import timedelta
from uuid import uuid4

import pytest

from rpg_codex.core.media import wav_seconds
from rpg_codex.domain import music as music_module
from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.music import MusicDecision, MusicRequestCreate
from rpg_codex.domain.preparation import PreparationSubmit
from rpg_codex.domain.repository import DomainError
from tests.test_access import Membership, actors, engine, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_mcp import call
from tests.test_preparation import U, preparer, world
from tests.test_rest import http  # noqa: F401

LICENSE = {"source": "ACE-Step 1.5 (généré sur le PC de calcul local)", "license": "MIT"}


class FakeMedia:
    """rpg-media vu du codex : jobs `music` du codex, versions de l'univers demandé."""

    def __init__(self):
        self.jobs, self.assets, self.submitted, self.down, self.checks = {}, {}, [], False, 0

    def submit_music(self, universe_id, music, provider="default"):
        if self.down:
            raise DomainError("service_unavailable")
        ref = "media:job/" + str(uuid4())
        self.submitted.append((universe_id, music, provider))
        self.jobs[ref] = {"status": "queued", "asset_ids": [], "error_code": None}
        return ref

    def music_job(self, job_ref):
        self.checks += 1
        if self.down:
            raise DomainError("service_unavailable")
        return self.jobs[job_ref]

    def finish(self, job_ref, count=3, universe=U):
        ids = [str(uuid4()) for _ in range(count)]
        self.assets.update({ident: universe for ident in ids})
        self.jobs[job_ref] = {"status": "done", "asset_ids": ids, "error_code": None}
        return ids

    def music_asset(self, ident, universe_id):
        if self.assets[ident] != universe_id:
            raise DomainError("not_found")
        return {"provider": "local-music", "model": "ace-step-1.5-turbo", "license": LICENSE, "duration_seconds": 150.0}

    def file(self, ref, universe_id):
        return b"RIFF-" + ref.encode(), "audio/wav"


@pytest.fixture(autouse=True)
def always_check(monkeypatch):
    monkeypatch.setattr(music_module, "CHECK_EVERY", timedelta(0))


@pytest.fixture
def scene(setup):  # noqa: F811
    access, _, owner = setup
    world(access, owner)
    access.music_media = FakeMedia()
    return access, owner, access.music_media


def ask(description="chant elfique mélancolique", **extra):
    return MusicRequestCreate.model_validate({"description": description, "style": "high fantasy, harpe celtique",
                                              "scene_id": "scene/dock", **extra})


def decide(access, owner, track, status):
    return access.decide_universe_music(owner, U, track["id"], MusicDecision(expected_revision=track["revision"], status=status))


def queued(access, agent):
    return {row["owner_id"]: row for row in access.preparation_queue(agent, limit=200)["items"] if row["universe_id"] == U}


def test_versions_arrive_to_review_then_the_creator_keeps_one_and_asks_another(scene, actors):  # noqa: F811
    access, owner, media = scene
    agent = preparer(actors)
    asked = access.request_universe_music(agent, U, ask(bpm=70))
    assert asked["status"] == "pending" and asked["id"].startswith("music-request/") and asked["requested_by"] == "service/gm-agents"
    universe, sent, provider = media.submitted[0]
    assert universe == U and provider == "default"
    assert sent == {"description": "chant elfique mélancolique", "style": "high fantasy, harpe celtique", "lang": "fr",
                    "versions": 3, "seed": asked["seed"], "bpm": 70, "scene_ref": "codex:scene/dock"}
    waiting = access.list_universe_music(owner, U)
    assert waiting["items"] == [] and [r["id"] for r in waiting["requests"]] == [asked["id"]]
    # Job fini : chaque version devient un morceau « à écouter » (MG-10), et la scène repart en préparation.
    before = queued(access, agent).get("scene/dock", {}).get("revision", 0)
    media.finish(asked["job_ref"])
    library = access.list_universe_music(owner, U)
    assert library["requests"] == [] and len(library["items"]) == 3
    first = library["items"][0]
    assert {k: first[k] for k in ("status", "scene_id", "style", "duration_seconds", "version_count", "model", "license")} == {
        "status": "to_review", "scene_id": "scene/dock", "style": "high fantasy, harpe celtique", "duration_seconds": 150.0,
        "version_count": 3, "model": "ace-step-1.5-turbo", "license": LICENSE}
    assert sorted(t["title"] for t in library["items"]) == [f"chant elfique mélancolique — version {n}" for n in (1, 2, 3)]
    assert queued(access, agent)["scene/dock"]["revision"] > before and queued(access, agent)["scene/dock"]["reason"] == "music"
    assert access.list_universe_music(owner, U)["items"] == library["items"]  # relu : pas de doublon
    # Le créateur garde la deuxième (parcours §5) : les autres versions de la demande sont rejetées.
    second = next(t for t in library["items"] if t["version"] == 2)
    kept = decide(access, owner, second, "kept")
    assert (kept["status"], kept["decided_by"], kept["revision"]) == ("kept", owner.sub, 2)
    assert [t["id"] for t in access.list_universe_music(owner, U)["items"]] == [second["id"]]  # rejetés jamais proposés
    everything = access.list_universe_music(owner, U, include_rejected=True)["items"]
    assert [t["status"] for t in everything] == ["kept", "rejected", "rejected"]
    # Revenir sur un rejet, puis rejeter le morceau gardé.
    again = decide(access, owner, everything[1], "to_review")
    assert (again["status"], again["decided_by"]) == ("to_review", None)
    assert decide(access, owner, kept, "rejected")["status"] == "rejected"
    # Une autre version : même demande, autre graine, nouveau job.
    other = access.request_universe_music(owner, U, ask())
    assert other["job_ref"] != asked["job_ref"] and media.submitted[1][1]["seed"] == other["seed"]
    assert other["requested_by"] == owner.sub
    assert [r["id"] for r in access.list_universe_music(owner, U, scene_id="scene/dock")["requests"]] == [other["id"]]
    # La préparation voit la bibliothèque de la scène dans son matériau (lot 3 : chercher avant de demander).
    material = access.preparation_material(agent, U, "scene/dock")
    assert [t["id"] for t in material["music"]["items"]] == [again["id"]]
    assert [r["id"] for r in material["music"]["requests"]] == [other["id"]]


def test_only_a_human_of_the_studio_keeps_or_rejects(scene, actors):  # noqa: F811
    access, owner, media = scene
    asked = access.request_universe_music(owner, U, ask())
    media.finish(asked["job_ref"], count=2)
    track = access.list_universe_music(owner, U)["items"][0]
    decision = MusicDecision(expected_revision=1, status="kept")
    agent = preparer(actors, scopes=("codex:prepare", "codex:write"))
    gateway = actors(owner.sub, campaigns={}, universe=U)  # passerelle Claude, limitée à l'univers
    delegated = actors("service/table", campaigns={"campaign/a": "gm"})
    for who in (agent, gateway, delegated):
        with pytest.raises(DomainError) as error:
            access.decide_universe_music(who, U, track["id"], decision, campaign_ref="campaign/a" if who is delegated else None)
        assert error.value.code == "forbidden"
    with pytest.raises(DomainError) as error:  # outil MCP d'écriture de l'IA
        access.as_author("ai").decide_universe_music(owner, U, track["id"], decision)
    assert error.value.code == "forbidden"
    decide(access, owner, track, "kept")
    with pytest.raises(DomainError) as error:
        access.decide_universe_music(owner, U, track["id"], decision)  # révision périmée
    assert error.value.code == "conflict"
    with pytest.raises(DomainError) as error:
        access.decide_universe_music(owner, U, "music/000000000000", decision)
    assert error.value.code == "not_found"


def test_a_player_never_reads_the_library_and_a_rejected_track_is_never_relayed(scene, actors):  # noqa: F811
    access, owner, media = scene
    asked = access.request_universe_music(owner, U, ask())
    media.finish(asked["job_ref"], count=2)
    one, two = access.list_universe_music(owner, U)["items"]
    for call_ in (lambda who: access.list_universe_music(who, U, campaign_ref="campaign/a"),
                  lambda who: access.universe_music_asset(who, U, one["id"], campaign_ref="campaign/a"),
                  lambda who: access.request_universe_music(who, U, ask(), campaign_ref="campaign/a")):
        with pytest.raises(DomainError) as error:
            call_(player(actors))
        assert error.value.code == "forbidden"
    # La table (service délégué de la campagne, vue MJ) lit la bibliothèque de la base et ses fichiers jouables.
    access.grant_service(owner, U, "service/table", "campaign/a", ["read"])
    table = actors("service/table", campaigns={"campaign/a": "gm"})
    assert len(access.list_universe_music(table, U, campaign_ref="campaign/a")["items"]) == 2
    assert access.universe_music_asset(table, U, one["id"], campaign_ref="campaign/a") == one["asset_ref"]
    decide(access, owner, one, "rejected")
    with pytest.raises(DomainError) as error:
        access.universe_music_asset(table, U, one["id"], campaign_ref="campaign/a")
    assert error.value.code == "not_found"
    assert access.universe_music_asset(owner, U, one["id"]) == one["asset_ref"]  # le créateur peut encore l'écouter
    assert access.rejected_music(U, one["asset_ref"]) and not access.rejected_music(U, two["asset_ref"])
    assert [t["id"] for t in access.list_universe_music(table, U, campaign_ref="campaign/a")["items"]] == [two["id"]]


def test_generation_unavailable_or_failed_never_blocks(scene, actors):  # noqa: F811
    access, owner, media = scene
    media.down = True
    with pytest.raises(DomainError) as error:
        access.request_universe_music(owner, U, ask())
    assert error.value.code == "service_unavailable"
    assert access.list_universe_music(owner, U) == {"items": [], "requests": [], "songs": []}
    media.down = False
    asked = access.request_universe_music(owner, U, ask())
    media.down = True
    assert access.list_universe_music(owner, U)["requests"][0]["status"] == "pending"  # rpg-media injoignable : on attend
    media.down = False
    media.jobs[asked["job_ref"]] = {"status": "failed", "asset_ids": [], "error_code": "loop_not_found"}
    failed = access.list_universe_music(owner, U)["requests"][0]
    assert (failed["status"], failed["error_code"]) == ("failed", "loop_not_found")
    # Une version d'un autre univers n'entre jamais dans celle-ci.
    other = access.request_universe_music(owner, U, ask())
    media.finish(other["job_ref"], count=2, universe="universe/island")
    assert access.list_universe_music(owner, U)["items"] == []
    for _ in range(music_module.MAX_PENDING):
        access.request_universe_music(owner, U, ask())
    with pytest.raises(DomainError) as error:
        access.request_universe_music(owner, U, ask())
    assert error.value.code == "conflict"
    with pytest.raises(DomainError) as error:
        access.request_universe_music(owner, U, ask(scene_id="scene/nowhere"))
    assert error.value.code == "not_found"
    access.music_media = None
    with pytest.raises(DomainError) as error:
        access.request_universe_music(preparer(actors), U, ask())
    assert error.value.code == "service_unavailable"


def test_rest_mcp_and_prepared_relay(http, actors):  # noqa: F811
    client, token, access, membership, owner = http
    world(access, owner)
    media = FakeMedia()
    access.music_media = client.app.state.prepared_media = media
    asked = client.post("/api/v1/universes/coast/music/requests", json={"description": "taverne joyeuse", "scene_id": "scene/dock"})
    assert asked.status_code == 202 and asked.json()["status"] == "pending"
    assert client.post("/api/v1/universes/coast/music/requests", json={"description": ""}).status_code == 422
    media.finish(asked.json()["job_ref"], count=2)
    listed = client.get("/api/v1/universes/coast/music")
    assert listed.status_code == 200 and len(listed.json()["items"]) == 2
    track = listed.json()["items"][0]
    slug = track["id"].removeprefix("music/")
    audio = client.get(f"/api/v1/universes/coast/music/{slug}/file")
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/wav"
    assert audio.headers["cache-control"] == "no-store" and audio.content == b"RIFF-" + track["asset_ref"].encode()
    decided = client.post(f"/api/v1/universes/coast/music/{slug}/decision", json={"expected_revision": 1, "status": "rejected"})
    assert decided.status_code == 200 and decided.json()["status"] == "rejected"
    assert client.post(f"/api/v1/universes/coast/music/{slug}/decision", json={"expected_revision": 1, "status": "kept"}).status_code == 409
    assert client.get("/api/v1/universes/coast/music/not-a-track/file").status_code == 422
    # L'agent de préparation passe par le MCP ; il ne garde ni ne rejette rien (aucun outil ne le permet).
    client.headers["Authorization"] = "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})
    made = call(client, "request_universe_music", {"universe_id": U, "request": {"description": "crypte", "scene_id": "scene/dock"}})
    assert not made.get("isError") and made["structuredContent"]["requested_by"] == "service/gm-agents"
    seen = call(client, "list_universe_music", {"universe_id": U, "scene_id": "scene/dock"})["structuredContent"]
    assert len(seen["items"]) == 1 and len(seen["requests"]) == 1
    assert len(call(client, "list_universe_music", {"universe_id": U, "include_rejected": True})["structuredContent"]["items"]) == 2
    assert "decide_universe_music" not in str(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                                         headers={"Accept": "application/json, text/event-stream"}).json())
    client.headers["Authorization"] = "Bearer " + token()
    refused = call(client, "request_universe_music", {"universe_id": U, "request": {"description": "crypte"}})
    assert refused["isError"] and refused["structuredContent"]["error"]["code"] == "forbidden"  # le créateur passe par le Studio
    # Joueur : ni REST ni MCP.
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    assert client.get("/api/v1/universes/coast/music", params={"campaign_ref": "campaign/a"}).status_code == 403
    assert client.get(f"/api/v1/universes/coast/music/{slug}/file", params={"campaign_ref": "campaign/a"}).status_code == 403
    denied = call(client, "list_universe_music", {"universe_id": U, "campaign_ref": "campaign/a"})
    assert denied["isError"] and denied["structuredContent"]["error"]["code"] == "forbidden"
    # Un élément préparé qui pointe vers le morceau rejeté n'est plus relayé.
    client.headers["Authorization"] = "Bearer " + token()
    agent = preparer(actors)
    revision = access.preparation_material(agent, U, "scene/dock")["request_revision"]
    access.store_prepared_elements(agent, U, "scene/dock", PreparationSubmit.model_validate({
        "request_revision": revision, "generator": {"agent": "preparer", "model": "fake"},
        "elements": [{"kind": "music", "key": "main", "source_hash": "a" * 64, "media": {"assets": [track["asset_ref"]]}}]}))
    element = access.list_prepared_elements(owner, U, owner_id="scene/dock", kind="music")["items"][0]
    relayed = client.get(f"/api/v1/universes/coast/prepared/{element['id'].removeprefix('prepared/')}/media/0")
    assert relayed.status_code == 404


def test_migration_24_adds_the_library(engine):  # noqa: F811
    from sqlalchemy import inspect
    assert migrate(engine, target_version=23) == 23
    assert "codex_music_track" not in inspect(engine).get_table_names()
    assert migrate(engine) == 25 and current_version(engine) == 25 and migrate(engine) == 25
    assert {"codex_music_track", "codex_music_request"} <= set(inspect(engine).get_table_names())


def test_wav_duration_comes_from_the_header():
    import io
    import wave
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(2), out.setsampwidth(2), out.setframerate(32000)
        out.writeframes(b"\0\0\0\0" * 32000 * 3)
    assert wav_seconds(buffer.getvalue()[:4096]) == 3.0
    assert wav_seconds(b"ID3 not a wav") is None and wav_seconds(b"") is None


def test_a_slow_or_broken_media_is_not_asked_again_at_every_read(scene, monkeypatch):
    """Revue : rpg-media en panne n'est pas réinterrogé à chaque lecture de la bibliothèque (30 s entre deux relectures)."""
    access, owner, media = scene
    monkeypatch.setattr(music_module, "CHECK_EVERY", timedelta(seconds=30))
    asked = access.request_universe_music(owner, U, ask())
    media.down = True
    for _ in range(3):
        assert access.list_universe_music(owner, U)["requests"][0]["status"] == "pending"
    assert media.checks == 1
    media.down = False
    media.finish(asked["job_ref"])
    assert access.list_universe_music(owner, U)["items"] == []  # relu au plus tôt 30 s plus tard
    monkeypatch.setattr(music_module, "CHECK_EVERY", timedelta(0))
    assert len(access.list_universe_music(owner, U)["items"]) == 3 and media.checks == 2


def test_prepared_media_speaks_the_rpg_media_music_contract():
    """Le client HTTP du codex face aux réponses de rpg-media (docs/music.md, lot 1) : soumission, job, asset, autre univers."""
    import io
    import json
    import wave

    import httpx

    from rpg_codex.core.media import PreparedMedia
    job, asset, other = str(uuid4()), str(uuid4()), str(uuid4())
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(2), out.setsampwidth(2), out.setframerate(32000)
        out.writeframes(b"\0\0\0\0" * 64000)
    seen = []

    def media(request):
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.method == "POST" and request.url.path == "/api/v1/music":
            body = json.loads(request.content)
            assert body["universe_ref"] == "codex:universe/coast" and body["provider"] == "fake-music"
            assert body["music"] == {"description": "crypte", "versions": 2, "seed": 7}
            return httpx.Response(202, json={"id": "job/" + job, "status": "queued", "asset_ids": []})
        if request.url.path == f"/api/v1/jobs/{job}":
            return httpx.Response(200, json={"id": "job/" + job, "status": "done", "asset_ids": ["asset/" + asset],
                                             "error_code": None})
        if request.url.path.startswith("/api/v1/jobs/"):
            return httpx.Response(404, json={})
        if request.url.path in (f"/api/v1/assets/{asset}", f"/api/v1/assets/{other}"):
            universe = "codex:universe/coast" if asset in request.url.path else "codex:universe/island"
            return httpx.Response(200, json={"id": "asset/" + asset, "type": "music", "universe_ref": universe,
                                             "provider": "local-music", "model": "ace-step-1.5-turbo",
                                             "provenance": {"source": "ACE-Step 1.5", "license": "MIT", "x": 1}})
        if request.url.path == f"/api/v1/assets/{asset}/file":
            return httpx.Response(200, content=buffer.getvalue(), headers={"content-type": "audio/wav"})
        return httpx.Response(500)

    client = PreparedMedia("http://localhost:8004", lambda: "media-token", development=True,
                           transport=httpx.MockTransport(media))
    ref = client.submit_music("universe/coast", {"description": "crypte", "versions": 2, "seed": 7}, "fake-music")
    assert ref == "media:job/" + job and seen[0][2] == "Bearer media-token"
    assert client.music_job(ref) == {"status": "done", "asset_ids": [asset], "error_code": None}
    assert client.music_job("media:job/" + str(uuid4()))["error_code"] == "job_not_found"
    assert client.music_asset(asset, "universe/coast") == {
        "provider": "local-music", "model": "ace-step-1.5-turbo", "license": {"source": "ACE-Step 1.5", "license": "MIT"},
        "duration_seconds": 2.0}
    with pytest.raises(DomainError) as error:
        client.music_asset(other, "universe/coast")
    assert error.value.code == "not_found"
    broken = PreparedMedia("http://localhost:8004", lambda: "t", development=True,
                           transport=httpx.MockTransport(lambda request: httpx.Response(503, json={})))
    with pytest.raises(DomainError) as error:
        broken.submit_music("universe/coast", {"description": "x"})
    assert error.value.code == "service_unavailable"
