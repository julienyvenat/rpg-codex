"""Chansons du monde du jeu (CDC « Musique générée en local » v1.1, lot 5 : MG-12 à MG-14, §7, §13) : le créateur
demande une chanson, la préparation (rpg-gm-agents) écrit les paroles depuis le lore, le créateur les valide avant toute
génération ; des paroles qui touchent une ligne sont refusées. rpg-media est simulé (FakeMedia du lot 2)."""
import hashlib

import pytest

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.music import SongCreate, SongDecision, SongLyrics
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup  # noqa: F401 - fixtures partagées
from tests.test_mcp import call
from tests.test_music_library import FakeMedia, always_check, scene  # noqa: F401
from tests.test_preparation import U, preparer, world
from tests.test_rest import http  # noqa: F401

LYRICS = "[Verse 1]\nAu Sanglier d'or on boit jusqu'au matin\n[Chorus]\nLevez vos chopes, compagnons de route"


def ask(lang="fr", **extra):
    return SongCreate.model_validate({"description": "chant de taverne du port", "style": "folk, luth",
                                      "scene_id": "scene/dock", "lang": lang, **extra})


def written(song, lyrics=LYRICS, themes=(), **extra):
    return SongLyrics.model_validate({"expected_revision": song["revision"], "lyrics": lyrics, "themes": list(themes),
                                      **extra})


def decide(access, owner, song, action, **extra):
    return access.decide_universe_song(owner, U, song["id"], SongDecision.model_validate(
        {"expected_revision": song["revision"], "action": action, **extra}))


def remove_theme(access, owner, theme):
    """Le créateur retire un thème du scénario de la scène : c'est une ligne pour tout ce que la scène produit."""
    scenario = access.get_entity(owner, U, "scenario/light")
    access.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=scenario["revision"], data={
        "premise": {"en": "A lighthouse goes dark"}, "sensitive_themes": [{"theme": theme, "treatment": "removed"}]}))


def test_lyrics_are_written_then_approved_before_any_generation(scene, actors):  # noqa: F811
    """MG-12, MG-13 : la demande attend ses paroles, rien ne part à rpg-media avant la validation du créateur ; la
    validation porte l'empreinte des paroles exactes."""
    access, owner, media = scene
    agent = preparer(actors)
    song = access.request_universe_song(owner, U, ask())
    assert song["status"] == "writing" and song["id"].startswith("song/") and song["lyrics"] is None
    assert media.submitted == []
    todo = access.songs_to_write(agent)["items"]
    assert [(item["universe_id"], item["id"], item["lang"], item["scene_id"]) for item in todo] == [
        (U, song["id"], "fr", "scene/dock")]
    ready = access.store_song_lyrics(agent, U, song["id"], written(todo[0], themes=["addiction"]))
    assert (ready["status"], ready["lyrics"], ready["themes"]) == ("to_validate", LYRICS, ["addiction"])
    assert access.songs_to_write(agent)["items"] == [] and media.submitted == []
    assert access.list_universe_music(owner, U)["songs"][0]["status"] == "to_validate"
    # Validation : un humain du Studio seulement ; jamais l'agent ni la passerelle Claude.
    for who in (agent, actors(owner.sub, campaigns={}, universe=U)):
        with pytest.raises(DomainError) as error:
            access.decide_universe_song(who, U, song["id"], SongDecision(expected_revision=ready["revision"],
                                                                          action="approve"))
        assert error.value.code == "forbidden"
    approved = decide(access, owner, ready, "approve")
    assert approved["status"] == "approved" and approved["approved_by"] == owner.sub
    universe, sent, _ = media.submitted[0]
    assert universe == U and sent["description"] == "chant de taverne du port" and sent["versions"] == 2
    assert sent["song"]["lyrics"] == LYRICS and sent["song"]["lang"] == "fr"
    assert sent["song"]["approval"]["by"] == owner.sub
    assert sent["song"]["approval"]["lyrics_sha256"] == hashlib.sha256(LYRICS.encode()).hexdigest()
    # Les versions arrivent « à écouter » avec leurs paroles, leur langue et leurs thèmes (filtre de la table).
    request = access.list_universe_music(owner, U)["requests"][0]
    assert request["song_id"] == song["id"]
    media.finish(request["job_ref"], count=2)
    tracks = access.list_universe_music(owner, U)["items"]
    assert len(tracks) == 2 and all(t["song"] == {"id": song["id"], "lang": "fr", "lyrics": LYRICS,
                                                  "themes": ["addiction"]} for t in tracks)
    # Une autre version de la même chanson : même paroles validées, autre graine.
    again = decide(access, owner, approved, "approve")
    assert media.submitted[1][1]["seed"] != sent["seed"] and media.submitted[1][1]["song"]["lyrics"] == LYRICS
    assert again["status"] == "approved"


def test_the_creator_asks_another_writing_or_abandons(scene, actors):  # noqa: F811
    access, owner, media = scene
    agent = preparer(actors)
    song = access.request_universe_song(owner, U, ask(lang="en", note="a hymn of the lighthouse keepers"))
    ready = access.store_song_lyrics(agent, U, song["id"], written(access.songs_to_write(agent)["items"][0],
                                                                     lyrics="[Verse]\nKeepers of the light"))
    rewrite = decide(access, owner, ready, "rewrite", note="plus joyeux, sans la mer")
    assert (rewrite["status"], rewrite["note"]) == ("writing", "plus joyeux, sans la mer")
    todo = access.songs_to_write(agent)["items"][0]
    assert todo["previous_lyrics"] == "[Verse]\nKeepers of the light" and todo["lang"] == "en"
    with pytest.raises(DomainError) as error:  # paroles d'une écriture périmée
        access.store_song_lyrics(agent, U, song["id"], written(ready))
    assert error.value.code == "conflict"
    with pytest.raises(DomainError) as error:  # rien à valider tant que les paroles s'écrivent
        decide(access, owner, rewrite, "approve")
    assert error.value.code == "conflict"
    abandoned = decide(access, owner, rewrite, "abandon")
    assert abandoned["status"] == "abandoned" and access.list_universe_music(owner, U)["songs"] == []
    assert access.songs_to_write(agent)["items"] == [] and media.submitted == []


def test_lyrics_touching_a_line_are_refused(scene, actors):  # noqa: F811
    """MG-14 : un thème retiré du scénario de la scène est une ligne ; des paroles qui la touchent ne sont jamais
    proposées, et une ligne posée avant la validation la refuse."""
    access, owner, media = scene
    agent = preparer(actors)
    remove_theme(access, owner, "spiders-insects")
    song = access.request_universe_song(owner, U, ask())
    todo = access.songs_to_write(agent)["items"][0]
    assert todo["lines"] == ["spiders-insects"]  # l'écriture les évite d'abord
    failed = access.store_song_lyrics(agent, U, song["id"], written(todo, themes=["spiders-insects"]))
    assert (failed["status"], failed["error_code"], failed["lyrics"]) == ("failed", "lyrics_touch_a_line", None)
    # L'agent peut aussi déclarer lui-même l'échec (paroles réécrites sans succès).
    other = access.request_universe_song(owner, U, ask())
    gave_up = access.store_song_lyrics(agent, U, other["id"], SongLyrics(
        expected_revision=other["revision"], error_code="lyrics_touch_a_line"))
    assert gave_up["status"] == "failed"
    # Ligne posée après l'écriture, avant la validation : la validation est refusée.
    third = access.request_universe_song(owner, U, ask())
    ready = access.store_song_lyrics(agent, U, third["id"], written(third, themes=["gore"]))
    remove_theme(access, owner, "gore")
    with pytest.raises(DomainError) as error:
        decide(access, owner, ready, "approve")
    assert error.value.code == "lyrics_touch_a_line" and media.submitted == []
    # Une chanson d'univers (sans scène) n'a pas de ligne de scénario : les lignes des joueurs sont filtrées à la table.
    loose = access.request_universe_song(owner, U, ask(scene_id=None))
    assert next(i for i in access.songs_to_write(agent)["items"] if i["id"] == loose["id"])["lines"] == []


def test_validation_of_the_request_and_themes(scene, actors):  # noqa: F811
    access, owner, _ = scene
    agent = preparer(actors)
    for bad in ({"lang": "de"}, {"description": ""}, {"note": "x" * 501}):
        with pytest.raises(ValueError):
            ask(**bad)
    song = access.request_universe_song(owner, U, ask())
    for bad in ({"themes": ["not-a-theme"]}, {"lyrics": "x" * 4001}, {"lyrics": None}):
        with pytest.raises(ValueError):
            SongLyrics.model_validate({"expected_revision": 1, "lyrics": LYRICS, **bad})
    with pytest.raises(DomainError) as error:  # le créateur ne remplit pas les paroles à la place de l'IA
        access.store_song_lyrics(owner, U, song["id"], written(song))
    assert error.value.code == "forbidden"
    with pytest.raises(DomainError) as error:
        access.request_universe_song(owner, U, ask(scene_id="scene/nowhere"))
    assert error.value.code == "not_found"
    access.music_media = None  # PC de calcul absent : la chanson attend ses paroles, la validation est refusée
    ready = access.store_song_lyrics(agent, U, song["id"], written(song))
    with pytest.raises(DomainError) as error:
        decide(access, owner, ready, "approve")
    assert error.value.code == "service_unavailable"


def test_rest_and_mcp(http, actors):  # noqa: F811
    client, token, access, membership, owner = http
    world(access, owner)
    media = FakeMedia()
    access.music_media = client.app.state.prepared_media = media
    made = client.post("/api/v1/universes/coast/songs", json={"description": "complainte", "lang": "fr"})
    assert made.status_code == 202 and made.json()["status"] == "writing"
    assert client.post("/api/v1/universes/coast/songs", json={"description": "x", "lang": "de"}).status_code == 422
    song_id = made.json()["id"]
    client.headers["Authorization"] = "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})
    todo = call(client, "list_songs_to_write", {"limit": 5})["structuredContent"]["items"]
    assert [item["id"] for item in todo] == [song_id]
    stored = call(client, "store_song_lyrics", {"universe_id": U, "song_id": song_id, "lyrics": {
        "expected_revision": todo[0]["revision"], "lyrics": LYRICS, "themes": []}})
    assert not stored.get("isError") and stored["structuredContent"]["status"] == "to_validate"
    tools = str(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                            headers={"Accept": "application/json, text/event-stream"}).json())
    assert "decide_universe_song" not in tools  # la validation reste humaine, dans le Studio
    client.headers["Authorization"] = "Bearer " + token()
    slug = song_id.removeprefix("song/")
    decided = client.post(f"/api/v1/universes/coast/songs/{slug}/decision",
                          json={"expected_revision": stored["structuredContent"]["revision"], "action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved" and len(media.submitted) == 1
    assert client.get("/api/v1/universes/coast/music").json()["songs"][0]["id"] == song_id
    refused = call(client, "list_songs_to_write", {"limit": 5})
    assert refused["isError"] and refused["structuredContent"]["error"]["code"] == "forbidden"


def test_migration_25_adds_songs(engine):  # noqa: F811
    from sqlalchemy import inspect
    assert migrate(engine, target_version=24) == 24
    assert migrate(engine) == 25 and current_version(engine) == 25 and migrate(engine) == 25
    assert "codex_song" in inspect(engine).get_table_names()
    assert "song" in {c["name"] for c in inspect(engine).get_columns("codex_music_track")}
    assert {"song_id", "song"} <= {c["name"] for c in inspect(engine).get_columns("codex_music_request")}


def test_a_song_changed_during_the_approval_keeps_its_new_status_and_its_job_is_followed(scene, actors):  # noqa: F811
    """Revue : abandonnée pendant l'appel à rpg-media, la chanson reste abandonnée ; le job soumis reste suivi."""
    access, owner, media = scene
    song = access.request_universe_song(owner, U, ask())
    ready = access.store_song_lyrics(preparer(actors), U, song["id"], written(song))
    submit = media.submit_music

    def racing(universe_id, music, provider="default"):
        ref = submit(universe_id, music, provider)
        decide(access, owner, ready, "abandon")
        return ref
    media.submit_music = racing
    assert decide(access, owner, ready, "approve")["status"] == "abandoned"
    request = access.list_universe_music(owner, U)["requests"][0]
    assert request["song_id"] == song["id"] and request["job_ref"] == "media:job/" + request["job_ref"].split("/")[-1]


def test_versions_carry_the_approved_lyrics_even_after_a_rewrite(scene, actors):  # noqa: F811
    """Revue : le job chante les paroles validées ; réécrites avant la fin du job, les versions gardent les paroles et
    les thèmes validés (la table filtre sur eux, MG-14)."""
    access, owner, media = scene
    agent = preparer(actors)
    song = access.request_universe_song(owner, U, ask())
    ready = access.store_song_lyrics(agent, U, song["id"], written(song, themes=["addiction"]))
    approved = decide(access, owner, ready, "approve")
    decide(access, owner, approved, "rewrite", note="autre chose")
    job_ref = access.list_universe_music(owner, U)["requests"][0]["job_ref"]
    media.finish(job_ref, count=2)
    tracks = access.list_universe_music(owner, U)["items"]
    assert len(tracks) == 2 and all(t["song"] == {"id": song["id"], "lang": "fr", "lyrics": LYRICS,
                                                  "themes": ["addiction"]} for t in tracks)
