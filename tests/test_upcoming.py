"""Ce qui arrive bientôt (CDC Accès rapide aux tables, lot 5 : ART-14, ART-15, ART-17).

À partir de la scène où joue le groupe, le codex rend les scènes proches (la scène en cours et ses suites), avec leurs
PNJ, rencontres et éléments préparés, ce qui est prêt et ce qui est encore secret pour cette campagne. Lecture MJ seule :
c'est la matière de la préparation anticipée, jamais envoyée aux joueurs.
"""
import pytest

from rpg_codex.domain.preparation import element_id
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_mcp import call
from tests.test_preparation import element, preparer, submit, world
from tests.test_rest import http  # noqa: F401
from tests.test_scenarios import creature, story_entity

U = "universe/coast"


def crypt(access, owner):
    """scene/dock → scene/door → scene/ambush (rencontre de gobelins menée par Brom, secret) ; scene/far plus loin."""
    world(access, owner)
    for slug, position in (("door", 1), ("ambush", 2), ("far", 3)):
        access.create_entity(owner, story_entity("scene", slug, {"act_id": "act/arrival", "position": position}))
    scene = access.get_entity(owner, U, "scene/dock")
    access.update_entity(owner, U, "scene/dock", EntityPatch(expected_revision=scene["revision"], data={
        **scene["data"], "issues": [{"id": "go", "text": {"en": "Go on"}, "next_scene_id": "scene/door"}]}))
    door = access.get_entity(owner, U, "scene/door")
    access.update_entity(owner, U, "scene/door", EntityPatch(expected_revision=door["revision"], data={
        **door["data"], "issues": [{"id": "open", "text": {"en": "Open"}, "next_scene_id": "scene/ambush"}]}))
    ambush = access.get_entity(owner, U, "scene/ambush")
    access.update_entity(owner, U, "scene/ambush", EntityPatch(expected_revision=ambush["revision"], data={
        **ambush["data"], "npc_ids": ["npc/brom"]}))
    access.create_entity(owner, story_entity("encounter", "goblins", {
        "scene_id": "scene/door", "position": 0, "creatures": [creature(3, "npc/brom")]}))


def test_upcoming_follows_the_scene_issues_up_to_the_horizon(setup, actors):
    access, _, owner = setup
    crypt(access, owner)
    near = access.upcoming(owner, U, "scene/dock", campaign_ref="campaign/a")
    assert [(s["id"], s["distance"]) for s in near["scenes"]] == [("scene/dock", 0), ("scene/door", 1)]
    assert near["depth"] == 1 and near["scene_id"] == "scene/dock" and near["universe_id"] == U
    far = access.upcoming(owner, U, "scene/dock", campaign_ref="campaign/a", depth=2)
    assert [s["id"] for s in far["scenes"]] == ["scene/dock", "scene/door", "scene/ambush"]
    # Une scène sans issue écrite enchaîne sur la suivante de son acte.
    last = access.upcoming(owner, U, "scene/ambush", campaign_ref="campaign/a")
    assert [s["id"] for s in last["scenes"]] == ["scene/ambush", "scene/far"]
    with failure("validation_error"):
        access.upcoming(owner, U, "scene/dock", campaign_ref="campaign/a", depth=3)
    with failure("not_found"):
        access.upcoming(owner, U, "npc/mara", campaign_ref="campaign/a")


def test_upcoming_lists_npcs_encounters_and_what_is_ready(setup, actors):
    access, _, owner = setup
    crypt(access, owner)
    agent = preparer(actors)
    access.store_prepared_elements(agent, U, "scene/door", submit(0,
        element("image", "main", None, "door", data={"prompt": "a crypt door"}, status="in_progress"),
        element("narration", "main", "La porte grince.", "narration"),
        element("image", "encounter/goblins", None, "map", data={"prompt": "crypt battle map"}, status="ready",
                media={"input": "x", "assets": ["media:asset/00000000-0000-4000-8000-000000000001"]})))
    door = access.upcoming(owner, U, "scene/door", campaign_ref="campaign/a")["scenes"][0]
    prepared = {(e["kind"], e["key"]): e for e in door["prepared"]}
    assert prepared[("image", "main")]["ready"] is False  # image demandée à rpg-media, pas encore là
    assert prepared[("narration", "main")]["ready"] is False  # texte prêt, voix pas encore enregistrée
    assert prepared[("image", "encounter/goblins")]["ready"] is True
    assert prepared[("image", "main")]["id"] == element_id("scene/door", "image", "main")
    assert not prepared[("image", "main")]["corrected"] and not prepared[("image", "main")]["improvised"]
    [goblins] = door["encounters"]
    assert goblins["id"] == "encounter/goblins" and goblins["battlemap"] == element_id("scene/door", "image", "encounter/goblins")
    assert goblins["creatures"] == [{"type_id": "monster/goblin", "count": 3, "npc_id": "npc/brom",
                                     "portrait": None, "voice": None, "cry": None}]
    ambush = access.upcoming(owner, U, "scene/ambush", campaign_ref="campaign/a")["scenes"][0]
    assert ambush["npcs"] == [{"id": "npc/brom", "secret": True, "portrait": None, "voice": None, "cry": None}]


def test_upcoming_marks_what_players_have_not_seen_and_stays_gm_only(setup, actors):
    access, _, owner = setup
    crypt(access, owner)
    near = access.upcoming(owner, U, "scene/dock", campaign_ref="campaign/a")
    dock, door = near["scenes"]
    assert dock["secret"] and door["secret"]  # scènes « MJ seul » par défaut
    assert door["encounters"][0]["secret"]
    assert dock["npcs"] == [{"id": "npc/mara", "secret": True, "portrait": None, "voice": None, "cry": None}]
    access.reveal(owner, U, "npc/mara", "campaign/a", scope="presence")
    dock = access.upcoming(owner, U, "scene/dock", campaign_ref="campaign/a")["scenes"][0]
    assert dock["npcs"][0]["secret"] is False
    assert access.upcoming(owner, U, "scene/dock", campaign_ref="campaign/b")["scenes"][0]["npcs"][0]["secret"]
    with failure("forbidden"):
        access.upcoming(player(actors), U, "scene/dock", campaign_ref="campaign/a")
    with failure("validation_error"):
        access.upcoming(owner, U, "scene/dock")  # toujours pour une partie


def test_upcoming_rest_and_mcp(http):
    client, token, access, _, owner = http
    crypt(access, owner)
    params = {"scene_id": "scene/dock", "campaign_ref": "campaign/a"}
    rest = client.get("/api/v1/universes/coast/upcoming", params=params)
    assert rest.status_code == 200, rest.text
    assert [s["id"] for s in rest.json()["scenes"]] == ["scene/dock", "scene/door"]
    assert rest.headers["cache-control"] == "no-store"
    mcp = call(client, "get_upcoming", {"universe_id": U, **params})
    assert not mcp.get("isError"), mcp
    assert mcp["structuredContent"] == rest.json()
    assert client.get("/api/v1/universes/coast/upcoming", params={**params, "depth": 3}).status_code == 422
    client.headers["Authorization"] = "Bearer " + token("user/player", campaigns={"campaign/a": "player"})
    assert client.get("/api/v1/universes/coast/upcoming", params=params).status_code == 403
