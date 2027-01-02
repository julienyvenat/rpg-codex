"""Tables aléatoires et partage d'univers (CDC « Tables aléatoires » v1.1, TA-13 ; CDC « Partage d'univers », PU-2, PU-14).

Les tables de l'univers se partagent avec lui : la campagne du membre qui le reçoit les lit, sa copie les emporte, sans
celles qui nomment un scénario qu'il n'a pas reçu. Une table personnelle d'un MJ n'existe que pour lui, dans sa campagne
(et pour les services de cette campagne, qui la tirent pour lui) : ni le créateur de l'univers, ni un autre MJ, ni une
copie ne la voient. Les tables d'avant la migration 36 restent des tables de l'univers.
"""
import pytest
from sqlalchemy import text

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.random_tables import RandomTableCreate, RandomTablePatch, RandomTableProposal
from tests.test_access import Membership, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_preparation import preparer
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_sharing import FRIEND, OWN, U, actors, ids, realm  # noqa: F401 (fixtures)

HELPER = "campaign/helper"
COPY = "universe/friend-realm"


def table(id, *, rows=None, **fields):
    return RandomTableCreate.model_validate({"id": id, "name": {"fr": id, "en": id}, "category": "rumor",
                                            "rows": rows or [{"id": "a", "label": {"fr": "Une rumeur"}}], **fields})


def names(access, actor, universe_id=U, **kwargs):
    return ids(access.list_random_tables(actor, universe_id, limit=200, **kwargs))


@pytest.fixture
def tables(realm, actors):
    """Une table de l'univers, une qui nomme un scénario jamais partagé, une qui renvoie vers la table personnelle d'un MJ
    délégué ; ce MJ joue sa propre campagne de l'univers."""
    access, owner = realm
    access.link_campaign(owner, U, OWN)
    access.create_random_table(owner, U, table("random-table/port-rumors"))
    access.create_random_table(owner, U, table("random-table/vault", rows=[{"id": "g", "ref": "codex:encounter/guards"}]))
    access.create_random_table(owner, U, table("random-table/linked", rows=[{"id": "h", "table": "random-table/helper-names"}]))
    helper = actors("user/helper", campaigns={HELPER: "gm"})
    access.grant_gm(owner, U, helper.sub, can_edit=True)
    access.link_campaign(actors(owner.sub, campaigns={HELPER: "gm"}), U, HELPER)  # rattachée par le créateur, jouée par le MJ
    created = access.create_random_table(helper, U, table("random-table/helper-names", personal=True), campaign_ref=HELPER)
    assert (created["personal"], created["campaign_ref"], created["origin"]) == (True, HELPER, "gm")
    return access, owner, helper


def _share_with_friend(access, owner, actors):
    access.set_sharing(owner, U, "people", copy_allowed=True)
    access.add_share_recipient(owner, U, "user/friend")
    access.set_sharing(owner, U, "people", scenario_id="scenario/rescue")
    access.add_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")
    return actors("user/friend", campaigns={FRIEND: "gm"})


def test_recipient_campaign_reads_universe_tables_never_a_personal_or_withheld_one(tables, actors):
    access, owner, helper = tables
    friend = _share_with_friend(access, owner, actors)
    access.link_campaign(friend, U, FRIEND, version_from="base")
    assert names(access, friend, campaign_ref=FRIEND) == {"random-table/port-rumors", "random-table/linked"}
    assert access.get_random_table(friend, U, "random-table/port-rumors", campaign_ref=FRIEND)["personal"] is False
    for hidden in ("random-table/helper-names", "random-table/vault"):
        with failure("not_found"):
            access.get_random_table(friend, U, hidden, campaign_ref=FRIEND)
        with failure("not_found"):
            access.random_table_rules_context(friend, U, hidden, campaign_ref=FRIEND)
    with failure("conflict"):  # renvoi vers une table qui n'existe pas pour lui : rien n'est tiré, rien n'est dit
        access.random_table_rules_context(friend, U, "random-table/linked", campaign_ref=FRIEND)
    # Son MJ IA, délégué par lui : même vue.
    access.grant_service(friend, U, "service/gm-agents", FRIEND, ["read"])
    ai = actors("service/gm-agents", campaigns={FRIEND: "gm"})
    assert names(access, ai, campaign_ref=FRIEND) == {"random-table/port-rumors", "random-table/linked"}


def test_a_personal_table_exists_only_for_its_gm_in_his_campaign(tables, actors):
    access, owner, helper = tables
    personal = "random-table/helper-names"
    # Le créateur de l'univers ne la voit nulle part : ni au Studio, ni dans sa campagne.
    assert personal not in names(access, owner) and personal not in names(access, owner, campaign_ref=OWN)
    for campaign_ref in (None, OWN):
        with failure("not_found"):
            access.get_random_table(owner, U, personal, campaign_ref=campaign_ref)
        with failure("not_found"):
            access.random_table_rules_context(owner, U, personal, campaign_ref=campaign_ref)
        with failure("not_found"):
            access.try_random_table(owner, U, personal, campaign_ref=campaign_ref)
        with failure("not_found"):
            access.update_random_table(owner, U, personal, RandomTablePatch(expected_revision=1), campaign_ref=campaign_ref)
        with failure("not_found"):
            access.delete_random_table(owner, U, personal, expected_revision=1, campaign_ref=campaign_ref)
    with failure("conflict"):
        access.random_table_rules_context(owner, U, "random-table/linked")
    # Son auteur la lit, la tire et la modifie dans sa campagne, renvois compris.
    assert personal in names(access, helper, campaign_ref=HELPER)
    linked = access.random_table_rules_context(helper, U, "random-table/linked", campaign_ref=HELPER)
    assert [value["id"] for value in linked["tables"]] == ["codex:" + personal]
    assert access.try_random_table(helper, U, personal, campaign_ref=HELPER, seed=1)["result"] is not None
    changed = access.update_random_table(helper, U, personal, RandomTablePatch(expected_revision=1, category="name"),
                                         campaign_ref=HELPER)
    assert (changed["revision"], changed["personal"], changed["campaign_ref"]) == (2, True, HELPER)
    # Un autre MJ délégué de la même campagne que le créateur : rien non plus.
    other = actors("user/other-gm", campaigns={OWN: "gm"})
    access.grant_gm(owner, U, other.sub, can_edit=True)
    assert personal not in names(access, other, campaign_ref=OWN)
    # Les services de SA campagne (table de jeu, MJ IA) la lisent et la tirent pour lui, sans l'écrire ; ceux d'une autre non.
    access.grant_service(actors(owner.sub, campaigns={HELPER: "gm"}), U, "service/table", HELPER, ["read", "write"])
    table_service = actors("service/table", campaigns={HELPER: "gm"})
    assert access.random_table_rules_context(table_service, U, personal, campaign_ref=HELPER)["table"]["id"] == "codex:" + personal
    with failure("forbidden"):
        access.update_random_table(table_service, U, personal, RandomTablePatch(expected_revision=2), campaign_ref=HELPER)
    access.grant_service(owner, U, "service/gm-agents", OWN, ["read"])
    with failure("not_found"):
        access.get_random_table(actors("service/gm-agents", campaigns={OWN: "gm"}), U, personal, campaign_ref=OWN)
    # Supprimée par son auteur seulement.
    access.delete_random_table(helper, U, personal, expected_revision=2, campaign_ref=HELPER)
    assert personal not in names(access, helper, campaign_ref=HELPER)


def test_personal_tables_are_written_by_a_person_in_a_campaign(tables, actors):
    access, owner, helper = tables
    with failure("validation_error"):  # sans campagne, une table personnelle n'aurait aucun MJ pour la tirer
        access.create_random_table(owner, U, table("random-table/mine", personal=True))
    access.grant_service(owner, U, "service/gm-agents", OWN, ["read", "write"])
    with failure("forbidden"):  # l'IA propose des tables de l'univers, jamais une table personnelle
        access.create_random_table(actors("service/gm-agents", campaigns={OWN: "gm"}), U, table("random-table/ai", personal=True),
                                   campaign_ref=OWN)
    with failure("validation_error"):
        access.store_proposed_random_tables(preparer(actors), U, RandomTableProposal(tables=[table("random-table/p", personal=True)]))
    mine = access.create_random_table(owner, U, table("random-table/mine", personal=True), campaign_ref=OWN)
    assert mine["personal"] is True and "random-table/mine" in names(access, owner, campaign_ref=OWN)
    assert "random-table/mine" not in names(access, owner) | names(access, helper, campaign_ref=HELPER)


def test_the_architect_never_reads_a_personal_table(tables, actors):
    access, owner, _ = tables
    access.request_random_table_proposal(owner, U)
    material = access.task_material(preparer(actors), U, "random_tables", U)
    assert {value["id"] for value in material["random_tables"]} == {
        "random-table/port-rumors", "random-table/vault", "random-table/linked"}
    # Une proposition sur l'id d'une table personnelle ne la réécrit pas et ne la nomme pas.
    stored = access.store_proposed_random_tables(preparer(actors), U, RandomTableProposal(tables=[table("random-table/helper-names")]))
    assert stored == {"written": [], "skipped_corrected": []}


def test_a_copy_takes_the_universe_tables_without_personal_or_withheld_ones(tables, actors):
    access, owner, helper = tables
    friend = _share_with_friend(access, owner, actors)
    before = {item["id"]: item for item in access.list_random_tables(owner, U, limit=200)["items"]}
    access.copy_universe(friend, U, COPY)
    copied = {item["id"]: item for item in access.list_random_tables(friend, COPY, limit=200)["items"]}
    assert set(copied) == {"random-table/port-rumors", "random-table/linked"}
    rumors = copied["random-table/port-rumors"]
    for key in ("name", "category", "dice", "rows", "origin", "status", "author_sub", "personal"):
        assert rumors[key] == before["random-table/port-rumors"][key]
    assert rumors["universe_id"] == COPY
    # L'original n'est pas touché ; la copie est à son propriétaire, qui la modifie.
    after = {item["id"]: item for item in access.list_random_tables(owner, U, limit=200)["items"]}
    assert {key: value["revision"] for key, value in after.items()} == {key: value["revision"] for key, value in before.items()}
    access.update_random_table(friend, COPY, "random-table/port-rumors", RandomTablePatch(expected_revision=1, category="event"))
    assert access.get_random_table(owner, U, "random-table/port-rumors")["category"] == "rumor"
    assert "random-table/helper-names" in names(access, helper, campaign_ref=HELPER)  # l'auteur la garde


def test_migration_36_keeps_existing_tables_as_universe_tables(engine, actors):  # noqa: F811
    assert migrate(engine, target_version=35) == 35
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at)"
            " VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{}', 1, '2026-01-01', '2026-01-01')"))
        for table_id, author in (("random-table/by-owner", "user/owner"), ("random-table/by-helper", "user/helper")):
            connection.execute(text(
                "INSERT INTO codex_random_table (id, universe_id, name, category, rows, origin, status, author_sub, updated_by,"
                " revision, created_at, updated_at) VALUES (:id, 'universe/old', '{\"fr\": \"t\"}', 'rumor', '[]', 'gm',"
                " 'corrected', :author, :author, 1, '2026-01-01', '2026-01-01')"), {"id": table_id, "author": author})
    assert migrate(engine) == 37 == current_version(engine) and migrate(engine) == 37
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.repository import Repository
    from tests.rules_fixture import RulesFixture
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    listed = access.list_random_tables(actors(), "universe/old")["items"]
    assert [(item["id"], item["personal"], item["campaign_ref"]) for item in listed] == [
        ("random-table/by-helper", False, None), ("random-table/by-owner", False, None)]


def test_rest_and_mcp_create_and_hide_a_personal_table(http):  # noqa: F811
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    made = client.post("/api/v1/universes/coast/random-tables", params={"campaign_ref": "campaign/a"},
                       json={"id": "random-table/mine", "name": {"fr": "À moi"}, "category": "name", "personal": True})
    assert made.status_code == 201, made.text
    assert (made.json()["personal"], made.json()["campaign_ref"]) == (True, "campaign/a")
    assert client.post("/api/v1/universes/coast/random-tables", json={"id": "random-table/x", "name": {"fr": "x"},
                                                                       "personal": True}).status_code == 422
    assert client.get("/api/v1/universes/coast/random-tables/mine").status_code == 404
    assert client.get("/api/v1/universes/coast/random-tables/mine", params={"campaign_ref": "campaign/b"}).status_code == 404
    assert client.get("/api/v1/universes/coast/random-tables/mine", params={"campaign_ref": "campaign/a"}).status_code == 200
    found = call(client, "get_random_table", {"universe_id": "universe/coast", "table_id": "random-table/mine",
                                              "campaign_ref": "campaign/a"})
    assert not found.get("isError") and found["structuredContent"]["personal"] is True
    hidden = call(client, "get_random_table", {"universe_id": "universe/coast", "table_id": "random-table/mine"})
    assert hidden["isError"] and hidden["structuredContent"]["error"]["code"] == "not_found"
    made = call(client, "create_random_table", {"universe_id": "universe/coast", "campaign_ref": "campaign/a",
                                                "table": {"id": "random-table/two", "name": {"fr": "Deux"}, "personal": True}})
    assert not made.get("isError") and made["structuredContent"]["personal"] is True
