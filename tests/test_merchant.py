"""Marchand préparé (CDC « Butin, inventaire de groupe et commerce » v1.0, lot 4 : BU-15 ; §13).

Un marchand est un élément préparé de type `merchant` d'une scène (clé `<n>`) : lieu, stock et prix, stock caché,
difficulté de marchandage (MJ seul). Sans stock préparé, la table le génère à partir des règles (`kind`, `settlement`).
L'étal, les prix du moteur de règles et le marchandage sont dans rpg-table ; la bourse et le journal dans rpg-characters.
"""
import pytest

from rpg_codex.config import Settings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.preparation import ImprovisedElementCreate, PreparedCorrection, element_id
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 - fixtures partagées
from tests.test_preparation import U, element, five, preparer, submit, world


def smith(**extra):
    return {"name": {"fr": "Brann le forgeron", "en": "Brann the smith"}, "kind": "blacksmith", "settlement": "town",
            "stock": [{"ref": "rules:equipment/rope-hempen", "quantity": 3},
                      {"name": {"fr": "Lame elfique", "en": "Elven blade"}, "price": {"gp": 250}, "hidden": True}],
            "haggle_dc": 15, **extra}


def merchant(key="1", data=None):
    return element("merchant", key, None, "brann", data=smith() if data is None else data)


def test_a_scene_merchant_is_prepared_with_stock_prices_and_a_hidden_haggle_dc(setup, actors):
    """BU-15 : marchand préparé dans le scénario (lieu, stock, prix), corrigé par le créateur ; MJ seul."""
    access, _, owner = setup
    world(access, owner)
    agent = preparer(actors)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five(), merchant(),
                                                                  merchant("2", {"name": {"fr": "Colporteur"},
                                                                                 "kind": "general_store",
                                                                                 "settlement": "village"})))
    rows = access.list_prepared_elements(owner, U, owner_id="scene/dock", kind="merchant")["items"]
    assert [row["key"] for row in rows] == ["1", "2"]
    brann = rows[0]
    assert brann["id"] == element_id("scene/dock", "merchant", "1")
    assert brann["data"]["haggle_dc"] == 15 and brann["data"]["buys"] is True
    assert [item["hidden"] for item in brann["data"]["stock"]] == [False, True]
    assert rows[1]["data"]["stock"] == []  # stock généré à la table, à partir des règles et du lieu
    corrected = access.correct_prepared_element(owner, U, brann["id"], PreparedCorrection(
        expected_revision=brann["revision"], data=smith(haggle_dc=18, buys=False)))
    assert corrected["data"]["haggle_dc"] == 18 and corrected["data"]["buys"] is False
    # Marchand et stock caché jamais envoyés aux joueurs.
    pl = player(actors)
    with failure("forbidden"):
        access.list_prepared_elements(pl, U, campaign_ref="campaign/a", kind="merchant")
    with failure("forbidden"):
        access.as_player_view().list_prepared_elements(owner, U, kind="merchant")


@pytest.mark.parametrize("key, data", [
    ("1", {"name": {"fr": "Vide"}}),  # ni stock ni de quoi en générer un
    ("1", {"name": {"fr": "x"}, "kind": "bakery", "settlement": "town"}),
    ("1", {"name": {"fr": "x"}, "kind": "blacksmith", "settlement": "town", "haggle_dc": 0}),
    ("1", {"name": {"fr": "x"}, "stock": [{"quantity": 2}]}),  # marchandise sans nom ni référence
    ("1", {"name": {"fr": "x"}, "stock": [{"name": {"fr": "y"}, "price": {"gp": -1}}]}),
])
def test_merchant_keys_and_contents_are_checked(setup, actors, key, data):
    access, _, owner = setup
    world(access, owner)
    with failure("validation_error"):
        access.store_prepared_elements(preparer(actors), U, "scene/dock", submit(0, merchant(key, data)))


def test_a_merchant_is_numbered_in_its_scene():
    with pytest.raises(ValueError):
        submit(0, merchant("encounter/ambush"))


def test_an_improvised_merchant_goes_into_the_campaign_version(setup, actors):
    access, _, owner = setup
    world(access, owner)
    access.grant_service(owner, U, "service/table", "campaign/a", ["read", "write"])
    table = actors("service/table", campaigns={"campaign/a": "gm"}, scopes=["codex:read", "codex:write"])
    row = access.add_improvised_element(table, U, ImprovisedElementCreate(
        owner_id="scene/dock", kind="merchant", data=smith(), session_ref="session/s1", author_kind="ai_gm"),
        campaign_ref="campaign/a")
    assert row["kind"] == "merchant" and row["improvised"]
    with failure("validation_error"):  # le stock de l'univers ne porte pas de marchand
        access.add_improvised_element(table, U, ImprovisedElementCreate(owner_id=U, kind="merchant", data=smith(),
                                      session_ref="session/s1", author_kind="human_gm"), campaign_ref="campaign/a")


def test_migration_18_accepts_merchants(tmp_path, actors):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'old.db'}"))
    migrate(engine, target_version=17)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner, agent = actors(), preparer(actors)
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "coast"}))
    access.link_campaign(owner, U, "campaign/a")
    world(access, owner)
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, *five()))
    with failure("schema_not_initialized"):
        access.store_prepared_elements(agent, U, "scene/dock", submit(0, merchant()))
    assert migrate(engine) == 18
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    access.store_prepared_elements(agent, U, "scene/dock", submit(0, merchant()))
    assert access.list_prepared_elements(owner, U, owner_id="scene/dock")["total"] == 6
    engine.dispose()
