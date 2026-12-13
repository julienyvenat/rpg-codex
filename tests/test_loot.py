"""Butin préparé et improvisé (CDC « Butin, inventaire de groupe et commerce » v1.0, lot 2 : BU-8, BU-9 ; §13).

Le butin des rencontres, des lieux et des cachettes d'une scène est un élément préparé de type `loot` : proposé par l'agent
de préparation, corrigé par le créateur, MJ seul. Le butin improvisé en partie va dans la version de la campagne.
L'inventaire du groupe (prise, partage, journal) est tenu par rpg-characters ; la distribution par le MJ IA est testée
dans rpg-gm-agents.
"""
import pytest

from rpg_codex.config import Settings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.preparation import ImprovisedElementCreate, PreparedCorrection, element_id
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityPatch, UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_mcp import call
from tests.test_preparation import U, element, five, preparer, queue, submit, world
from tests.test_rest import http  # noqa: F401
from tests.test_scenarios import creature, story_entity


def chest(title="Coffre du passeur", **extra):
    return {"title": {"fr": title, "en": "Ferryman's chest"},
            "items": [{"ref": "rules:equipment/rope-hempen", "quantity": 1},
                      {"name": {"fr": "Fiole trouble", "en": "Murky vial"}, "identified": False,
                       "properties": {"on_use": {"consumable": True, "effects": []}}, "weight_lb": 0.5}],
            "coins": {"gp": 12, "sp": 30}, **extra}


def loot(key, source, data=None):
    return element("loot", key, None, source, data=data or chest())


def with_encounters(access, owner):
    world(access, owner)
    access.create_entity(owner, story_entity("encounter", "ambush", {"scene_id": "scene/dock", "position": 0,
                                                                    "creatures": [creature()]}, visibility="players",
                                             field_visibility={"name": "players", "data": "players"}))
    access.create_entity(owner, story_entity("scene", "tower", {"act_id": "act/arrival", "position": 1}))
    access.create_entity(owner, story_entity("encounter", "guards", {"scene_id": "scene/tower", "position": 0,
                                                                    "creatures": [creature()]}))


def test_preparation_proposes_loot_for_encounters_places_and_hiding_spots_and_the_creator_corrects_it(setup, actors):
    """BU-8 : butin des rencontres, coffres et lieux, proposé par l'IA à la préparation et modifiable."""
    access, _, owner = setup
    agent = preparer(actors)
    with_encounters(access, owner)
    material = access.preparation_material(agent, U, "scene/dock")
    assert [encounter["id"] for encounter in material["encounters"]] == ["encounter/ambush"]  # pas celle de la tour
    report = access.store_prepared_elements(agent, U, "scene/dock", submit(material["request_revision"], *five(),
        loot("encounter/ambush", "ambush"), loot("location/port", "port"), loot("1", "spot")))
    assert len(report["written"]) == 8
    rows = access.list_prepared_elements(owner, U, owner_id="scene/dock", kind="loot")["items"]
    assert [row["key"] for row in rows] == ["1", "encounter/ambush", "location/port"]
    ambush = next(row for row in rows if row["key"] == "encounter/ambush")
    assert ambush["id"] == element_id("scene/dock", "loot", "encounter/ambush")
    assert ambush["data"]["coins"] == {"gp": 12, "sp": 30} and ambush["data"]["items"][0]["quantity"] == 1
    assert access.preparation_progress(owner, U)["scenes"][0]["counts"]["loot"] == 3

    # Le créateur corrige le butin : il est verrouillé, l'agent ne le réécrit ni ne le retire (PS-6).
    corrected = access.correct_prepared_element(owner, U, ambush["id"], PreparedCorrection(
        expected_revision=ambush["revision"], data=chest("Bourse du chef", coins={"gp": 50})))
    assert corrected["corrected"] and corrected["data"]["coins"] == {"gp": 50}
    again = access.store_prepared_elements(agent, U, "scene/dock", submit(0, loot("encounter/ambush", "ambush v2")))
    assert again["skipped_corrected"] == [ambush["id"]]
    assert access.get_prepared_element(owner, U, ambush["id"])["data"]["title"]["fr"] == "Bourse du chef"
    with failure("validation_error"):  # une correction garde la forme d'un butin
        access.correct_prepared_element(owner, U, ambush["id"], PreparedCorrection(expected_revision=2, data={"gold": 3}))


@pytest.mark.parametrize("key, data", [
    ("encounter/guards", None),  # rencontre d'une autre scène
    ("encounter/missing", None),
    ("location/tower", None),  # pas le lieu de la scène
    ("1", {"items": []}),  # titre obligatoire
    ("1", {"title": {"fr": "Bric-à-brac"}, "items": [{"quantity": 2}]}),  # ni nom ni référence
    ("1", {"title": {"fr": "Fiole"}, "items": [{"ref": "rules:equipment/rope-hempen", "identified": False}]}),  # inconnu sans nom montré
    ("1", {"title": {"fr": "Dette"}, "coins": {"gp": -5}}),
    ("1", {"title": {"fr": "Monnaie"}, "coins": {"Gold": 5}}),
    ("1", {"title": {"fr": "Lame"}, "items": [{"ref": "rules:monster/goblin"}]}),
])
def test_loot_keys_and_contents_are_checked(setup, actors, key, data):
    access, _, owner = setup
    with_encounters(access, owner)
    with failure("validation_error"):
        access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, loot(key, "x", data)))


def test_the_universe_stock_never_holds_loot(setup, actors):
    access, _, owner = setup
    with pytest.raises(ValueError):  # clé d'un butin : rencontre, lieu ou cachette numérotée
        submit(0, loot("main", "x"))
    with failure("validation_error"):
        access.store_prepared_elements(preparer(actors), U, U, submit(0, loot("1", "x")))


def test_editing_an_encounter_requeues_its_scene(setup, actors):
    access, _, owner = setup
    agent = preparer(actors)
    with_encounters(access, owner)
    for owner_id, item in queue(access, agent).items():
        access.store_prepared_elements(agent, U, owner_id, submit(item["revision"]))
    encounter = access.get_entity(owner, U, "encounter/ambush")
    access.update_entity(owner, U, "encounter/ambush", EntityPatch(
        expected_revision=encounter["revision"], data={**encounter["data"], "creatures": [creature(5)]}))
    pending = queue(access, agent)
    assert set(pending) == {"scene/dock"} and pending["scene/dock"]["reason"] == "dependency"


def test_loot_not_yet_found_is_never_sent_to_players(setup, actors):
    """§13 : butin non encore trouvé jamais envoyé aux joueurs (tests par rôle)."""
    access, _, owner = setup
    with_encounters(access, owner)
    access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, loot("encounter/ambush", "ambush")))
    pl = player(actors)
    with failure("forbidden"):
        access.list_prepared_elements(pl, U, campaign_ref="campaign/a", kind="loot")
    with failure("forbidden"):
        access.get_prepared_element(pl, U, element_id("scene/dock", "loot", "encounter/ambush"), campaign_ref="campaign/a")
    with failure("forbidden"):  # projection joueur, même demandée par un compte MJ
        access.as_player_view().list_prepared_elements(owner, U, kind="loot")
    # La rencontre révélée aux joueurs ne porte rien de son butin.
    access.reveal(owner, U, "encounter/ambush", "campaign/a", scope="all_fields")
    seen = access.get_entity(pl, U, "encounter/ambush", campaign_ref="campaign/a")
    assert seen["id"] == "encounter/ambush" and "Coffre" not in str(seen) and "'gp'" not in str(seen)
    # Le MJ IA (service délégué en lecture) lit le butin préparé de la scène.
    access.grant_service(owner, U, "service/gm-agents", "campaign/a", ["read"])
    gm_agents = actors("service/gm-agents", campaigns={"campaign/a": "gm"}, scopes=["codex:read"])
    rows = access.list_prepared_elements(gm_agents, U, campaign_ref="campaign/a", owner_id="scene/dock", kind="loot")["items"]
    assert [row["key"] for row in rows] == ["encounter/ambush"]
    with failure("forbidden"):  # lecture seule : il n'improvise pas lui-même dans le codex
        access.add_improvised_element(gm_agents, U, ImprovisedElementCreate(owner_id="scene/dock", kind="loot", data=chest(),
                                      session_ref="session/s1", author_kind="ai_gm"), campaign_ref="campaign/a")


def test_improvised_loot_goes_into_the_campaign_version(setup, actors):
    """BU-9 : le butin improvisé en partie (MJ ou MJ IA) est tracé dans la version de la campagne."""
    access, _, owner = setup
    with_encounters(access, owner)
    access.unlink_campaign(owner, U, "campaign/b")
    access.link_campaign(owner, U, "campaign/b", version_from="base")
    access.grant_service(owner, U, "service/table", "campaign/b", ["read", "write"])
    table = actors("service/table", campaigns={"campaign/b": "gm"}, scopes=["codex:read", "codex:write"])
    improvised = access.add_improvised_element(table, U, ImprovisedElementCreate(
        owner_id="scene/dock", kind="loot", data=chest("Bourse du noyé"), session_ref="session/s1", author_kind="ai_gm"),
        campaign_ref="campaign/b")
    assert improvised["kind"] == "loot" and improvised["improvised"] and improvised["improvised_by"] == "ai_gm"
    assert improvised["improvised_session"] == "session/s1" and improvised["origin"] == "improvised"
    # Renvoi de la même opération (clé fournie par la table) : le même élément, jamais un doublon ; autre contenu : conflit.
    again = dict(owner_id="scene/dock", kind="loot", data=chest("Bourse du noyé"), session_ref="session/s1",
                 author_kind="ai_gm", key="live-0123456789ab")
    first = access.add_improvised_element(table, U, ImprovisedElementCreate(**again), campaign_ref="campaign/b")
    assert access.add_improvised_element(table, U, ImprovisedElementCreate(**again), campaign_ref="campaign/b") == first
    with failure("conflict"):
        access.add_improvised_element(table, U, ImprovisedElementCreate(**again | {"data": chest("Autre")}),
                                      campaign_ref="campaign/b")
    mine = access.list_prepared_elements(table, U, campaign_ref="campaign/b", kind="loot", improvised=True)["items"]
    assert sorted(row["id"] for row in mine) == sorted([improvised["id"], first["id"]])
    assert mine[0]["data"]["title"]["fr"] == "Bourse du noyé"
    # Ni l'univers de base ni une autre campagne ne le voient.
    assert access.list_prepared_elements(owner, U, kind="loot")["total"] == 0
    assert access.list_prepared_elements(owner, U, campaign_ref="campaign/a", kind="loot")["total"] == 0
    with failure("validation_error"):
        access.add_improvised_element(table, U, ImprovisedElementCreate(owner_id="scene/dock", kind="loot",
                                      data={"title": {"fr": "x"}, "coins": {"gp": -1}}, session_ref="session/s1",
                                      author_kind="human_gm"), campaign_ref="campaign/b")
    with failure("validation_error"):  # le stock de l'univers ne porte pas de butin
        access.add_improvised_element(table, U, ImprovisedElementCreate(owner_id=U, kind="loot", data=chest(),
                                      session_ref="session/s1", author_kind="human_gm"), campaign_ref="campaign/b")


def test_migration_17_accepts_loot_and_keeps_prepared_elements(tmp_path, actors):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'old.db'}"))
    migrate(engine, target_version=16)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner, agent = actors(), preparer(actors)
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "coast"}))
    access.link_campaign(owner, U, "campaign/a")
    with_encounters(access, owner)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    assert migrate(engine, target_version=17) == 17
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, loot("1", "x")))
    assert access.list_prepared_elements(owner, U, owner_id="scene/dock")["total"] == 6
    engine.dispose()


def test_rest_and_mcp_filter_loot(http):
    client, token, access, membership, owner = http
    with_encounters(access, owner)
    agent = "Bearer " + token("service/gm-agents", scopes=["codex:prepare"], campaigns={})
    stored = client.post("/api/v1/universes/coast/preparation/elements?owner_id=scene/dock", headers={"Authorization": agent},
                         json={"request_revision": 0, "elements": [loot("encounter/ambush", "ambush")]})
    assert stored.status_code == 200, stored.text
    listed = client.get("/api/v1/universes/coast/prepared?kind=loot")
    assert listed.status_code == 200 and listed.json()["total"] == 1
    # Correction du Studio (écran Préparation : le butin en JSON, studio.js prepLoot).
    row = listed.json()["items"][0]
    patched = client.patch("/api/v1/universes/coast/prepared/" + row["id"].split("/", 1)[1],
                           json={"expected_revision": row["revision"], "data": {**row["data"], "coins": {"gp": 1}}})
    assert patched.status_code == 200 and patched.json()["corrected"] and patched.json()["data"]["coins"] == {"gp": 1}
    bad = client.patch("/api/v1/universes/coast/prepared/" + row["id"].split("/", 1)[1],
                       json={"expected_revision": 2, "data": {"coins": {"gp": 1}}})
    assert bad.status_code == 422
    script = client.get("/studio/assets/studio.js").text
    assert "function prepLoot(" in script and "loot:'Butin'" in script
    result = call(client, "list_prepared_elements", {"universe_id": U, "kind": "loot"})
    assert not result.get("isError"), result
    assert result["structuredContent"]["items"][0]["data"]["title"]["fr"] == "Coffre du passeur"


def test_prepared_loot_follows_the_universe_archive(setup, actors, tmp_path):
    access, _, owner = setup
    with_encounters(access, owner)
    review = element("loot", "location/port", None, "port", data={}, status="error", error_code="missing_output")
    access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, loot("encounter/ambush", "ambush"), review))
    exported = access.export_archive(owner, U)
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.import_archive(owner, U, exported, dry_run=False)
    kept = restored.get_prepared_element(owner, U, element_id("scene/dock", "loot", "encounter/ambush"))
    assert kept["data"] == access.get_prepared_element(owner, U, kept["id"])["data"]
    assert restored.get_prepared_element(owner, U, element_id("scene/dock", "loot", "location/port"))["status"] == "error"
    target.dispose()


def test_a_loot_to_review_without_content_never_blocks_the_scene_preparation(setup, actors):
    """Sortie manquante ou échec du modèle : le butin passe « à revoir », vide ; le reste de la scène est enregistré."""
    access, _, owner = setup
    with_encounters(access, owner)
    failed = element("loot", "location/port", None, "port", data={}, status="error", error_code="missing_output")
    report = access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, *five(), failed))
    assert len(report["written"]) == 6
    row = access.get_prepared_element(owner, U, element_id("scene/dock", "loot", "location/port"))
    assert row["status"] == "error" and row["data"] == {}
    with failure("validation_error"):  # un butin prêt garde la forme d'un butin
        access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, loot("location/port", "p", {"coins": {}})))
