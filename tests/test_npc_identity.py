"""Identité visuelle et sonore des PNJ, lots 2 et 4 (CDC v1.0, §13) : bloc identité d'un PNJ ou d'un type de créature,
propositions confirmées par le seul créateur humain (ID-3), relance, ancienne identité gardée jusqu'au remplacement (ID-4),
héritage du type de créature et cri d'une créature muette (ID-5, ID-10), répliques fétiches, visibilité par rôle (ID-2)
et aller-retour de l'archive Markdown (ID-8)."""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import inspect

from rpg_codex.config import Settings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.archive import read_zip
from rpg_codex.domain.database import current_version, make_engine, migrate
from rpg_codex.domain.identities import IdentityConfirm, IdentityPatch, IdentityProposal, LinesSubmit
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_preparation import preparer, submit, element, world
from tests.test_rest import http  # noqa: F401

U = "universe/coast"
SECRETS = ("PORTRAIT_PROMPT", "VOICE_DESCRIPTION", "VOICE_TRANSCRIPT", "LINE_SECRET", "PORTRAIT_DESCRIPTION")


def asset():
    return "media:asset/" + str(uuid.uuid4())


def portraits(count=3, description="PORTRAIT_DESCRIPTION: a grumpy dwarf"):
    return IdentityProposal.model_validate({"facet": "portrait", "description": description, "candidates": [
        {"asset_ref": asset(), "prompt": f"PORTRAIT_PROMPT {n}", "seed": n, "model": "sd15", "provider": "local-image"}
        for n in range(count)]})


def voices(count=2):
    return IdentityProposal.model_validate({"facet": "voice", "description": "VOICE_DESCRIPTION: deep, gravelly", "candidates": [
        {"asset_ref": asset(), "transcript": "VOICE_TRANSCRIPT", "lang": "fr", "model": "qwen3-tts-1.7b-voicedesign",
         "seed": n} for n in range(count)]})


def cry(title="Boar grunt"):
    return IdentityProposal.model_validate({"facet": "cry", "candidates": [
        {"asset_ref": asset(), "title": title, "license": {"source": "Freesound", "license": "CC0-1.0",
                                                           "attribution": "Boar grunt par someone (Freesound)",
                                                           "url": "https://freesound.org/s/1/"}}]})


def leaks(value):
    text = json.dumps(value, ensure_ascii=False)
    return [secret for secret in SECRETS if secret in text]


def tasks(access, owner):
    return {(item["kind"], item["target_id"]): item for item in access.universe_tasks(owner, U)["items"]}


def test_the_creator_confirms_or_relaunches_portrait_and_voice(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    proposed = access.propose_identity(agent, U, "npc/mara", portraits())
    assert proposed["portrait"]["status"] == "proposed" and [c["id"] for c in proposed["portrait"]["candidates"]] == ["1", "2", "3"]
    assert proposed["portrait"]["description"].startswith("PORTRAIT_DESCRIPTION") and proposed["effective"]["portrait"] is None
    revision = access.propose_identity(agent, U, "npc/mara", voices())["revision"]

    # Rien n'est définitif sans le créateur humain : ni l'agent, ni une IA agissant pour lui, ni la passerelle Claude.
    choice = IdentityConfirm(expected_revision=revision, facet="portrait", candidate_id="2")
    with failure("forbidden"):
        access.confirm_identity(agent, U, "npc/mara", choice)
    with failure("forbidden"):
        access.as_author("ai", "conversation/c1").confirm_identity(owner, U, "npc/mara", choice)
    with failure("forbidden"):
        access.confirm_identity(actors(universe=U), U, "npc/mara", choice)
    with failure("conflict"):
        access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=1, facet="portrait", candidate_id="2"))
    with failure("not_found"):
        access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="portrait",
                                                                      candidate_id="9"))
    confirmed = access.confirm_identity(owner, U, "npc/mara", choice)
    portrait = confirmed["portrait"]
    assert portrait["status"] == "confirmed" and portrait["candidates"] == [] and portrait["confirmed"]["seed"] == 1
    assert portrait["confirmed_by"] == owner.sub and confirmed["effective"]["portrait"]["from"] == "npc/mara"
    assert confirmed["voice"]["status"] == "proposed"

    # Relancer avec une description plus précise : la tâche de génération repart, l'ancien choix reste en place (ID-4).
    relaunched = access.update_identity(owner, U, "npc/mara", IdentityPatch(
        expected_revision=confirmed["revision"], descriptions={"portrait": "PORTRAIT_DESCRIPTION: one eye, red beard"},
        relaunch=["portrait"]))
    task = tasks(access, owner)[("npc_portrait", "npc/mara")]
    assert task["state"] == "queued" and relaunched["portrait"]["confirmed"] == portrait["confirmed"]
    assert access.task_material(agent, U, "npc_portrait", "npc/mara")["identity"]["portrait"]["description"].endswith("red beard")
    again = access.propose_identity(agent, U, "npc/mara", portraits(2, description=None))
    assert again["portrait"]["status"] == "proposed" and again["portrait"]["confirmed"] == portrait["confirmed"]
    assert [c["id"] for c in again["portrait"]["candidates"]] == ["4", "5"]  # numérotation jamais réutilisée
    assert again["effective"]["portrait"]["asset_ref"] == portrait["confirmed"]["asset_ref"]
    replaced = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=again["revision"],
                                                                             facet="portrait", candidate_id="5"))
    assert replaced["effective"]["portrait"]["asset_ref"] == again["portrait"]["candidates"][1]["asset_ref"]

    # Une voix confirmée : répliques fétiches et de scénario sont à réenregistrer avec elle (parcours, étape 4).
    voice = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=replaced["revision"], facet="voice",
                                                                          candidate_id="1"))
    assert voice["voice"]["confirmed"]["transcript"] == "VOICE_TRANSCRIPT"
    assert tasks(access, owner)[("npc_lines", "npc/mara")]["state"] == "queued"
    queued = {item["owner_id"]: item for item in access.preparation_queue(agent, limit=200)["items"]}
    assert queued["scene/dock"]["reason"] == "dependency"
    material = access.preparation_material(agent, U, "scene/dock")
    assert material["identities"]["npc/mara"]["effective"]["voice"]["asset_ref"] == voice["voice"]["confirmed"]["asset_ref"]


def test_players_never_see_prompts_voice_descriptions_or_lines(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    revision = access.propose_identity(agent, U, "npc/mara", portraits())["revision"]
    access.propose_identity(agent, U, "npc/mara", voices())
    revision = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision + 1, facet="portrait",
                                                                             candidate_id="1"))["revision"]
    access.set_identity_lines(agent, U, "npc/mara", LinesSubmit.model_validate({"lines": [
        {"key": "greeting", "text": {"fr": "LINE_SECRET bonjour"}}]}))
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, element("npc_line", "npc/mara#1", "LINE_SECRET scène",
                                                                             "mara", npc_id="npc/mara")))
    full = access.get_identity(owner, U, "npc/mara")
    assert set(SECRETS) <= set(leaks(full)) and full["scenario_lines"][0]["text"] == {"fr": "LINE_SECRET scène"}

    pl = player(actors)
    with failure("not_found"):  # fiche non révélée : rien, pas même l'existence d'un portrait
        access.get_identity(pl, U, "npc/mara", campaign_ref="campaign/a")
    access.reveal(owner, U, "npc/mara", "campaign/a", scope="presence")
    projected = access.get_identity(pl, U, "npc/mara", campaign_ref="campaign/a")
    assert projected == {"owner_id": "npc/mara", "has_portrait": True} and not leaks(projected)
    assert access.identity_media(pl, U, "npc/mara", "portrait", "confirmed", campaign_ref="campaign/a").startswith("media:asset/")
    for facet, item in (("voice", "1"), ("portrait", "2"), ("line", "greeting"), ("voice", "confirmed")):
        with failure("not_found"):
            access.identity_media(pl, U, "npc/mara", facet, item, campaign_ref="campaign/a")
    # Projection joueur demandée par le MJ (« Prévisualiser joueur ») : même réponse.
    assert access.as_player_view().get_identity(owner, U, "npc/mara", campaign_ref="campaign/a") == projected
    with failure("forbidden"):
        access.list_identities(pl, U, campaign_ref="campaign/a")
    with failure("not_found"):  # un type de créature n'a pas de fiche à révéler
        access.get_identity(pl, U, "monster/boar", campaign_ref="campaign/a")
    with failure("forbidden"):  # un joueur n'écrit rien
        access.update_identity(pl, U, "npc/mara", IdentityPatch(expected_revision=revision, relaunch=["voice"]),
                               campaign_ref="campaign/a")
    other = player(actors, "b")  # campagne où la fiche n'est pas révélée
    with failure("not_found"):
        access.get_identity(other, U, "npc/mara", campaign_ref="campaign/b")
    # Le MJ IA de la campagne (service délégué en lecture) lit tout, pour faire parler le PNJ en session.
    access.grant_service(owner, U, "service/gm-agents", "campaign/a", ["read"])
    gm = actors("service/gm-agents", campaigns={"campaign/a": "gm"}, scopes=["codex:read"])
    assert access.get_identity(gm, U, "npc/mara", campaign_ref="campaign/a")["lines"][0]["key"] == "greeting"
    with failure("forbidden"):  # lecture seule
        access.set_identity_lines(gm, U, "npc/mara", LinesSubmit(), campaign_ref="campaign/a")


def test_a_mute_creature_type_has_a_cry_inherited_by_its_named_individuals(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    stat_block = {"base": {"ref": "rules:monster/goblin", "edition_id": "dnd5e-srd-5.2.1"}}
    access.create_entity(owner, EntityCreate(id="npc/grik", universe_id=U, type="npc", name={"en": "Grik"},
                                             data={"stat_block": stat_block}))
    # Le type « goblin » ne parle pas ici : le créateur le règle et demande un cri (ID-5, ID-10).
    created = access.update_identity(owner, U, "monster/goblin", IdentityPatch(expected_revision=0, speaks=False,
                                                                                relaunch=["cry"]))
    assert created["revision"] == 1 and created["speaks"] is False and created["kind"] == "monster"
    assert tasks(access, owner)[("creature_cry", "monster/goblin")]["state"] == "queued"
    with pytest.raises(ValueError):  # un cri garde sa source et sa licence
        IdentityProposal.model_validate({"facet": "cry", "candidates": [{"asset_ref": asset()}]})
    with pytest.raises(ValueError):  # une voix de référence garde sa transcription
        IdentityProposal.model_validate({"facet": "voice", "candidates": [{"asset_ref": asset()}]})
    proposed = access.propose_identity(agent, U, "monster/goblin", cry())
    assert access.task_material(agent, U, "creature_cry", "monster/goblin")["identity"]["cry"]["status"] == "proposed"
    access.confirm_identity(owner, U, "monster/goblin", IdentityConfirm(expected_revision=proposed["revision"], facet="cry",
                                                                        candidate_id="1"))
    grik = access.get_identity(owner, U, "npc/grik")
    assert grik["type_id"] == "monster/goblin" and grik["speaks"] is False and grik["revision"] == 0
    assert grik["effective"]["cry"]["from"] == "monster/goblin" and grik["effective"]["cry"]["license"]["license"] == "CC0-1.0"
    # Surcharge d'un individu nommé : son propre portrait l'emporte, le reste vient du type.
    revision = access.propose_identity(agent, U, "npc/grik", portraits(1))["revision"]
    grik = access.confirm_identity(owner, U, "npc/grik", IdentityConfirm(expected_revision=revision, facet="portrait",
                                                                         candidate_id="1"))
    assert grik["effective"]["portrait"]["from"] == "npc/grik" and grik["effective"]["cry"]["from"] == "monster/goblin"
    listed = {item["owner_id"]: item for item in access.list_identities(owner, U)["items"]}
    assert listed["monster/goblin"]["cry"] == "confirmed" and listed["monster/goblin"]["speaks"] is False
    assert listed["npc/grik"]["inherited"] == ["cry"] and listed["npc/mara"]["portrait"] == "none"
    with failure("validation_error"):
        access.get_identity(owner, U, "location/port")
    with failure("not_found"):
        access.get_identity(owner, U, "npc/nobody")


def test_signature_lines_follow_the_confirmed_voice(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    revision = access.propose_identity(agent, U, "npc/mara", voices())["revision"]
    voice = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="voice",
                                                                          candidate_id="1"))["voice"]["confirmed"]["asset_ref"]
    recorded = access.set_identity_lines(agent, U, "npc/mara", LinesSubmit.model_validate({"lines": [
        {"key": "farewell", "text": {"fr": "Adieu."}, "asset_ref": asset(), "voice_asset_ref": voice},
        {"key": "greeting", "text": {"fr": "Salut."}, "asset_ref": asset(), "voice_asset_ref": voice},
        {"key": "pipe-smoke", "text": {"fr": "Ce tabac…"}}]}))
    assert [(line["key"], line["status"]) for line in recorded["lines"]] == [
        ("greeting", "ready"), ("farewell", "ready"), ("pipe-smoke", "text_only")]
    with pytest.raises(ValueError):  # un audio enregistré nomme la voix utilisée
        LinesSubmit.model_validate({"lines": [{"key": "fear", "text": {"fr": "Non !"}, "asset_ref": asset()}]})
    # Le créateur corrige un texte : l'audio ne le dit plus, la réplique repart en enregistrement.
    corrected = access.set_identity_lines(owner, U, "npc/mara", LinesSubmit.model_validate({"lines": [
        {"key": "greeting", "text": {"fr": "Bien le bonjour."}}, {"key": "farewell", "text": {"fr": "Adieu."}}]}))
    lines = {line["key"]: line for line in corrected["lines"]}
    assert lines["greeting"]["status"] == "text_only" and lines["farewell"]["status"] == "ready"
    assert tasks(access, owner)[("npc_lines", "npc/mara")]["state"] == "queued"
    # Une autre voix confirmée : les répliques enregistrées avec l'ancienne sont périmées.
    revision = access.propose_identity(agent, U, "npc/mara", voices(1))["revision"]
    changed = access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="voice",
                                                                            candidate_id="3"))
    assert {line["key"]: line["status"] for line in changed["lines"]}["farewell"] == "stale"
    assert access.identity_media(owner, U, "npc/mara", "line", "farewell") == lines["farewell"]["asset_ref"]
    retired = access.set_identity_lines(agent, U, "npc/mara", LinesSubmit.model_validate({"retire": ["pipe-smoke"]}))
    assert [line["key"] for line in retired["lines"]] == ["greeting", "farewell"]


def test_identity_follows_the_markdown_archive_and_the_npc(setup, actors, tmp_path):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    revision = access.propose_identity(agent, U, "npc/mara", portraits())["revision"]
    access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="portrait", candidate_id="3"))
    access.propose_identity(agent, U, "npc/mara", voices())
    access.set_identity_lines(agent, U, "npc/mara", LinesSubmit.model_validate({"lines": [{"key": "greeting", "text": {"fr": "Salut."}}]}))
    access.update_identity(owner, U, "monster/goblin", IdentityPatch(expected_revision=0, speaks=False))
    before = access.get_identity(owner, U, "npc/mara")
    exported = access.export_archive(owner, U)
    records, unknown = read_zip(exported)
    paths = {record["path"] for record in records}
    assert not unknown and {"identities/npc/mara.md", "identities/monster/goblin.md"} <= paths

    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    report = restored.import_archive(owner, U, exported, dry_run=False)
    assert {(c["path"], c["change"]) for c in report["preparation_changes"] if c["kind"] == "identity"} == {
        ("identities/npc/mara.md", "created"), ("identities/monster/goblin.md", "created")}
    after = restored.get_identity(owner, U, "npc/mara")
    assert {key: after[key] for key in ("portrait", "voice", "lines", "revision")} == {
        key: before[key] for key in ("portrait", "voice", "lines", "revision")}
    assert sorted(records, key=lambda r: r["path"]) == sorted(read_zip(restored.export_archive(owner, U))[0], key=lambda r: r["path"])
    # Une archive plus ancienne n'écrase pas une identité modifiée depuis sans sa révision.
    access.update_identity(owner, U, "npc/mara", IdentityPatch(expected_revision=before["revision"],
                                                                  descriptions={"voice": "VOICE_DESCRIPTION: softer"}))
    newer = access.export_archive(owner, U)
    with failure("conflict"):
        restored.import_archive(owner, U, newer, dry_run=False)
    dry = restored.import_archive(owner, U, newer, dry_run=True)
    assert dry["required_revisions"]["identities/npc/mara.md"] == before["revision"]
    restored.import_archive(owner, U, newer, dry_run=False, expected_revisions=dry["required_revisions"])
    target.dispose()

    # Le PNJ supprimé emporte son identité et ses tâches.
    access.propose_identity(agent, U, "npc/brom", portraits(1))
    access.delete_entity(owner, U, "npc/brom", access.get_entity(owner, U, "npc/brom")["revision"])
    assert "identities/npc/brom.md" not in {r["path"] for r in read_zip(access.export_archive(owner, U))[0]}
    with failure("not_found"):
        access.get_identity(owner, U, "npc/brom")


def test_migration_14_adds_identities_and_the_new_task_kinds(tmp_path, actors):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'm.db'}"))
    migrate(engine, target_version=13)
    assert "codex_npc_identity" not in inspect(engine).get_table_names()
    assert migrate(engine) == 16 == current_version(engine) and migrate(engine) == 16
    assert "codex_npc_identity" in inspect(engine).get_table_names()
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors()
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "c"}))
    access.update_identity(owner, U, "monster/boar", IdentityPatch(expected_revision=0, speaks=False, relaunch=["cry", "portrait"]))
    assert access.universe_tasks(owner, U, kind="creature_cry")["items"][0]["target_type"] == "monster"
    engine.dispose()


@pytest.fixture
def studio(http):
    from tests.test_preparation_studio import FakeMedia
    client, token, access, membership, owner = http
    media = FakeMedia()
    client.app.state.prepared_media = media
    return client, token, access, owner, media


def test_rest_studio_flow_by_role_and_a_creator_imported_cry(studio, actors):
    client, token, access, owner, media = studio
    world(access, owner)
    agent = {"Authorization": "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})}
    proposal = portraits(2).model_dump(mode="json", exclude_none=True)
    media.files[proposal["candidates"][0]["asset_ref"]] = (b"\x89PNGfake", "image/png")
    proposed = client.post("/api/v1/universes/coast/identities/npc/mara/proposals", json=proposal, headers=agent)
    assert proposed.status_code == 200, proposed.text
    base = "/api/v1/universes/coast/identities/npc/mara"
    listened = client.get(base + "/media/portrait/1")
    assert listened.status_code == 200 and listened.content == b"\x89PNGfake" and listened.headers["cache-control"] == "no-store"
    assert client.get(base + "/media/portrait/confirmed").status_code == 404  # rien de confirmé
    confirmed = client.post(base + "/confirm", json={"expected_revision": proposed.json()["revision"], "facet": "portrait",
                                                    "candidate_id": "1"})
    assert confirmed.status_code == 200 and confirmed.json()["portrait"]["status"] == "confirmed"
    assert client.post(base + "/confirm", json={"expected_revision": 9, "facet": "portrait", "candidate_id": "1"},
                       headers=agent).status_code == 403
    access.reveal(owner, U, "npc/mara", "campaign/a", scope="presence")
    player_headers = {"Authorization": "Bearer " + token("user/player", campaigns={"campaign/a": "player"})}
    seen = client.get(base + "?campaign_ref=campaign/a", headers=player_headers)
    assert seen.status_code == 200 and seen.json() == {"owner_id": "npc/mara", "has_portrait": True}
    assert client.get(base + "/media/portrait/confirmed?campaign_ref=campaign/a", headers=player_headers).status_code == 200
    assert client.get(base + "/media/portrait/2?campaign_ref=campaign/a", headers=player_headers).status_code == 404
    assert client.get("/api/v1/universes/coast/identities?campaign_ref=campaign/a", headers=player_headers).status_code == 403
    assert client.post(base + "/upload?facet=portrait&campaign_ref=campaign/a", content=b"\x89PNG",
                       headers=player_headers | {"Content-Type": "image/png"}).status_code == 403
    assert not media.uploads  # refusé avant tout envoi à rpg-media

    # Le créateur importe un cri MP3 pour un type de créature muet, avec sa source et sa licence (ID-10).
    created = client.patch("/api/v1/universes/coast/identities/monster/boar", json={"expected_revision": 0, "speaks": False})
    assert created.status_code == 200 and created.json()["speaks"] is False
    uploaded = client.post("/api/v1/universes/coast/identities/monster/boar/upload?facet=cry&title=Grognement"
                           "&source=BigSoundBank&license=CC0-1.0&attribution=Joseph%20Sardin&url=https://bigsoundbank.com/x",
                           content=b"ID3fake-mp3", headers={"Content-Type": "audio/mpeg"})
    assert uploaded.status_code == 200, uploaded.text
    candidate = uploaded.json()["cry"]["candidates"][0]
    assert candidate["license"] == {"source": "BigSoundBank", "license": "CC0-1.0", "attribution": "Joseph Sardin",
                                    "url": "https://bigsoundbank.com/x"}
    assert media.uploads[0][1:3] == ("music", "audio/mpeg")
    assert client.post("/api/v1/universes/coast/identities/monster/boar/upload?facet=cry", content=b"x",
                       headers={"Content-Type": "image/png"}).status_code == 422
    done = client.post("/api/v1/universes/coast/identities/monster/boar/confirm",
                       json={"expected_revision": uploaded.json()["revision"], "facet": "cry", "candidate_id": "1"})
    assert done.status_code == 200 and done.json()["effective"]["cry"]["title"] == "Grognement"
    assert client.get("/api/v1/universes/coast/identities/monster/boar/media/cry/confirmed").content == b"ID3fake-mp3"
    listed = client.get("/api/v1/universes/coast/identities").json()
    assert {item["owner_id"]: item["cry"] for item in listed["items"]}["monster/boar"] == "confirmed"
    assert client.get("/api/v1/universes/coast/identities/location/port").status_code == 422


def test_mcp_tools_never_confirm_and_never_leak_to_a_player(http):
    from tests.test_mcp import call, rpc
    client, token, access, membership, owner = http
    world(access, owner)
    tools = {row["name"] for row in rpc(client, "tools/list")["tools"]}
    assert {"get_npc_identity", "list_npc_identities", "propose_npc_identity", "update_npc_identity", "set_npc_lines"} <= tools
    assert not any("confirm" in name for name in tools)  # ID-3 : la confirmation reste au créateur, dans le Studio
    client.headers["Authorization"] = "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})
    proposed = call(client, "propose_npc_identity", {"universe_id": U, "owner_id": "npc/mara",
                                                     "proposal": voices().model_dump(mode="json", exclude_none=True)})
    assert not proposed.get("isError"), proposed
    lines = call(client, "set_npc_lines", {"universe_id": U, "owner_id": "npc/mara",
                                           "submit": {"lines": [{"key": "greeting", "text": {"fr": "LINE_SECRET"}}]}})
    assert not lines.get("isError"), lines
    client.headers["Authorization"] = "Bearer " + token()
    relaunched = call(client, "update_npc_identity", {"universe_id": U, "owner_id": "npc/mara", "patch": {
        "expected_revision": lines["structuredContent"]["revision"], "relaunch": ["voice"]}})
    assert not relaunched.get("isError") and relaunched["structuredContent"]["voice"]["status"] == "proposed"
    access.reveal(owner, U, "npc/mara", "campaign/a", scope="presence")
    preview = call(client, "get_npc_identity", {"universe_id": U, "owner_id": "npc/mara", "campaign_ref": "campaign/a",
                                                "view": "player"})
    assert preview["structuredContent"] == {"owner_id": "npc/mara", "has_portrait": False} and not leaks(preview)
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    seen = call(client, "get_npc_identity", {"universe_id": U, "owner_id": "npc/mara", "campaign_ref": "campaign/a"})
    assert not leaks(seen) and seen["structuredContent"]["has_portrait"] is False


def test_a_player_of_a_campaign_with_its_own_universe_version_sees_the_revealed_portrait(setup, actors):
    """Mémoire de campagne : la campagne joue sur sa version de l'univers, où sont faites les révélations."""
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    revision = access.propose_identity(agent, U, "npc/mara", portraits(1))["revision"]
    access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="portrait", candidate_id="1"))
    access.link_campaign(owner, U, "campaign/b", version_from="base")
    pl = player(actors, "b")
    with failure("not_found"):
        access.get_identity(pl, U, "npc/mara", campaign_ref="campaign/b")
    access.reveal(owner, U, "npc/mara", "campaign/b", scope="presence")
    assert access.get_identity(pl, U, "npc/mara", campaign_ref="campaign/b") == {"owner_id": "npc/mara", "has_portrait": True}
    assert access.identity_media(pl, U, "npc/mara", "portrait", "confirmed", campaign_ref="campaign/b").startswith("media:asset/")
    # Le créateur, dans le Studio de cette campagne, lit toujours l'identité de l'univers de base.
    assert access.get_identity(owner, U, "npc/mara", campaign_ref="campaign/b")["portrait"]["status"] == "confirmed"


def test_an_archive_never_confirms_without_a_human_and_rejects_forged_candidates(setup, actors, tmp_path):
    import io
    import zipfile
    import yaml
    from rpg_codex.domain.archive import markdown, parse_markdown
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    revision = access.propose_identity(agent, U, "npc/mara", voices())["revision"]
    access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="voice", candidate_id="2"))
    exported = access.export_archive(owner, U)
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'gateway.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    assert restored.import_archive(owner, U, exported, dry_run=False)["preparation_changes"]
    assert access.import_archive(actors(universe=U), U, exported, dry_run=True)["dry_run"]  # rien de confirmé ne change
    # Le créateur change de voix ; l'ancienne archive, importée par la passerelle Claude (jeton limité à l'univers) ou par
    # un service délégué en écriture, ne peut pas remettre l'ancien choix confirmé.
    revision = access.propose_identity(agent, U, "npc/mara", voices(1))["revision"]
    access.confirm_identity(owner, U, "npc/mara", IdentityConfirm(expected_revision=revision, facet="voice", candidate_id="3"))
    with failure("forbidden"):
        access.import_archive(actors(universe=U), U, exported, dry_run=True)
    access.grant_service(owner, U, "service/gm-agents", "campaign/a", ["read", "write"])
    with failure("forbidden"):
        access.import_archive(actors("service/gm-agents", campaigns={"campaign/a": "gm"}), U, exported, dry_run=True,
                              campaign_ref="campaign/a")
    assert access.import_archive(owner, U, exported, dry_run=True)["required_revisions"]["identities/npc/mara.md"]

    def forged(change):
        source = zipfile.ZipFile(io.BytesIO(exported))
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name in source.namelist():
                content = source.read(name)
                if name == "identities/npc/mara.md":
                    header = parse_markdown(content)
                    change(header["resource"]["voice"])
                    content = markdown("identity", header["resource"]).encode()
                archive.writestr(name, content)
        return output.getvalue()

    def integer_id(voice):
        voice["confirmed"]["id"] = 2

    def beyond_serial(voice):
        voice["serial"] = 1

    def duplicate(voice):
        voice["candidates"] = [voice["confirmed"], voice["confirmed"]]
    for change in (integer_id, beyond_serial, duplicate):
        with failure("validation_error"):
            access.import_archive(owner, U, forged(change), dry_run=True)
    target.dispose()
    assert yaml  # noqa: F401 - parse_markdown s'appuie sur PyYAML


def test_an_npc_speaking_with_its_creature_type_voice_follows_that_voice(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    access.create_entity(owner, EntityCreate(id="npc/grik", universe_id=U, type="npc", name={"en": "Grik"},
                                             data={"stat_block": {"base": {"ref": "rules:monster/goblin",
                                                                           "edition_id": "dnd5e-srd-5.2.1"}}}))
    revision = access.propose_identity(agent, U, "monster/goblin", voices())["revision"]
    voice = access.confirm_identity(owner, U, "monster/goblin", IdentityConfirm(expected_revision=revision, facet="voice",
                                                                                candidate_id="1"))["voice"]["confirmed"]["asset_ref"]
    queued = {(row["kind"], row["target_id"]) for row in access.universe_tasks(owner, U, kind="npc_lines")["items"]
              if row["state"] == "queued"}
    assert ("npc_lines", "npc/grik") in queued  # le PNJ qui parle avec la voix du type a ses répliques à enregistrer
    lines = access.set_identity_lines(agent, U, "npc/grik", LinesSubmit.model_validate({"lines": [
        {"key": "threat", "text": {"fr": "Grik pas content !"}, "asset_ref": asset(), "voice_asset_ref": voice}]}))
    assert lines["lines"][0]["status"] == "ready" and lines["effective"]["voice"]["from"] == "monster/goblin"
    revision = access.propose_identity(agent, U, "monster/goblin", voices(1))["revision"]
    access.confirm_identity(owner, U, "monster/goblin", IdentityConfirm(expected_revision=revision, facet="voice",
                                                                         candidate_id="3"))
    assert access.get_identity(owner, U, "npc/grik")["lines"][0]["status"] == "stale"
