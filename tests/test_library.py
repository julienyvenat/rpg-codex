"""Partage d'univers, lot 4 (CDC « Partage d'univers, monde partagé et co-création », PU-22 à PU-25), côté codex.

La bibliothèque publique ne rend que ce qui est `public` : la fiche d'aperçu des univers publics (genre, illustration,
niveau conseillé) et leurs scénarios publics, avec les seuls thèmes sensibles déclarés par le créateur. La modération
retire un univers ou un scénario : il repasse en privé et ne peut plus être republié, les campagnes commencées gardent
leur version.
"""
import json

import pytest

from rpg_codex.domain import dashboard
from rpg_codex.domain.schemas import EntityPatch, UniversePatch
from tests.test_access import Membership, actors, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_rest import http  # noqa: F401
from tests.test_sharing import FRIEND, OTHER, SECRET_SCENARIO, U, entity, realm  # noqa: F401 (fixtures)
from tests.test_universe_chat import CRRules

COVER = "media:asset/0f8fad5b-d9cb-469f-a165-70867728950e"


def themes(access, owner, scenario, declared=None, proposed=None):
    current = access.get_entity(owner, U, scenario, bilingual=True)
    data = {**current["data"], "sensitive_themes": declared, "proposed_sensitive_themes": proposed}
    access.update_entity(owner, U, scenario, EntityPatch(expected_revision=current["revision"], data=data))


@pytest.fixture(autouse=True)
def clear_cr_cache():
    dashboard._CR_CACHE.clear()
    yield
    dashboard._CR_CACHE.clear()


@pytest.fixture
def library(realm, actors):
    access, owner = realm
    access.rules = CRRules()  # gobelin FP 1/4 (niveau 1), ogre FP 2 (niveau 2)
    universe = access.get_universe(owner, U, bilingual=True)
    access.update_universe(owner, U, UniversePatch(expected_revision=universe["revision"], genre=["fantasy", "intrigue"],
                                                   cover=COVER))
    themes(access, owner, "scenario/rescue", [{"theme": "gore", "treatment": "veil"},
                                              {"theme": "torture", "treatment": "removed"}], ["spiders-insects"])
    themes(access, owner, "scenario/heist", [{"theme": "slavery"}], ["addiction"])
    entity(owner, access, "encounter/dragon", "encounter", {"scene_id": "scene/vault", "position": 2, "creatures": [
        {"rules_ref": {"ref": "rules:monster/ogre", "edition_id": "dnd5e-srd-5.2.1"}, "count": 1}]})
    entity(owner, access, "encounter/wolves", "encounter", {"scene_id": "scene/tower", "position": 1, "creatures": [
        {"rules_ref": {"ref": "rules:monster/goblin", "edition_id": "dnd5e-srd-5.2.1"}, "count": 3}]})
    access.set_sharing(owner, U, "public")
    access.set_sharing(owner, U, "public", scenario_id="scenario/rescue")
    return access, owner


def test_genre_and_cover_are_set_by_the_creator(realm, actors):
    access, owner = realm
    revision = access.get_universe(owner, U)["revision"]
    updated = access.update_universe(owner, U, UniversePatch(expected_revision=revision, genre=["horror"], cover=COVER))
    assert updated["genre"] == ["horror"] and updated["cover"] == COVER
    for bad in ({"genre": ["Not valid"]}, {"genre": ["a", "a"]}, {"genre": [f"g{i}" for i in range(6)]},
                {"cover": "https://example.org/x.png"}):
        with pytest.raises(ValueError):
            UniversePatch(expected_revision=revision + 1, **bad)
    cleared = access.update_universe(owner, U, UniversePatch(expected_revision=revision + 1, genre=None, cover=None))
    assert cleared["genre"] is None and cleared["cover"] is None
    stranger = actors("user/stranger", campaigns={OTHER: "gm"})
    with failure("not_found"):
        access.update_universe(stranger, U, UniversePatch(expected_revision=revision + 2, genre=["horror"]))


def test_library_shows_only_public_content_and_declared_themes(library, actors):
    access, owner = library
    member = actors("user/member", campaigns={})
    page = access.library(member, lang="fr")
    assert [item["id"] for item in page["items"]] == [U] and page["total"] == 1 and page["orphan_scenarios"] == []
    card = page["items"][0]
    assert card["owner_sub"] == owner.sub and card["share_level"] == "public" and card["genre"] == ["fantasy", "intrigue"]
    assert card["cover"] == COVER and card["edition_id"] == "dnd5e-srd-5.2.1" and card["rules_system"] is None
    assert card["name"] == {"text": "Royaume", "content_lang": "fr"}
    # Niveau conseillé : rencontres des scénarios publics seulement (gobelins de la tour), jamais l'ogre du casse.
    assert card["recommended_level"] == 1
    assert [s["id"] for s in card["scenarios"]] == ["scenario/rescue"]
    assert card["scenarios"][0]["summary"] == {"text": "Summary rescue", "content_lang": "en"}
    # Thèmes déclarés par le créateur ; un thème retiré du scénario n'y est plus, la proposition de l'IA jamais.
    assert card["scenarios"][0]["sensitive_themes"] == [{"theme": "gore", "treatment": "veil"}]
    raw = json.dumps(page)
    for leaked in SECRET_SCENARIO | {"Summary heist", "slavery", "addiction", "spiders-insects", "torture",
                                     "A hidden crypt lies below.", "location/castle", "npc/king", "encounter/dragon"}:
        assert leaked not in raw
    assert set(card) == {"id", "owner_sub", "name", "description", "edition_id", "rules_system", "genre", "cover",
                         "recommended_level", "share_level", "scenarios"}

    assert [i["id"] for i in access.library(member, genre="intrigue")["items"]] == [U]
    assert access.library(member, genre="horror")["items"] == []
    with failure("validation_error"):
        access.library(member, genre="Not valid")
    with failure("validation_error"):
        access.library(member, limit=0)
    assert access.library(member, limit=1, offset=1)["items"] == []


def test_library_lists_a_public_scenario_of_a_non_public_universe_apart(library, actors):
    access, owner = library
    member = actors("user/member", campaigns={})
    access.set_sharing(owner, U, "people")
    access.add_share_recipient(owner, U, "user/friend")
    page = access.library(member)
    assert page["items"] == []
    assert page["orphan_scenarios"] == [{"universe_id": U, "id": "scenario/rescue",
                                         "name": {"text": "scenario/rescue", "content_lang": "en"},
                                         "summary": {"text": "Summary rescue", "content_lang": "en"},
                                         "sensitive_themes": [{"theme": "gore", "treatment": "veil"}]}]
    assert "user/friend" not in json.dumps(page)  # les personnes choisies ne sortent jamais
    access.set_sharing(owner, U, "private", scenario_id="scenario/rescue")
    assert access.library(member) == {**page, "orphan_scenarios": []}


def test_library_is_for_members_only(library, actors):
    access, owner = library
    with failure("forbidden"):
        access.library(actors("service/gm-agents", campaigns={}, scopes=["codex:read"]))
    with failure("not_found"):
        access.library(actors("user/member", campaigns={}, universe="universe/realm"))  # passerelle Claude
    with failure("forbidden"):
        access.library(actors("user/member", campaigns={}, scopes=["codex:write"]))


def test_withdrawal_makes_the_universe_private_for_good_and_keeps_started_campaigns(library, actors):
    access, owner = library
    admin = actors("user/admin", campaigns={}, roles=["admin"])
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    member = actors("user/member", campaigns={"campaign/late": "gm"})
    access.link_campaign(friend, U, FRIEND, version_from="base")

    for who in (owner, friend, actors("service/hub", campaigns={}, scopes=["codex:read", "codex:write"])):
        with failure("forbidden"):
            access.withdraw(who, U, True)
    assert access.withdraw(admin, U, True) == {"universe_id": U, "scenario_id": None, "withdrawn": True,
                                                "level": "private"}
    sharing = access.get_sharing(owner, U)
    assert sharing["level"] == "private" and {s["scenario_id"]: s["level"] for s in sharing["scenarios"]} == {
        "scenario/rescue": "private"}
    assert sharing["withdrawn"] is True
    assert access.library(member) == {"items": [], "orphan_scenarios": [], "total": 0, "limit": 50, "offset": 0,
                                      "lang": "en"}
    with failure("not_found"):
        access.link_campaign(member, U, "campaign/late", version_from="base")
    # Le créateur ne peut plus le republier, ni ses scénarios ; un partage à des personnes choisies reste possible.
    with failure("conflict"):
        access.set_sharing(owner, U, "public")
    with failure("conflict"):
        access.set_sharing(owner, U, "public", scenario_id="scenario/heist")
    access.set_sharing(owner, U, "people")
    # La campagne commencée garde sa version (PU-16).
    assert "location/castle" in {i["id"] for i in access.list_entities(friend, U, campaign_ref=FRIEND, limit=200)["items"]}

    assert access.withdraw(admin, U, False)["withdrawn"] is False  # levée par la modération : republication possible
    access.set_sharing(owner, U, "public")
    assert [i["id"] for i in access.library(member)["items"]] == [U]


def test_withdrawal_of_a_single_scenario(library, actors):
    access, owner = library
    admin = actors("user/admin", campaigns={}, roles=["admin"])
    member = actors("user/member", campaigns={})
    access.withdraw(admin, U, True, scenario_id="scenario/rescue")
    card = access.library(member)["items"][0]
    assert card["scenarios"] == [] and card["recommended_level"] is None
    with failure("conflict"):
        access.set_sharing(owner, U, "public", scenario_id="scenario/rescue")
    access.set_sharing(owner, U, "public", scenario_id="scenario/heist")  # un autre scénario reste publiable
    assert [s["id"] for s in access.library(member)["items"][0]["scenarios"]] == ["scenario/heist"]
    with failure("not_found"):
        access.withdraw(admin, U, True, scenario_id="scenario/missing")
    with failure("not_found"):
        access.withdraw(admin, "universe/missing", True)


def test_rest_library_and_withdrawal(http):  # noqa: F811
    client, token, access, membership, owner = http
    r = client.patch('/api/v1/universes/coast', json={'expected_revision': 1, 'genre': ['fantasy'], 'cover': COVER})
    assert r.status_code == 200, r.text
    assert client.put('/api/v1/universes/coast/sharing', json={'level': 'public'}).status_code == 200
    member = {'Authorization': 'Bearer ' + token('user/member', campaigns={})}
    r = client.get('/api/v1/library', params={'genre': 'fantasy', 'lang': 'fr'}, headers=member)
    assert r.status_code == 200, r.text
    assert [(i['id'], i['genre'], i['cover']) for i in r.json()['items']] == [('universe/coast', ['fantasy'], COVER)]
    assert client.get('/api/v1/library', params={'genre': 'Not valid'}, headers=member).status_code == 422
    assert client.get('/api/v1/library').status_code == 200
    body = {'withdrawn': True}
    assert client.put('/api/v1/universes/coast/withdrawal', json=body, headers=member).status_code == 403
    admin = {'Authorization': 'Bearer ' + token('user/admin', campaigns={}, roles=['admin'])}
    r = client.put('/api/v1/universes/coast/withdrawal', json=body, headers=admin)
    assert r.status_code == 200 and r.json()['level'] == 'private', r.text
    assert client.get('/api/v1/library', headers=member).json()['items'] == []
    r = client.put('/api/v1/universes/coast/sharing', json={'level': 'public'})
    assert r.status_code == 409, r.text
    assert client.put('/api/v1/universes/coast/withdrawal', json={'withdrawn': 'yes'}, headers=admin).status_code == 422


def test_archive_keeps_genre_and_cover(setup, actors, tmp_path):  # noqa: F811
    from rpg_codex.config import Settings
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.archive import read_zip
    from rpg_codex.domain.database import make_engine, migrate
    from rpg_codex.domain.repository import Repository
    from tests.rules_fixture import RulesFixture
    access, membership, owner = setup
    plain, _ = read_zip(access.export_archive(owner, "universe/coast"))
    assert not {"genre", "cover"} & set(next(r for r in plain if r["kind"] == "universe")["resource"])  # archives inchangées
    revision = access.get_universe(owner, "universe/coast")["revision"]
    access.update_universe(owner, "universe/coast", UniversePatch(expected_revision=revision, genre=["sea"], cover=COVER))
    exported = access.export_archive(owner, "universe/coast")
    original, _ = read_zip(exported)
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.import_archive(owner, "universe/coast", exported, dry_run=False)
    roundtripped, _ = read_zip(restored.export_archive(owner, "universe/coast"))
    universe = next(r for r in roundtripped if r["kind"] == "universe")["resource"]
    assert universe["genre"] == ["sea"] and universe["cover"] == COVER
    assert universe == next(r for r in original if r["kind"] == "universe")["resource"]
    # Une archive existante (même univers) qui change le genre le met à jour.
    access.update_universe(owner, "universe/coast", UniversePatch(expected_revision=revision + 1, genre=None))
    preview = access.import_archive(owner, "universe/coast", exported)
    assert preview["updated"] == ["universe/coast"]
    access.import_archive(owner, "universe/coast", exported, dry_run=False, expected_revisions=preview["required_revisions"])
    assert access.get_universe(owner, "universe/coast")["genre"] == ["sea"]
    target.dispose()


def test_migration_32_adds_the_library_columns(engine):  # noqa: F811
    from sqlalchemy import inspect
    from rpg_codex.domain.database import current_version, migrate
    assert migrate(engine, target_version=31) == 31
    with engine.connect() as connection:
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, "
                                   "updated_at) VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{}', 1, "
                                   "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)")
        connection.exec_driver_sql("INSERT INTO codex_share (universe_id, resource_id, level, copy_allowed, updated_at) VALUES "
                                   "('universe/old', '', 'public', false, CURRENT_TIMESTAMP)")
        connection.commit()
    assert migrate(engine) == 36 and current_version(engine) == 36 and migrate(engine) == 36
    columns = {table: {value["name"] for value in inspect(engine).get_columns(table)}
               for table in ("codex_universe", "codex_share")}
    assert {"genre", "cover"} <= columns["codex_universe"] and "withdrawn_at" in columns["codex_share"]
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT genre, cover FROM codex_universe").all() == [(None, None)]
        assert connection.exec_driver_sql("SELECT level, withdrawn_at FROM codex_share").all() == [("public", None)]


def test_a_withdrawn_scenario_stays_withdrawn_after_delete_and_restore(library, actors):
    from rpg_codex.domain.cocreation import HistoryRestore
    access, owner = library
    admin = actors("user/admin", campaigns={}, roles=["admin"])
    member = actors("user/member", campaigns={})
    for slug in ("solo", "other"):
        entity(owner, access, f"scenario/{slug}", "scenario", {"summary": {"en": slug, "fr": None}})
        access.set_sharing(owner, U, "public", scenario_id=f"scenario/{slug}")
    access.withdraw(admin, U, True, scenario_id="scenario/solo")
    for _ in range(2):  # supprimé puis restauré deux fois : le retrait tient
        revision = access.get_entity(owner, U, "scenario/solo")["revision"]
        access.delete_entity(owner, U, "scenario/solo", revision)
        assert "scenario/solo" not in {s["scenario_id"] for s in access.get_sharing(owner, U)["scenarios"]}
        history = access.list_history(owner, U, resource_id="scenario/solo")["items"]
        access.restore_history(owner, U, max(h["seq"] for h in history if h["operation"] == "delete"),
                               HistoryRestore(expected_revision=None))
    with failure("conflict"):
        access.set_sharing(owner, U, "public", scenario_id="scenario/solo")
    assert [s["id"] for s in access.library(member)["items"][0]["scenarios"]] == ["scenario/other", "scenario/rescue"]
    # Un scénario jamais retiré emporte toujours son partage quand il est supprimé.
    access.delete_entity(owner, U, "scenario/other", access.get_entity(owner, U, "scenario/other")["revision"])
    from rpg_codex.domain.models import Share
    with access.repository.transaction() as session:
        assert session.get(Share, (U, "scenario/other")) is None


def test_restoring_an_older_history_entry_keeps_genre_and_cover(library, actors):
    from rpg_codex.domain.cocreation import HistoryRestore
    from rpg_codex.domain.models import HistoryEntry
    from sqlmodel import select
    access, owner = library
    universe = access.get_universe(owner, U, bilingual=True)
    access.update_universe(owner, U, UniversePatch(expected_revision=universe["revision"],
                                                   description={"en": "New", "fr": None}))
    with access.repository.transaction() as session:  # instantané écrit avant la migration 32 : sans genre ni cover
        entry = session.exec(select(HistoryEntry).where(HistoryEntry.resource_id == U).order_by(
            HistoryEntry.seq.desc())).first()
        entry.before = {key: value for key, value in entry.before.items() if key not in ("genre", "cover")}
        session.add(entry)
        seq = entry.seq
    access.restore_history(owner, U, seq, HistoryRestore(expected_revision=universe["revision"] + 1))
    restored = access.get_universe(owner, U)
    assert restored["genre"] == ["fantasy", "intrigue"] and restored["cover"] == COVER


def test_library_stops_asking_rules_once_it_is_down(library, actors):
    access, owner = library
    entity(owner, access, "encounter/ogres", "encounter", {"scene_id": "scene/tower", "position": 2, "creatures": [
        {"rules_ref": {"ref": "rules:monster/ogre", "edition_id": "dnd5e-srd-5.2.1"}, "count": 2}]})
    access.rules.unavailable = True
    calls = len(access.rules.calls)
    card = access.library(actors("user/member", campaigns={}))["items"][0]
    assert card["recommended_level"] is None and len(access.rules.calls) - calls == 1


def test_a_copy_made_before_the_withdrawal_cannot_be_published_either(library, actors):
    access, owner = library
    admin = actors("user/admin", campaigns={}, roles=["admin"])
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    member = actors("user/member", campaigns={})
    access.set_sharing(owner, U, "public", copy_allowed=True)
    access.copy_universe(friend, U, "universe/mine")
    access.set_sharing(friend, "universe/mine", "public", copy_allowed=True)
    access.set_sharing(friend, "universe/mine", "public", scenario_id="scenario/rescue")
    access.copy_universe(member, "universe/mine", "universe/third")  # copie d'une copie
    assert [i["id"] for i in access.library(member)["items"]] == ["universe/mine", U]

    access.withdraw(admin, U, True, scenario_id="scenario/rescue")
    assert access.library(member)["items"][0]["scenarios"] == []  # le scénario retiré, même dans la copie
    access.withdraw(admin, U, True)
    page = access.library(member)
    assert page["items"] == [] and page["orphan_scenarios"] == []
    for who, universe in ((friend, "universe/mine"), (member, "universe/third")):
        with failure("conflict"):
            access.set_sharing(who, universe, "public")
        access.set_sharing(who, universe, "people")  # entre personnes choisies : permis
    access.withdraw(admin, U, False)
    access.withdraw(admin, U, False, scenario_id="scenario/rescue")
    access.set_sharing(friend, "universe/mine", "public")
    assert [i["id"] for i in access.library(member)["items"]] == ["universe/mine"]
