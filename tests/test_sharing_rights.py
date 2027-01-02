"""Partage d'univers, lot 1 (CDC « Partage d'univers, monde partagé et co-création », PU-13 à PU-16, §13).

Le créateur reste crédité partout ; une copie à soi n'existe que s'il l'autorise ; ses améliorations sont proposées aux
copies comme aux campagnes, jamais appliquées d'office ; retirer le partage ne touche ni campagne ni copie déjà faites.
"""
from sqlalchemy import inspect

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.schemas import EntityCreate, EntityPatch
from tests.test_access import Membership, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_sharing import FRIEND, OTHER, SECRET_SCENARIO, SHARED_SCENARIO, U, _received, ids, realm  # noqa: F401
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_sharing import actors  # noqa: F401 (fixture)

COPY = "universe/friend-realm"


def _share_with_friend(access, owner, *, copy_allowed=True, rescue=True):
    access.set_sharing(owner, U, "people", copy_allowed=copy_allowed)
    access.add_share_recipient(owner, U, "user/friend")
    if rescue:
        access.set_sharing(owner, U, "people", scenario_id="scenario/rescue")
        access.add_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")


def _copy(access, friend, new_id=COPY):
    return access.copy_universe(friend, U, new_id)


def _revisions(access, owner):
    return {item["id"]: item["revision"] for item in access.list_entities(owner, U, limit=200)["items"]}


def test_copy_is_refused_unless_the_creator_allows_it(realm, actors):
    access, owner = realm
    friend = actors("user/friend")
    stranger = actors("user/stranger")
    assert access.get_sharing(owner, U)["copy_allowed"] is False
    with failure("not_found"):
        _copy(access, friend)  # univers privé : il n'existe pas pour lui
    _share_with_friend(access, owner, copy_allowed=False)
    with failure("forbidden"):
        _copy(access, friend)
    with failure("not_found"):
        _copy(access, stranger)
    with failure("forbidden"):
        _copy(access, owner)  # le créateur n'a pas à se copier
    access.set_sharing(owner, U, "people", copy_allowed=True)
    assert access.get_sharing(owner, U)["copy_allowed"] is True
    with failure("not_found"):
        _copy(access, stranger)  # autorisée, mais seulement pour qui reçoit l'univers
    assert _copy(access, friend)["id"] == COPY


def test_copy_setting_validation(realm):
    access, owner = realm
    with failure("validation_error"):
        access.set_sharing(owner, U, "people", copy_allowed="yes")
    with failure("validation_error"):
        access.set_sharing(owner, U, "people", scenario_id="scenario/rescue", copy_allowed=True)
    access.set_sharing(owner, U, "people", copy_allowed=True)
    assert access.set_sharing(owner, U, "public")["copy_allowed"] is True  # le niveau change, pas la permission
    assert access.get_sharing(owner, U)["copy_allowed"] is True


def test_allowed_copy_is_the_members_own_universe_without_unreceived_scenarios(realm, actors):
    access, owner = realm
    friend = actors("user/friend")
    _share_with_friend(access, owner)
    before = _revisions(access, owner)
    copy = _copy(access, friend)
    assert copy["owner_sub"] == friend.sub and copy["creator_sub"] == owner.sub and copy["copied_from"] == U
    assert copy["name"] == {"en": "Realm", "fr": "Royaume"}
    # Nouvel univers de base : sa fiche et sa planche de référence sont en file (direction artistique, lot 2).
    from tests.test_preparation import preparer
    queued = access.task_queue(preparer(actors), kind="art_direction", limit=50)["items"]
    assert [(t["target_id"], t["reason"]) for t in queued if t["universe_id"] == COPY] == [(COPY, "copy")]

    content = access.list_entities(friend, COPY, limit=200)
    assert not ids(content) & SECRET_SCENARIO
    assert ids(content) >= SHARED_SCENARIO | {"location/castle", "npc/king", "lore/legend"}
    assert ids(access.list_relations(friend, COPY)) == {"relation/king-castle"}
    assert not ids(access.search(friend, COPY, "heist")) & SECRET_SCENARIO
    for hidden in SECRET_SCENARIO:
        with failure("not_found"):
            access.get_entity(friend, COPY, hidden)

    # Il en est le créateur : il l'édite, et l'original ne bouge pas ; l'auteur d'origine reste crédité.
    access.update_entity(friend, COPY, "npc/king", EntityPatch(expected_revision=1, tags=["mine"]))
    access.create_entity(friend, EntityCreate(id="npc/queen", universe_id=COPY, type="npc", name={"en": "Q", "fr": "Q"}))
    assert _revisions(access, owner) == before
    assert "npc/queen" not in ids(access.list_entities(owner, U, limit=200))
    assert access.get_universe(friend, COPY)["creator_sub"] == owner.sub
    listed = next(item for item in access.list_universes(friend)["items"] if item["id"] == COPY)
    assert listed["owner_sub"] == friend.sub
    # L'original reste réglé par son seul créateur ; la copie par le sien.
    with failure("not_found"):
        access.get_sharing(friend, U)
    with failure("not_found"):
        access.get_universe(owner, COPY)
    assert access.get_sharing(friend, COPY)["level"] == "private"
    with failure("conflict"):
        _copy(access, friend)  # l'id est pris


def test_copy_of_a_copy_still_credits_the_original_creator(realm, actors):
    access, owner = realm
    friend = actors("user/friend")
    other = actors("user/other")
    _share_with_friend(access, owner)
    _copy(access, friend)
    access.set_sharing(friend, COPY, "people", copy_allowed=True)
    access.add_share_recipient(friend, COPY, "user/other")
    second = access.copy_universe(other, COPY, "universe/other-realm")
    assert second["owner_sub"] == other.sub and second["creator_sub"] == owner.sub and second["copied_from"] == COPY
    assert not ids(access.list_entities(other, "universe/other-realm", limit=200)) & SECRET_SCENARIO


def test_creator_is_credited_in_a_shared_campaign(realm, actors):
    access, owner = realm
    friend = _received(access, owner, actors)
    assert access.get_universe(friend, U, campaign_ref=FRIEND)["creator_sub"] == owner.sub
    player = actors("user/player", campaigns={FRIEND: "player"})
    assert access.get_universe(player, U, campaign_ref=FRIEND)["creator_sub"] == owner.sub
    assert access.studio_context(friend, U, campaign_ref=FRIEND)["creator_sub"] == owner.sub
    assert access.get_universe(owner, U)["creator_sub"] == owner.sub


def test_improvements_are_proposed_to_a_copy_never_applied(realm, actors):
    access, owner = realm
    friend = actors("user/friend")
    _share_with_friend(access, owner)
    _copy(access, friend)
    assert access.copy_updates(friend, COPY)["items"] == []

    access.update_entity(owner, U, "npc/king", EntityPatch(expected_revision=1, tags=["crowned"]))
    access.update_entity(owner, U, "scenario/heist", EntityPatch(expected_revision=1, tags=["final"]))  # non reçu
    access.update_entity(owner, U, "lore/legend", EntityPatch(expected_revision=1, tags=["old"]))
    proposed = {c["resource_id"]: c for c in access.copy_updates(friend, COPY)["items"]}
    assert set(proposed) == {"npc/king", "lore/legend"} and not proposed["npc/king"]["conflict"]
    assert access.get_entity(friend, COPY, "npc/king")["tags"] == []  # rien d'appliqué d'office
    with failure("not_found"):
        access.copy_updates(owner, COPY)  # la copie n'est pas l'affaire du créateur
    with failure("not_found"):
        access.copy_updates(owner, U)

    # Un élément que la copie a aussi modifié : le conflit est annoncé.
    access.update_entity(friend, COPY, "lore/legend", EntityPatch(expected_revision=1, tags=["mine"]))
    assert {c["resource_id"]: c["conflict"] for c in access.copy_updates(friend, COPY)["items"]} == {
        "npc/king": False, "lore/legend": True}

    accepted = access.decide_copy_updates(friend, COPY, resource_ids=["npc/king"], decision="accept")
    assert accepted["resource_ids"] == ["npc/king"]
    assert access.get_entity(friend, COPY, "npc/king")["tags"] == ["crowned"]
    access.decide_copy_updates(friend, COPY, resource_ids=["lore/legend"], decision="decline")
    assert access.get_entity(friend, COPY, "lore/legend")["tags"] == ["mine"]  # sa version est gardée
    assert access.copy_updates(friend, COPY)["items"] == []  # traitées : plus proposées tant que la base ne change pas
    with failure("not_found"):
        access.decide_copy_updates(friend, COPY, resource_ids=["npc/king"], decision="accept")
    with failure("validation_error"):
        access.decide_copy_updates(friend, COPY, resource_ids=["npc/king"], decision="maybe")
    access.update_entity(owner, U, "lore/legend", EntityPatch(expected_revision=2, tags=["older"]))
    assert [c["resource_id"] for c in access.copy_updates(friend, COPY)["items"]] == ["lore/legend"]
    assert "scenario/heist" not in ids(access.list_entities(friend, COPY, limit=200))


def test_a_scenario_received_later_is_proposed_to_the_copy(realm, actors):
    access, owner = realm
    friend = actors("user/friend")
    _share_with_friend(access, owner, rescue=False)
    _copy(access, friend)
    assert "scenario/rescue" not in ids(access.list_entities(friend, COPY, limit=200))
    access.set_sharing(owner, U, "people", scenario_id="scenario/rescue")
    access.add_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")
    assert {c["resource_id"] for c in access.copy_updates(friend, COPY)["items"]} >= SHARED_SCENARIO
    assert not {c["resource_id"] for c in access.copy_updates(friend, COPY)["items"]} & SECRET_SCENARIO
    access.decide_copy_updates(friend, COPY, resource_ids=sorted(SHARED_SCENARIO), decision="accept")
    assert SHARED_SCENARIO <= ids(access.list_entities(friend, COPY, limit=200))


def test_withdrawal_keeps_a_campaign_in_progress_untouched(realm, actors):
    """CDC §13 : un retrait de partage ne modifie pas une campagne en cours."""
    access, owner = realm
    friend = _received(access, owner, actors)
    access.set_sharing(owner, U, "people", scenario_id="scenario/rescue")
    access.add_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")
    access.decide_base_updates(friend, U, campaign_ref=FRIEND, resource_ids=sorted(SHARED_SCENARIO), decision="accept")

    def snapshot():
        entities = access.list_entities(friend, U, campaign_ref=FRIEND, limit=200)["items"]
        return ({(item["id"], item["revision"]) for item in entities},
                ids(access.list_relations(friend, U, campaign_ref=FRIEND)),
                access.base_updates(friend, U, campaign_ref=FRIEND)["items"],
                access.get_universe(friend, U, campaign_ref=FRIEND)["creator_sub"])

    before = snapshot()
    assert SHARED_SCENARIO <= {identifier for identifier, _ in before[0]}
    access.set_sharing(owner, U, "people", copy_allowed=True)
    access.remove_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")
    assert snapshot() == before
    access.remove_share_recipient(owner, U, "user/friend")
    access.set_sharing(owner, U, "private")
    assert snapshot() == before
    # Il reste le MJ de sa campagne : il y improvise comme avant.
    access.create_entity(friend, EntityCreate(id="npc/innkeeper", universe_id=U, type="npc", name={"en": "I", "fr": "I"}),
                         campaign_ref=FRIEND)
    assert "npc/innkeeper" in ids(access.list_entities(friend, U, campaign_ref=FRIEND, limit=200))


def test_withdrawal_keeps_a_copy_already_made(realm, actors):
    access, owner = realm
    friend = actors("user/friend")
    _share_with_friend(access, owner)
    _copy(access, friend)
    before = _revisions(access, owner)
    held = {item["id"] for item in access.list_entities(friend, COPY, limit=200)["items"]}
    access.set_sharing(owner, U, "people", copy_allowed=False)
    access.remove_share_recipient(owner, U, "user/friend")
    access.set_sharing(owner, U, "private")
    assert {item["id"] for item in access.list_entities(friend, COPY, limit=200)["items"]} == held
    access.update_entity(friend, COPY, "npc/king", EntityPatch(expected_revision=1, tags=["still mine"]))
    # L'univers n'est plus reçu : rien à proposer, et pas de nouvelle copie.
    access.update_entity(owner, U, "npc/king", EntityPatch(expected_revision=1, tags=["crowned"]))
    assert access.copy_updates(friend, COPY)["items"] == []
    with failure("not_found"):
        access.decide_copy_updates(friend, COPY, resource_ids=["npc/king"], decision="accept")
    with failure("not_found"):
        access.copy_universe(friend, U, "universe/second")
    assert _revisions(access, owner)["npc/king"] == before["npc/king"] + 1  # seul le créateur a touché l'original


def test_schema_28_adds_copy_permission_and_tables(engine):  # noqa: F811
    assert migrate(engine, target_version=27) == 27
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at)"
                                   " VALUES ('universe/old', 'user/o', 'dnd5e-srd-5.2.1', '{}', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_share (universe_id, resource_id, level, updated_at)"
                                   " VALUES ('universe/old', '', 'public', '2026-01-01')")
    assert migrate(engine) == 36 == current_version(engine) and migrate(engine) == 36
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        assert {"codex_universe_copy", "codex_copy_baseline"} <= tables
        assert connection.exec_driver_sql("SELECT copy_allowed FROM codex_share").scalars().all() == [0]


def test_rest_copy_and_updates(http):  # noqa: F811
    client, token, access, membership, owner = http
    base = '/api/v1/universes/coast'
    assert client.put(base + '/sharing', json={'level': 'people', 'copy_allowed': 'yes'}).status_code == 422
    assert client.put(base + '/sharing', json={'level': 'people', 'copy_allowed': True}).json()['copy_allowed'] is True
    assert client.post(base + '/sharing/recipients', json={'user_sub': 'user/friend'}).status_code == 201
    assert client.get(base + '/sharing').json()['copy_allowed'] is True
    assert client.get(base).json()['creator_sub'] == 'user/owner'
    owner_token = client.headers['Authorization']
    client.headers['Authorization'] = 'Bearer ' + token('user/friend')
    assert client.post(base + '/copies', json={'id': 'universe/mine'}).status_code == 201
    assert client.post(base + '/copies', json={'id': 'universe/mine'}).status_code == 409
    assert client.post(base + '/copies', json={'id': 'mine'}).status_code == 422
    mine = client.get('/api/v1/universes/mine').json()
    assert (mine['creator_sub'], mine['copied_from'], mine['owner_sub']) == ('user/owner', 'universe/coast', 'user/friend')
    assert client.get('/api/v1/universes/mine/copy-updates').json()['items'] == []
    assert client.post('/api/v1/universes/mine/copy-updates', json={'resource_ids': ['npc/x'], 'decision': 'accept'}).status_code == 404
    client.headers['Authorization'] = owner_token
    assert client.get('/api/v1/universes/mine/copy-updates').status_code == 404


def test_a_co_creator_can_copy_and_the_copy_keeps_neither_history_nor_pending_proposals(realm, actors):
    access, owner = realm
    cora, eve = actors("user/cora", campaigns={}, universes={U: "co_creator"}, name="Cora"), \
        actors("user/eve", campaigns={}, universes={U: "contributor"}, name="Eve")
    access.membership.co_creators = frozenset({("user/cora", U)})
    access.membership.contributors = frozenset({("user/eve", U)})
    _share_with_friend(access, owner)
    access.add_share_recipient(owner, U, "user/cora")
    access.update_entity(cora, U, "npc/king", EntityPatch(expected_revision=1, tags=["crowned"]))
    access.update_entity(eve, U, "npc/king", EntityPatch(expected_revision=2, tags=["eve"]))  # reste une proposition
    assert access.list_history(owner, U)["items"] and access.list_pending_changes(owner, U)["items"]

    copy = access.copy_universe(cora, U, "universe/cora-realm")
    assert copy["owner_sub"] == "user/cora" and copy["creator_sub"] == owner.sub
    assert access.get_entity(cora, "universe/cora-realm", "npc/king")["tags"] == ["crowned"]
    assert access.list_history(cora, "universe/cora-realm")["items"] == []
    assert access.list_pending_changes(cora, "universe/cora-realm")["items"] == []
