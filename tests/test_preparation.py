"""Préparation du scénario en amont, lot 0 (CDC v1.0, §13) : modèle des éléments préparés, file de préparation,
« corrigé à la main » jamais regénéré (PS-6), marquage « improvisé » (PS-13), suivi d'usage par scénario et archive (PS-8).

L'agent qui rédige les éléments est testé dans rpg-gm-agents (tests/test_preparation.py) ; ici, l'agent est simulé par
des appels directs avec un jeton de service `codex:prepare`.
"""
import hashlib

import pytest
from sqlmodel import Session

from rpg_codex.config import Settings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.archive import read_zip
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.models import PreparedElement
from rpg_codex.domain.preparation import (ImprovisationMark, ImprovisedElementCreate, PreparationSubmit, PreparedCorrection,
                                         PreparedRegenerate, UsageRecord, element_id)
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.schemas import EntityPatch, UniverseCreate, UniversePatch
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_mcp import call, rpc
from tests.test_rest import http  # noqa: F401
from tests.test_scenarios import hierarchy, story_entity

U = "universe/coast"


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()


def world(access, owner):
    """Scénario `scenario/light` : scène `scene/dock` au port, avec Mara ; Brom n'est pas dans la scène."""
    hierarchy(access, owner)
    access.create_entity(owner, visible("port", body={"en": "A foggy harbor"}))
    access.create_entity(owner, visible("mara", type="npc", body={"en": "A wary guide"}))
    access.create_entity(owner, visible("brom", type="npc", body={"en": "A smith far away"}))
    scene = access.get_entity(owner, U, "scene/dock")
    access.update_entity(owner, U, "scene/dock", EntityPatch(expected_revision=scene["revision"], body={"en": "The ferry docks."},
                         data={"act_id": "act/arrival", "position": 0, "location_id": "location/port", "npc_ids": ["npc/mara"]}))


def preparer(actors, scopes=("codex:prepare",)):
    return actors("service/gm-agents", scopes=list(scopes), campaigns={})


def queue(access, agent):
    return {item["owner_id"]: item for item in access.preparation_queue(agent, limit=200)["items"] if item["universe_id"] == U}


def submit(revision, *elements, retire=(), themes=None):
    return PreparationSubmit.model_validate({"request_revision": revision, "generator": {"agent": "preparer", "model": "fake"},
                                             "elements": list(elements), "retire": list(retire), "sensitive_themes": themes})


def element(kind, key, text, source, **extra):
    return {"kind": kind, "key": key, "text": {"fr": text} if text else None, "source_hash": h(source), **extra}


def five(scene_text="v1"):
    """Les cinq types d'éléments d'une scène (§13 : « une scène enregistrée produit ses cinq éléments »)."""
    return [element("narration", "main", "Le bac accoste.", "narration" + scene_text),
            element("image", "main", None, "image" + scene_text, data={"prompt": "foggy harbor, ferry"}, status="in_progress"),
            element("music", "main", None, "music" + scene_text, data={"mood": "brume", "query": "harbor fog"},
                    status="in_progress"),
            element("npc_line", "npc/mara#1", "Restez près de moi.", "mara" + scene_text, npc_id="npc/mara"),
            element("waiting_text", "1", "La brume s'épaissit…", "wait" + scene_text)]


def test_saving_a_scene_queues_it_and_its_dependencies_requeue_only_the_scenes_that_use_them(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    assert {"universe/coast"} <= set(queue(access, agent))  # créer l'univers demande son stock de textes d'attente
    world(access, owner)
    pending = queue(access, agent)
    assert pending["scene/dock"]["reason"] == "saved"
    revision = pending["scene/dock"]["revision"]
    access.store_prepared_elements(agent, U, "scene/dock", submit(revision, *five()))
    assert "scene/dock" not in queue(access, agent)
    # Un PNJ présent modifié : la scène qui l'utilise revient dans la file ; un PNJ absent de la scène : rien.
    access.update_entity(owner, U, "npc/brom", EntityPatch(expected_revision=1, body={"en": "Changed"}))
    assert "scene/dock" not in queue(access, agent)
    access.update_entity(owner, U, "npc/mara", EntityPatch(expected_revision=1, body={"en": "A frightened guide"}))
    assert queue(access, agent)["scene/dock"]["reason"] == "dependency"
    access.update_entity(owner, U, "location/port", EntityPatch(expected_revision=1, body={"en": "A burning harbor"}))
    assert queue(access, agent)["scene/dock"]["revision"] == revision + 2
    # Une demande arrivée pendant la préparation reste en file : l'agent n'acquitte que la révision qu'il a lue.
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(revision + 1))
    assert report["pending"] and queue(access, agent)["scene/dock"]["revision"] == revision + 2


def test_agent_material_elements_and_a_hand_correction_is_never_regenerated(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    material = access.preparation_material(agent, U, "scene/dock")
    assert material["scene"]["body"]["en"] == "The ferry docks." and material["location"]["id"] == "location/port"
    assert [npc["id"] for npc in material["npcs"]] == ["npc/mara"] and material["scenario"]["id"] == "scenario/light"
    assert material["elements"] == [] and material["request_revision"] >= 1
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(material["request_revision"], *five()))
    assert len(report["written"]) == 5 and not report["skipped_corrected"]
    elements = {e["kind"]: e for e in access.list_prepared_elements(owner, U, owner_id="scene/dock")["items"]}
    assert set(elements) == {"narration", "image", "music", "npc_line", "waiting_text"}
    narration = elements["narration"]
    assert narration["id"] == element_id("scene/dock", "narration", "main") and narration["status"] == "ready"
    assert narration["generator"] == {"agent": "preparer", "model": "fake"} and narration["author_sub"] == "service/gm-agents"
    assert elements["image"]["status"] == "in_progress"  # le fichier viendra de rpg-media (lot 2) ; rien n'est bloqué
    # Même entrée, même contenu : rien n'est réécrit.
    again = access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    assert len(again["unchanged"]) == 5 and not again["written"]

    corrected = access.correct_prepared_element(owner, U, narration["id"], PreparedCorrection(
        expected_revision=narration["revision"], text={"fr": "Le bac accoste dans un silence de mort."}))
    assert corrected["corrected"] and corrected["origin"] == "creator" and corrected["author_sub"] == owner.sub
    # L'agent repasse avec une nouvelle entrée : la narration corrigée n'est ni réécrite ni retirée (PS-6).
    with pytest.raises(ValueError):  # une même clé ne peut être écrite et retirée dans le même envoi
        submit(0, *five("v2"), retire=[{"kind": "narration", "key": "main"}])
    rewritten = access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five("v2")))
    assert rewritten["skipped_corrected"] == [narration["id"]] and len(rewritten["written"]) == 4
    retired = access.store_prepared_elements(agent, U, "scene/dock", submit(0, retire=[{"kind": "narration", "key": "main"},
                                                                                     {"kind": "waiting_text", "key": "1"}]))
    assert retired["skipped_corrected"] == [narration["id"]] and retired["retired"] == [element_id("scene/dock", "waiting_text", "1")]
    kept = access.get_prepared_element(owner, U, narration["id"])
    assert kept["text"] == {"fr": "Le bac accoste dans un silence de mort."} and kept["corrected"]
    assert access.list_prepared_elements(owner, U, status="corrected")["total"] == 1

    # Seul le créateur peut demander explicitement la regénération ; l'élément revient alors dans le plan de l'agent.
    regen = access.regenerate_prepared_element(owner, U, narration["id"], PreparedRegenerate(expected_revision=kept["revision"]))
    assert not regen["corrected"] and regen["status"] == "in_progress" and regen["source_hash"] is None
    assert queue(access, agent)["scene/dock"]["reason"] == "regenerate"
    after = access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five("v3")))
    assert narration["id"] in after["written"]
    assert access.get_prepared_element(owner, U, narration["id"])["text"] == {"fr": "Le bac accoste."}
    with failure("conflict"):
        access.correct_prepared_element(owner, U, narration["id"], PreparedCorrection(expected_revision=1, text={"fr": "x"}))


def test_only_the_preparation_service_prepares_and_players_never_see_prepared_content(setup, actors):
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    with failure("forbidden"):  # un humain corrige, il ne « prépare » pas
        access.preparation_queue(actors(scopes=["codex:read", "codex:write", "codex:prepare"]))
    with failure("forbidden"):  # scope codex:prepare exigé
        access.preparation_material(preparer(actors, ("codex:read",)), U, "scene/dock")
    with failure("not_found"):
        access.preparation_material(agent, U, "npc/mara")  # rattachement : une scène ou l'univers
    with failure("validation_error"):  # le stock de l'univers ne contient que des textes d'attente
        access.store_prepared_elements(agent, U, U, submit(0, five()[0]))
    pl = player(actors)
    with failure("forbidden"):
        access.list_prepared_elements(pl, U, campaign_ref="campaign/a")
    with failure("forbidden"):
        access.preparation_progress(pl, U, campaign_ref="campaign/a")
    with failure("forbidden"):  # projection joueur demandée par un service MJ : jamais de contenu préparé
        access.as_player_view().list_prepared_elements(owner, U)
    # Le MJ IA (service délégué en lecture sur la campagne) lit le contenu préparé de la scène.
    access.grant_service(owner, U, "service/gm-agents", "campaign/a", ["read"])
    gm_agents = actors("service/gm-agents", campaigns={"campaign/a": "gm"}, scopes=["codex:read"])
    assert access.list_prepared_elements(gm_agents, U, campaign_ref="campaign/a", owner_id="scene/dock")["total"] == 5
    with failure("forbidden"):  # lecture seule : pas de correction
        access.correct_prepared_element(gm_agents, U, element_id("scene/dock", "narration", "main"),
                                        PreparedCorrection(expected_revision=1, text={"fr": "x"}))


def test_progress_by_scene_for_the_studio(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    access.create_entity(owner, story_entity("scene", "tower", {"act_id": "act/arrival", "position": 1}))
    progress = access.preparation_progress(owner, U, scenario_id="scenario/light")
    assert [(s["owner_id"], s["state"]) for s in progress["scenes"]] == [("scene/dock", "todo"), ("scene/tower", "todo")]
    access.store_prepared_elements(agent, U, "scene/dock", submit(queue(access, agent)["scene/dock"]["revision"], *five()))
    assert access.preparation_progress(owner, U)["scenes"][0]["state"] == "in_progress"  # image et musique attendent leur fichier
    ready = [{**e, "status": "ready"} for e in five()]
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *ready))
    dock = access.preparation_progress(owner, U)["scenes"][0]
    assert dock["state"] == "ready" and dock["counts"] == {"image": 1, "music": 1, "narration": 1, "npc_line": 1, "waiting_text": 1}
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, {**ready[1], "status": "error", "error_code": "media_failed"}))
    assert access.preparation_progress(owner, U)["scenes"][0]["state"] == "review"
    with failure("not_found"):
        access.preparation_progress(owner, U, scenario_id="scene/dock")


def test_improvisation_is_reintegrated_marked_and_filterable(setup, actors):
    access, _, owner = setup
    world(access, owner)
    # Un PNJ inventé en partie par le MJ IA : créé dans l'univers puis marqué « improvisé » avec sa session d'origine.
    access.create_entity(owner, visible("ferryman", type="npc", body={"en": "Invented live"}), campaign_ref="campaign/a")
    mark = access.mark_improvised(owner, U, ImprovisationMark(resource_id="npc/ferryman", session_ref="session/s1", author_kind="ai_gm"),
                                  campaign_ref="campaign/a")
    assert mark["session_ref"] == "session/s1" and mark["author_kind"] == "ai_gm" and mark["campaign_ref"] == "campaign/a"
    again = access.mark_improvised(owner, U, ImprovisationMark(resource_id="npc/ferryman", session_ref="session/s2", author_kind="human_gm"),
                                   campaign_ref="campaign/a")
    assert again["session_ref"] == "session/s1"  # la première session fait foi
    assert [e["id"] for e in access.list_entities(owner, U, improvised=True)["items"]] == ["npc/ferryman"]
    assert "npc/ferryman" not in [e["id"] for e in access.list_entities(owner, U, improvised=False, limit=200)["items"]]
    with failure("forbidden"):
        access.list_entities(player(actors), U, campaign_ref="campaign/a", improvised=True)
    with failure("validation_error"):  # une improvisation vient toujours d'une partie
        access.mark_improvised(owner, U, ImprovisationMark(resource_id="npc/mara", session_ref="s", author_kind="ai_gm"))
    line = access.add_improvised_element(owner, U, ImprovisedElementCreate(owner_id="scene/dock", kind="npc_line", npc_id="npc/ferryman",
        text={"fr": "On ne traverse pas sans payer."}, session_ref="session/s1", author_kind="ai_gm"), campaign_ref="campaign/a")
    assert line["improvised"] and line["origin"] == "improvised" and line["key"].startswith("live-")
    assert access.list_prepared_elements(owner, U, improvised=True)["total"] == 1
    # L'agent de préparation ne retire pas un élément improvisé ; il n'entre pas dans l'avancement de préparation.
    agent = preparer(actors)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, retire=[{"kind": "npc_line", "key": line["key"]}]))
    assert access.get_prepared_element(owner, U, line["id"])["improvised"]
    assert access.preparation_progress(owner, U)["scenes"][0]["state"] == "todo"
    with failure("conflict"):
        access.regenerate_prepared_element(owner, U, line["id"], PreparedRegenerate(expected_revision=1))
    assert access.list_improvisations(owner, U, session_ref="session/s1")["total"] == 1
    access.unmark_improvised(owner, U, "npc/ferryman")
    assert access.list_entities(owner, U, improvised=True)["total"] == 0


def test_usage_by_scenario_lists_unused_universe_elements(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    narration = element_id("scene/dock", "narration", "main")
    usage = access.record_usage(owner, U, UsageRecord(scenario_id="scenario/light", resource_ids=["scene/dock", "npc/mara", narration]),
                                campaign_ref="campaign/a")
    assert {u["resource_id"] for u in usage["used"]} == {"scene/dock", "npc/mara", narration}
    access.record_usage(owner, U, UsageRecord(scenario_id="scenario/light", resource_ids=["npc/mara"]), campaign_ref="campaign/a")
    usage = access.scenario_usage(owner, U, "scenario/light", campaign_ref="campaign/a", lang="fr")
    assert next(u for u in usage["used"] if u["resource_id"] == "npc/mara")["uses"] == 2
    assert [n["id"] for n in usage["unused"]["npc"]] == ["npc/brom"] and usage["unused"]["scene"] == []
    assert usage["unused"]["location"] == [{"id": "location/port", "name": "Public name", "in_scenario": True, "improvised": False}]
    assert narration not in usage["unused_prepared"] and len(usage["unused_prepared"]) == 4
    # Une autre campagne qui joue le même scénario a son propre suivi.
    other = access.scenario_usage(owner, U, "scenario/light", campaign_ref="campaign/b")
    assert other["used"] == [] and len(other["unused"]["npc"]) == 2
    with failure("not_found"):
        access.record_usage(owner, U, UsageRecord(scenario_id="scenario/light", resource_ids=["npc/ghost"]), campaign_ref="campaign/a")
    with failure("forbidden"):
        access.scenario_usage(player(actors), U, "scenario/light", campaign_ref="campaign/a")


def test_improvisation_and_usage_of_a_campaign_with_its_version(setup, actors):
    """Lot 6 : la table improvise dans la version de la campagne (MC-12) ; marque, suivi d'usage et suggestions la suivent,
    les éléments préparés restent ceux de l'univers de base."""
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    access.unlink_campaign(owner, U, "campaign/b")
    access.link_campaign(owner, U, "campaign/b", version_from="base")
    access.grant_service(owner, U, "service/table", "campaign/b", ["read", "write"])
    table = actors("service/table", campaigns={"campaign/b": "gm"}, scopes=["codex:read", "codex:write"])
    access.create_entity(table, visible("ferryman", type="npc", body={"fr": "Inventé en partie"}), campaign_ref="campaign/b")
    mark = access.mark_improvised(table, U, ImprovisationMark(resource_id="npc/ferryman", session_ref="session/s1",
                                                              author_kind="human_gm"), campaign_ref="campaign/b")
    assert mark["resource_id"] == "npc/ferryman" and mark["campaign_ref"] == "campaign/b"
    # Le Studio de la campagne le montre « improvisé » ; la base n'a rien reçu.
    assert [e["id"] for e in access.list_entities(owner, U, campaign_ref="campaign/b", improvised=True)["items"]] == ["npc/ferryman"]
    assert access.list_improvisations(owner, U, campaign_ref="campaign/b")["items"][0]["resource_id"] == "npc/ferryman"
    assert access.list_entities(owner, U, improvised=True)["total"] == 0
    narration = element_id("scene/dock", "narration", "main")
    usage = access.record_usage(table, U, UsageRecord(scenario_id="scenario/light", resource_ids=["scene/dock", narration]),
                                campaign_ref="campaign/b")
    assert {u["resource_id"] for u in usage["used"]} == {"scene/dock", narration} and usage["universe_id"] == U
    usage = access.scenario_usage(table, U, "scenario/light", campaign_ref="campaign/b", lang="fr")
    assert {"id": "npc/ferryman", "name": "Public name", "in_scenario": False, "improvised": True} in usage["unused"]["npc"]
    assert narration not in usage["unused_prepared"] and len(usage["unused_prepared"]) == 4
    access.unmark_improvised(owner, U, "npc/ferryman", campaign_ref="campaign/b")
    assert access.list_entities(owner, U, campaign_ref="campaign/b", improvised=True)["total"] == 0
    # Une réplique ajoutée en direct reste dans la campagne : ni la base ni une autre campagne ne la voient.
    line = access.add_improvised_element(table, U, ImprovisedElementCreate(owner_id="scene/dock", kind="npc_line",
        npc_id="npc/mara", text={"fr": "Pas un pas de plus."}, session_ref="session/s1", author_kind="human_gm"),
        campaign_ref="campaign/b")
    assert line["universe_id"] == U and line["owner_id"] == "scene/dock"
    used = access.record_usage(table, U, UsageRecord(scenario_id="scenario/light", resource_ids=[line["id"], "npc/mara"]),
                               campaign_ref="campaign/b")
    assert {line["id"], "npc/mara"} <= {u["resource_id"] for u in used["used"]}
    mine = access.list_prepared_elements(table, U, campaign_ref="campaign/b", owner_id="scene/dock", status="ready")
    assert line["id"] in [e["id"] for e in mine["items"]] and len(mine["items"]) == 4  # 3 prêts de la base + la réplique
    assert access.get_prepared_element(table, U, line["id"], campaign_ref="campaign/b")["text"] == {"fr": "Pas un pas de plus."}
    assert line["id"] not in [e["id"] for e in access.list_prepared_elements(owner, U, owner_id="scene/dock")["items"]]
    assert line["id"] not in [e["id"] for e in access.list_prepared_elements(owner, U, campaign_ref="campaign/a")["items"]]
    # Dans une scène improvisée (qui n'existe que dans la version), et dans le stock de l'univers.
    access.create_entity(table, visible("cove", type="scene", body={"fr": "Une crique"},
                         data={"act_id": "act/arrival", "position": 1}), campaign_ref="campaign/b")
    assert access.add_improvised_element(table, U, ImprovisedElementCreate(owner_id="scene/cove", kind="narration",
        text={"fr": "La marée monte."}, session_ref="session/s1", author_kind="ai_gm"), campaign_ref="campaign/b")["owner_id"] == "scene/cove"
    stock = access.add_improvised_element(table, U, ImprovisedElementCreate(owner_id=U, kind="waiting_text",
        text={"fr": "Le vent siffle."}, session_ref="session/s1", author_kind="ai_gm"), campaign_ref="campaign/b")
    assert stock["owner_id"] == U


def test_deleting_a_scene_removes_its_prepared_elements_and_request(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    access.create_entity(owner, story_entity("scenario", "light"))
    access.create_entity(owner, story_entity("act", "arrival", {"scenario_id": "scenario/light", "position": 0}))
    access.create_entity(owner, story_entity("scene", "gone", {"act_id": "act/arrival", "position": 0}))
    access.store_prepared_elements(agent, U, "scene/gone", submit(0, five()[0]))
    scene = access.get_entity(owner, U, "scene/gone")
    access.delete_entity(owner, U, "scene/gone", scene["revision"])
    assert access.list_prepared_elements(owner, U)["total"] == 0 and "scene/gone" not in queue(access, agent)


def test_prepared_elements_and_improvisations_follow_the_universe_archive(setup, actors, tmp_path):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    bank = element("music", "main", None, "bank", data={"query": "harbor"}, origin="sound_bank",
                   license={"source": "freesound:123", "license": "CC-BY 4.0", "attribution": "Jane Doe"})
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *[e for e in five() if e["kind"] != "music"], bank))
    access.store_prepared_elements(agent, U, U, submit(0, element("waiting_text", "1", "Le vent tourne.", "stock")))
    narration = element_id("scene/dock", "narration", "main")
    access.correct_prepared_element(owner, U, narration, PreparedCorrection(expected_revision=1, text={"fr": "Corrigé."}))
    access.create_entity(owner, visible("ferryman", type="npc"), campaign_ref="campaign/a")
    access.mark_improvised(owner, U, ImprovisationMark(resource_id="npc/ferryman", session_ref="session/s1", author_kind="human_gm"),
                           campaign_ref="campaign/a")
    exported = access.export_archive(owner, U)
    records, unknown = read_zip(exported)
    paths = {record["path"] for record in records}
    assert not unknown and "improvisations/npc/ferryman.md" in paths
    assert "prepared/" + narration.split("/", 1)[1] + ".md" in paths and sum(p.startswith("prepared/") for p in paths) == 6

    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    report = restored.import_archive(owner, U, exported, dry_run=False)
    assert {c["change"] for c in report["preparation_changes"]} == {"created"} and len(report["preparation_changes"]) == 7
    kept = restored.get_prepared_element(owner, U, narration)
    assert kept["corrected"] and kept["text"] == {"fr": "Corrigé."}  # la correction suit l'univers
    assert sorted(records, key=lambda r: r["path"]) == sorted(read_zip(restored.export_archive(owner, U))[0], key=lambda r: r["path"])
    with Session(target) as session:
        music = session.get(PreparedElement, (element_id("scene/dock", "music", "main"), U))
        assert music.origin == "sound_bank" and music.license["license"] == "CC-BY 4.0"  # source et licence conservées
    # Après import, la scène revient dans la file mais l'agent ne touchera pas l'élément corrigé.
    assert restored.store_prepared_elements(agent, U, "scene/dock", submit(0, *five("v9")))["skipped_corrected"] == [narration]
    target.dispose()


def test_act_scenario_and_universe_edits_requeue_the_scenes_that_read_them(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    for owner_id, item in queue(access, agent).items():
        access.store_prepared_elements(agent, U, owner_id, submit(item["revision"]))
    assert queue(access, agent) == {}
    act = access.get_entity(owner, U, "act/arrival")
    access.update_entity(owner, U, "act/arrival", EntityPatch(expected_revision=act["revision"], body={"en": "Night falls."}))
    assert queue(access, agent)["scene/dock"]["reason"] == "dependency"
    access.store_prepared_elements(agent, U, "scene/dock", submit(queue(access, agent)["scene/dock"]["revision"]))
    scenario = access.get_entity(owner, U, "scenario/light")
    access.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=scenario["revision"], body={"en": "Darker."}))
    assert set(queue(access, agent)) == {"scene/dock"}
    access.store_prepared_elements(agent, U, "scene/dock", submit(queue(access, agent)["scene/dock"]["revision"]))
    universe = access.get_universe(owner, U)
    access.update_universe(owner, U, UniversePatch(expected_revision=universe["revision"], description={"en": "Stormy coast"}))
    assert set(queue(access, agent)) == {U, "scene/dock"}  # le stock et toutes les scènes ; l'agent compare ses empreintes


def test_campaign_versions_are_never_prepared_and_unlinking_still_works(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    for owner_id, item in queue(access, agent).items():
        access.store_prepared_elements(agent, U, owner_id, submit(item["revision"], *(five() if owner_id == "scene/dock" else ())))
    access.record_usage(owner, U, UsageRecord(scenario_id="scenario/light", resource_ids=["npc/mara"]), campaign_ref="campaign/b")
    access.unlink_campaign(owner, U, "campaign/b")
    access.link_campaign(owner, U, "campaign/b", version_from="base")
    # usage de la campagne dissociée : supprimé avec le rattachement
    assert access.scenario_usage(owner, U, "scenario/light", campaign_ref="campaign/b")["used"] == []
    scene = access.get_entity(owner, U, "scene/dock", campaign_ref="campaign/b")
    access.update_entity(owner, U, "scene/dock", EntityPatch(expected_revision=scene["revision"], body={"en": "Only here."}),
                         campaign_ref="campaign/b")
    assert {item["universe_id"] for item in access.preparation_queue(agent, limit=200)["items"]} <= {U, "universe/island"}  # aucune version
    assert queue(access, agent) == {}
    access.unlink_campaign(owner, U, "campaign/b")  # ne bute plus sur des lignes de préparation de la version
    # une remontée vers la base est préparée comme un enregistrement au Studio
    access.link_campaign(owner, U, "campaign/b", version_from="base")
    scene = access.get_entity(owner, U, "scene/dock", campaign_ref="campaign/b")
    access.update_entity(owner, U, "scene/dock", EntityPatch(expected_revision=scene["revision"], body={"en": "Promoted."}),
                         campaign_ref="campaign/b")
    access.promote(owner, U, campaign_ref="campaign/b", resource_ids=["scene/dock"])
    assert queue(access, agent)["scene/dock"]["reason"] == "saved"


def test_import_never_overwrites_a_correction_without_its_revision(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    exported = access.export_archive(owner, U)
    narration = element_id("scene/dock", "narration", "main")
    access.correct_prepared_element(owner, U, narration, PreparedCorrection(expected_revision=1, text={"fr": "Ma version."}))
    report = access.import_archive(owner, U, exported, dry_run=True)
    assert report["required_revisions"][narration] == 2
    with pytest.raises(DomainError) as refused:
        access.import_archive(owner, U, exported, dry_run=False, expected_revisions={
            key: value for key, value in report["required_revisions"].items() if key != narration})
    assert refused.value.code == "conflict"
    assert access.get_prepared_element(owner, U, narration)["text"] == {"fr": "Ma version."}
    access.import_archive(owner, U, exported, dry_run=False, expected_revisions=report["required_revisions"])
    assert not access.get_prepared_element(owner, U, narration)["corrected"]  # restauration demandée explicitement


def test_schema_10_refuses_preparation_and_migration_11_queues_existing_scenes(tmp_path, actors):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'old.db'}"))
    migrate(engine, target_version=10)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner, agent = actors(), preparer(actors)
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "coast"}))
    access.link_campaign(owner, U, "campaign/a")
    world(access, owner)
    for call_ in (lambda: access.preparation_queue(agent), lambda: access.list_prepared_elements(owner, U),
                  lambda: access.preparation_progress(owner, U)):
        with pytest.raises(DomainError) as refused:
            call_()
        assert refused.value.code == "schema_not_initialized"
    assert migrate(engine) == 16
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    assert {owner_id: item["reason"] for owner_id, item in queue(access, agent).items()} == {U: "migration", "scene/dock": "migration"}
    engine.dispose()


def test_rest_and_mcp_surfaces(http):
    client, token, access, membership, owner = http
    world(access, owner)
    agent_headers = {"Authorization": "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})}
    queued = client.get("/api/v1/preparation/queue?limit=200", headers=agent_headers)
    assert queued.status_code == 200, queued.text
    assert "scene/dock" in {item["owner_id"] for item in queued.json()["items"]}
    assert client.get("/api/v1/preparation/queue").status_code == 403  # jeton utilisateur sans codex:prepare
    material = client.get("/api/v1/universes/coast/preparation/material?owner_id=scene/dock", headers=agent_headers).json()
    stored = client.post("/api/v1/universes/coast/preparation/elements?owner_id=scene/dock", headers=agent_headers,
                         json={"request_revision": material["request_revision"], "elements": five()})
    assert stored.status_code == 200, stored.text
    listed = client.get("/api/v1/universes/coast/prepared?owner_id=scene/dock&kind=narration").json()
    assert listed["total"] == 1
    slug = listed["items"][0]["id"].split("/", 1)[1]
    patched = client.patch(f"/api/v1/universes/coast/prepared/{slug}", json={"expected_revision": 1, "text": {"fr": "À la main."}})
    assert patched.status_code == 200 and patched.json()["corrected"]
    assert client.get("/api/v1/universes/coast/prepared?status=corrected").json()["total"] == 1
    regen = client.post(f"/api/v1/universes/coast/prepared/{slug}/regenerate", json={"expected_revision": 2})
    assert regen.status_code == 200 and not regen.json()["corrected"]
    progress = client.get("/api/v1/universes/coast/preparation/progress?scenario_id=scenario/light")
    assert progress.status_code == 200 and progress.json()["scenes"][0]["owner_id"] == "scene/dock"
    assert client.get("/api/v1/universes/coast/entities?improvised=maybe").status_code == 422
    mark = client.post("/api/v1/universes/coast/improvisations?campaign_ref=campaign/a",
                       json={"resource_id": "npc/mara", "session_ref": "session/s1", "author_kind": "human_gm"})
    assert mark.status_code == 201, mark.text
    assert client.get("/api/v1/universes/coast/entities?improvised=true").json()["total"] == 1
    usage = client.post("/api/v1/universes/coast/scenario-usage?campaign_ref=campaign/a",
                        json={"scenario_id": "scenario/light", "resource_ids": ["npc/mara"]})
    assert usage.status_code == 200 and usage.json()["used"][0]["resource_id"] == "npc/mara"
    assert client.delete("/api/v1/universes/coast/improvisations/npc/mara").status_code == 204

    tools = {row["name"] for row in rpc(client, "tools/list")["tools"]}
    assert {"get_preparation_queue", "get_preparation_material", "store_prepared_elements", "list_prepared_elements",
            "get_preparation_progress", "add_improvised_element", "mark_improvised", "record_usage", "get_scenario_usage"} <= tools
    client.headers["Authorization"] = agent_headers["Authorization"]
    result = call(client, "store_prepared_elements", {"universe_id": U, "owner_id": "scene/dock",
                                                      "submit": {"request_revision": 0, "elements": five("v2")}})
    assert not result.get("isError"), result
    assert result["structuredContent"]["skipped_corrected"] == [] and len(result["structuredContent"]["written"]) == 5
    queue_result = call(client, "get_preparation_queue", {})
    assert not queue_result.get("isError") and "items" in queue_result["structuredContent"]
    denied = call(client, "list_prepared_elements", {"universe_id": U})
    assert denied["isError"]  # le scope codex:prepare ne donne pas la lecture MJ du Studio


def test_preparation_proposes_scenario_sensitive_themes_once_and_never_overwrites_the_creator(setup, actors):
    """Garde-fous GF-5 : la préparation propose les thèmes sensibles du scénario, réunis sur toutes ses scènes, dans un
    champ à relire ; la déclaration du créateur fait foi dès qu'elle existe et n'est jamais écrite par l'IA. La
    proposition ne retire pas la protection des textes du créateur et ne relance pas la préparation des scènes."""
    from pydantic import ValidationError
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    access.create_entity(owner, story_entity("scene", "tower", {"act_id": "act/arrival", "position": 1}))
    pending = queue(access, agent)
    before = access.get_entity(owner, U, "scenario/light")
    assert access._hand_corrected("entity", U, "scenario/light")
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(pending["scene/dock"]["revision"], *five(),
                                                                           themes=["gore", "torture"]))
    assert report["sensitive_themes"] == "proposed" and not report["pending"]
    # Deuxième scène : union, dans l'ordre de la liste partagée ; une redite ne change rien.
    tower = access.store_prepared_elements(agent, U, "scene/tower", submit(pending["scene/tower"]["revision"],
                                                                         themes=["slavery", "gore"]))
    assert tower["sensitive_themes"] == "proposed"
    assert access.store_prepared_elements(agent, U, "scene/tower", submit(0, themes=["torture"]))["sensitive_themes"] == "unchanged"
    scenario = access.get_entity(owner, U, "scenario/light")
    assert scenario["data"]["proposed_sensitive_themes"] == ["torture", "gore", "slavery"]
    assert "sensitive_themes" not in scenario["data"] and scenario["revision"] == before["revision"] + 2
    assert "scene/dock" not in queue(access, agent) and "scene/tower" not in queue(access, agent)
    # La provenance du scénario reste celle du créateur : l'IA du chat doit toujours faire relire ses changements.
    assert access._hand_corrected("entity", U, "scenario/light")
    # Le créateur déclare (gore retiré, torture en voile) : la déclaration fait foi, plus aucune proposition écrite.
    corrected = access.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=scenario["revision"], data={
        "premise": {"en": "A lighthouse goes dark"}, "proposed_sensitive_themes": ["torture", "gore", "slavery"],
        "sensitive_themes": [{"theme": "torture", "treatment": "veil"}, {"theme": "slavery"}]}))
    assert access.store_prepared_elements(agent, U, "scene/dock", submit(0, themes=["gore", "addiction"]))["sensitive_themes"] == "kept"
    after = access.get_entity(owner, U, "scenario/light")
    assert after["revision"] == corrected["revision"]
    assert after["data"]["sensitive_themes"] == [{"theme": "torture", "treatment": "veil"}, {"theme": "slavery", "treatment": "normal"}]
    # « Aucun thème » est une déclaration aussi : une liste vide fait foi.
    empty = access.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=corrected["revision"], data={
        "premise": {"en": "A lighthouse goes dark"}, "sensitive_themes": []}))
    assert empty["data"]["sensitive_themes"] == []
    assert access.store_prepared_elements(agent, U, "scene/dock", submit(0, themes=["gore"]))["sensitive_themes"] == "kept"
    # Sans proposition, rien n'est signalé ; thème inconnu ou stock de l'univers : refusé.
    assert access.store_prepared_elements(agent, U, "scene/dock", submit(0))["sensitive_themes"] is None
    with pytest.raises(ValidationError):
        submit(0, themes=["unknown"])
    with failure("validation_error"):
        access.store_prepared_elements(agent, U, U, submit(0, themes=["gore"]))


def test_scenario_sensitive_themes_are_never_written_by_the_ai_nor_lost_by_a_patch(setup, actors):
    """Garde-fous GF-5 : l'IA du chat (provenance « ai », donc sans avant / après) ne déclare ni ne propose les thèmes
    sensibles ; un patch de `data` qui omet la proposition de la préparation ne l'efface pas."""
    access, _, owner = setup
    agent = preparer(actors)
    world(access, owner)
    ai = access.as_author("ai", "chat-themes")
    with failure("validation_error"):
        ai.create_entity(owner, story_entity("scenario", "dark", {"sensitive_themes": []}))
    created = ai.create_entity(owner, story_entity("scenario", "dark", {"proposed_sensitive_themes": ["gore"]}))
    assert "proposed_sensitive_themes" not in created["data"] and not access._hand_corrected("entity", U, "scenario/dark")
    pending = queue(access, agent)
    access.store_prepared_elements(agent, U, "scene/dock", submit(pending["scene/dock"]["revision"], *five(),
                                                                  themes=["torture"]))
    scenario = access.get_entity(owner, U, "scenario/light")
    # Le créateur (REST, ou le chat qui réécrit la prémisse) omet la proposition : elle est reprise.
    kept = access.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=scenario["revision"], data={
        "premise": {"en": "A lighthouse goes dark"}}))
    assert kept["data"]["proposed_sensitive_themes"] == ["torture"]
    declared = access.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=kept["revision"], data={
        "premise": {"en": "A lighthouse goes dark"}, "sensitive_themes": [{"theme": "torture", "treatment": "veil"}]}))
    # L'IA écrit directement (avant / après seulement sur un élément corrigé à la main) : déclaration reprise si omise
    # ou renvoyée inchangée, refusée si elle la change ; sa proposition est ignorée.
    direct = access._direct("ai", "chat-themes")
    echoed = direct.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=declared["revision"], data={
        "premise": {"en": "The lighthouse is dark"}, "proposed_sensitive_themes": [],
        "sensitive_themes": [{"theme": "torture", "treatment": "veil"}]}))
    omitted = direct.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=echoed["revision"], data={
        "premise": {"en": "The lighthouse is darker"}}))
    for value in (echoed, omitted):
        assert value["data"]["sensitive_themes"] == [{"theme": "torture", "treatment": "veil"}]
        assert value["data"]["proposed_sensitive_themes"] == ["torture"]
    for themes in ([], [{"theme": "torture", "treatment": "removed"}]):
        with failure("validation_error"):
            direct.update_entity(owner, U, "scenario/light", EntityPatch(expected_revision=omitted["revision"], data={
                "premise": {"en": "x"}, "sensitive_themes": themes}))
