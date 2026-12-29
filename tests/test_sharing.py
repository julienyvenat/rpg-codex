"""Partage d'univers, lot 0 (CDC « Partage d'univers, monde partagé et co-création », PU-1 à PU-4, §13).

Un membre qui reçoit un univers le fait jouer à son groupe : il voit le lore, les lieux, les PNJ et les secrets de
l'univers, jamais un scénario ni une quête qui ne lui a pas été partagé à part, ni par REST ni par le MJ IA.
"""
import json

import pytest

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, RelationCreate, UniverseCreate
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_rest import http  # noqa: F401

U = "universe/realm"
OWN, FRIEND, OTHER = "campaign/own", "campaign/friend", "campaign/other"
SECRET_SCENARIO = {"scenario/heist", "act/heist-1", "scene/vault", "clue/key", "encounter/guards"}
SHARED_SCENARIO = {"scenario/rescue", "act/rescue-1", "scene/tower"}


def entity(owner, access, id, type, data=None, **fields):
    access.create_entity(owner, EntityCreate(id=id, universe_id=U, type=type, name={"en": id, "fr": id},
                                             data=data or {}, **fields))


@pytest.fixture
def realm(engine, actors):
    migrate(engine)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors(campaigns={OWN: "gm"})
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                 name={"en": "Realm", "fr": "Royaume"}))
    entity(owner, access, "location/castle", "location", body={"en": "A hidden crypt lies below."})
    entity(owner, access, "npc/king", "npc", visibility="players", field_visibility={"name": "players"})
    for scenario, act, scene in (("heist", "heist-1", "vault"), ("rescue", "rescue-1", "tower")):
        entity(owner, access, f"scenario/{scenario}", "scenario", {"summary": {"en": f"Summary {scenario}", "fr": None}})
        entity(owner, access, f"act/{act}", "act", {"scenario_id": f"scenario/{scenario}", "position": 0})
        entity(owner, access, f"scene/{scene}", "scene", {"act_id": f"act/{act}", "position": 0,
                                                           "location_id": "location/castle"})
    entity(owner, access, "clue/key", "clue", {"scene_id": "scene/vault", "position": 0, "text": {"en": "Key", "fr": None},
                                                "target_entity_ids": ["location/castle"]})
    entity(owner, access, "encounter/guards", "encounter", {"scene_id": "scene/vault", "position": 1, "creatures": [
        {"rules_ref": {"ref": "rules:monster/goblin", "edition_id": "dnd5e-srd-5.2.1"}, "count": 2}]})
    entity(owner, access, "lore/legend", "lore")
    access.create_relation(owner, RelationCreate(id="relation/legend-vault", universe_id=U, source_id="lore/legend",
                                                 target_id="scene/vault", kind="related_to"))
    access.create_relation(owner, RelationCreate(id="relation/king-castle", universe_id=U, source_id="npc/king",
                                                 target_id="location/castle", kind="located_in"))
    return access, owner


def ids(page):
    return {item["id"] for item in page["items"]}


def test_private_by_default_nobody_else_reaches_the_universe(realm, actors):
    access, owner = realm
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    assert access.get_sharing(owner, U) == {"universe_id": U, "level": "private", "recipients": [], "withdrawn": False,
                                            "copy_allowed": False, "scenarios": []}
    assert U not in ids(access.list_universes(friend))
    with failure("not_found"):
        access.get_universe(friend, U)
    with failure("not_found"):
        access.link_campaign(friend, U, FRIEND, version_from="base")
    with failure("not_found"):
        access.get_sharing(friend, U)


def test_recipient_plays_the_universe_without_any_unshared_scenario(realm, actors):
    access, owner = realm
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "people")
    access.add_share_recipient(owner, U, "user/friend")
    access.set_sharing(owner, U, "people", scenario_id="scenario/rescue")
    access.add_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")
    sharing = access.get_sharing(owner, U)
    assert sharing["level"] == "people" and sharing["recipients"] == ["user/friend"]
    assert sharing["scenarios"] == [{"scenario_id": "scenario/rescue", "level": "people", "recipients": ["user/friend"]}]

    # Avant de créer sa campagne : l'univers est dans sa liste, créateur crédité ; seuls les scénarios partagés à part.
    listed = next(item for item in access.list_universes(friend)["items"] if item["id"] == U)
    assert listed["owner_sub"] == owner.sub and listed["shared"] is True
    assert ids(access.list_entities(friend, U, types=["scenario"])) == {"scenario/rescue"}
    with failure("not_found"):
        access.get_entity(friend, U, "scenario/heist")
    with failure("not_found"):
        access.get_entity(friend, U, "location/castle")  # sans campagne : rien d'autre que le catalogue

    access.link_campaign(friend, U, FRIEND, version_from="base")
    full = access.list_entities(friend, U, campaign_ref=FRIEND, limit=200)
    assert not ids(full) & SECRET_SCENARIO and ids(full) >= SHARED_SCENARIO | {"location/castle", "npc/king"}
    castle = access.get_entity(friend, U, "location/castle", campaign_ref=FRIEND, bilingual=True)
    assert castle["body"]["en"] == "A hidden crypt lies below."  # secrets de l'univers : visibles du MJ qui le reçoit (PU-4)
    assert ids(access.list_relations(friend, U, campaign_ref=FRIEND)) == {"relation/king-castle"}
    for hidden in SECRET_SCENARIO:
        with failure("not_found"):
            access.get_entity(friend, U, hidden, campaign_ref=FRIEND)
    assert not ids(access.search(friend, U, "heist", campaign_ref=FRIEND)) & SECRET_SCENARIO
    # Le créateur retouche son scénario non partagé : rien n'est proposé à la campagne de l'ami (MC-15).
    from rpg_codex.domain.schemas import EntityPatch
    access.update_entity(owner, U, "scenario/heist", EntityPatch(expected_revision=1, tags=["final"]))
    access.update_entity(owner, U, "npc/king", EntityPatch(expected_revision=1, tags=["crowned"]))
    assert [c["resource_id"] for c in access.base_updates(friend, U, campaign_ref=FRIEND)["items"]] == ["npc/king"]

    # Le MJ IA de sa campagne, délégué par lui : même séparation.
    access.grant_service(friend, U, "service/gm-agents", FRIEND, ["read"])
    ai = actors("service/gm-agents", campaigns={FRIEND: "gm"})
    assert not ids(access.list_entities(ai, U, campaign_ref=FRIEND, limit=200)) & SECRET_SCENARIO
    with failure("not_found"):
        access.get_entity(ai, U, "scenario/heist", campaign_ref=FRIEND)

    # Ce que l'univers de base garde de ses scénarios ne passe jamais par sa campagne.
    with failure("not_found"):
        access.get_entity(friend, "universe/realm", "scene/vault", campaign_ref=FRIEND)
    with failure("not_found"):
        access.grant_gm(friend, U, "user/friend")  # les réglages restent au créateur


def test_recipient_cannot_change_the_original_and_owner_keeps_settings(realm, actors):
    access, owner = realm
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "people")
    access.add_share_recipient(owner, U, "user/friend")
    access.link_campaign(friend, U, FRIEND, version_from="base")
    from rpg_codex.domain.schemas import EntityPatch
    with failure("not_found"):
        access.update_entity(friend, U, "npc/king", EntityPatch(expected_revision=1, tags=["dead"]))
    # Dans la version de sa campagne, il improvise sans toucher la base (MC-14).
    access.update_entity(friend, U, "npc/king", EntityPatch(expected_revision=1, tags=["dead"]), campaign_ref=FRIEND)
    assert access.get_entity(owner, U, "npc/king")["tags"] == []
    for call in (lambda: access.set_sharing(friend, U, "public"), lambda: access.add_share_recipient(friend, U, "user/x"),
                 lambda: access.list_campaigns(friend, U)):
        with failure("not_found"):
            call()


def test_public_level_and_withdrawal_keep_started_campaigns(realm, actors):
    access, owner = realm
    stranger = actors("user/stranger", campaigns={OTHER: "gm"})
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "public")
    assert U in ids(access.list_universes(stranger))
    assert ids(access.list_entities(stranger, U, types=["scenario"])) == set()  # aucun scénario partagé à part
    access.link_campaign(friend, U, FRIEND, version_from="base")
    access.set_sharing(owner, U, "public", scenario_id="scenario/heist")
    assert ids(access.list_entities(stranger, U, types=["scenario"])) == {"scenario/heist"}
    access.link_campaign(stranger, U, OTHER, version_from="base")
    assert ids(access.list_entities(stranger, U, campaign_ref=OTHER, limit=200)) >= {"scenario/heist", "scene/vault"}
    assert not ids(access.list_entities(stranger, U, campaign_ref=OTHER, limit=200)) & SHARED_SCENARIO

    access.set_sharing(owner, U, "private")  # retrait : plus de nouvelle campagne, les campagnes commencées gardent leur version
    assert U not in ids(access.list_universes(stranger))
    assert "location/castle" in ids(access.list_entities(stranger, U, campaign_ref=OTHER, limit=200))
    newcomer = actors("user/newcomer", campaigns={"campaign/late": "gm"})
    with failure("not_found"):
        access.link_campaign(newcomer, U, "campaign/late", version_from="base")
    access.unlink_campaign(stranger, U, OTHER)
    with failure("not_found"):
        access.list_entities(stranger, U, campaign_ref=OTHER)


def test_players_and_a_gm_playing_elsewhere_only_get_the_player_view(realm, actors):
    access, owner = realm
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "people")
    access.add_share_recipient(owner, U, "user/friend")
    access.link_campaign(friend, U, FRIEND, version_from="base")
    access.reveal(friend, U, "npc/king", FRIEND, scope="all_fields")
    # Le créateur, joueur dans la campagne de son ami : la vue joueur seulement (PU-6).
    seat = actors(owner.sub, campaigns={FRIEND: "player"})
    assert ids(access.list_entities(seat, U, campaign_ref=FRIEND)) == {"npc/king"}
    player = actors("user/player", campaigns={FRIEND: "player"})
    assert ids(access.list_entities(player, U, campaign_ref=FRIEND)) == {"npc/king"}
    with failure("not_found"):
        access.get_entity(player, U, "scenario/heist", campaign_ref=FRIEND)


def test_sharing_validation(realm, actors):
    access, owner = realm
    for call in (lambda: access.set_sharing(owner, U, "everyone"),
                 lambda: access.set_sharing(owner, U, "people", scenario_id="npc/king"),
                 lambda: access.set_sharing(owner, U, "people", scenario_id="act/heist-1"),
                 lambda: access.add_share_recipient(owner, U, "service/gm-agents"),
                 lambda: access.add_share_recipient(owner, U, owner.sub)):
        with failure("validation_error"):
            call()
    with failure("not_found"):
        access.set_sharing(owner, U, "people", scenario_id="scenario/missing")
    access.add_share_recipient(owner, U, "user/friend")
    access.remove_share_recipient(owner, U, "user/friend")
    with failure("not_found"):
        access.remove_share_recipient(owner, U, "user/friend")


def test_base_reads_through_a_shared_campaign_never_load_withheld_rows(realm, actors):
    """Cartes, musique, tables… lisent l'univers de base : le filtre de session retire les éléments retenus."""
    from sqlmodel import select
    from rpg_codex.domain.models import Entity, Relation, ScenarioPosition
    access, owner = realm
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "public")
    access.link_campaign(friend, U, FRIEND, version_from="base")
    with access.repository.transaction() as session:
        access._authorize(session, friend, U, FRIEND, "read")
        assert not {row.id for row in session.exec(select(Entity).where(Entity.universe_id == U))} & SECRET_SCENARIO
        assert not set(session.exec(select(Entity.id).where(Entity.universe_id == U))) & SECRET_SCENARIO
        assert session.get(Entity, {"id": "scene/vault", "universe_id": U}) is None
        assert {row.id for row in session.exec(select(Relation).where(Relation.universe_id == U))} == {"relation/king-castle"}
        assert not {row.entity_id for row in session.exec(select(ScenarioPosition).where(ScenarioPosition.universe_id == U))} \
            & SECRET_SCENARIO
    with access.repository.transaction() as session:  # une autre requête : rien n'est retenu pour le créateur
        assert session.get(Entity, {"id": "scene/vault", "universe_id": U}) is not None


def test_rest_sharing_settings_and_a_recipient_campaign(http):  # noqa: F811
    client, token, access, membership, owner = http
    assert client.put('/api/v1/universes/coast/sharing', json={'level': 'everyone'}).status_code == 422
    assert client.put('/api/v1/universes/coast/sharing', json={'level': 'people'}).json()['level'] == 'people'
    assert client.post('/api/v1/universes/coast/sharing/recipients', json={'user_sub': 'user/friend'}).status_code == 201
    assert client.get('/api/v1/universes/coast/sharing').json()['recipients'] == ['user/friend']
    owner_token = client.headers['Authorization']
    client.headers['Authorization'] = 'Bearer ' + token('user/friend', campaigns={'campaign/f': 'gm'})
    r = client.get('/api/v1/universes')
    assert r.status_code == 200, r.text
    listed = r.json()['items']
    assert [(u['id'], u['owner_sub'], u['shared']) for u in listed] == [('universe/coast', 'user/owner', True)]
    assert client.get('/api/v1/universes/coast/sharing').status_code == 404
    assert client.put('/api/v1/universes/coast/sharing', json={'level': 'public'}).status_code == 404
    r = client.post('/api/v1/universes/coast/campaigns', json={'campaign_ref': 'campaign/f', 'version_from': 'base'})
    assert r.status_code == 201, r.text
    r = client.post('/api/v1/universes/coast/service-grants', json={'service_sub': 'service/gm-agents',
                                                                     'campaign_ref': 'campaign/f', 'operations': ['read']})
    assert r.status_code == 201, r.text
    assert client.get('/api/v1/universes/coast/entities?campaign_ref=campaign/f').status_code == 200
    client.headers['Authorization'] = owner_token
    assert client.delete('/api/v1/universes/coast/sharing/recipients/friend').status_code == 204
    assert client.delete('/api/v1/universes/coast/sharing/recipients/friend').status_code == 404


def test_ai_gm_over_mcp_never_reaches_an_unshared_scenario(http):  # noqa: F811
    from tests.test_mcp import call
    from tests.test_scenarios import hierarchy
    client, token, access, membership, owner = http
    hierarchy(access, owner)  # scenario/light → act/arrival → scene/dock, jamais partagé
    access.set_sharing(owner, "universe/coast", "public")
    friend = token('user/friend', campaigns={'campaign/f': 'gm'})
    client.headers['Authorization'] = 'Bearer ' + friend
    assert client.post('/api/v1/universes/coast/campaigns', json={'campaign_ref': 'campaign/f', 'version_from': 'base'}).status_code == 201
    assert client.post('/api/v1/universes/coast/service-grants', json={
        'service_sub': 'service/gm-agents', 'campaign_ref': 'campaign/f', 'operations': ['read']}).status_code == 201
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents', campaigns={'campaign/f': 'gm'})
    where = {'universe_id': 'universe/coast', 'campaign_ref': 'campaign/f'}
    for name, arguments in (('get_entity', {'entity_id': 'scenario/light'}), ('get_scene', {'scene_id': 'scene/dock'}),
                            ('list_scenes', {'scenario_id': 'scenario/light'})):
        error = call(client, name, {**where, **arguments})
        assert error['isError'] and error['structuredContent']['error']['code'] == 'not_found', (name, error)
    listed = call(client, 'list_entities', where)['structuredContent']
    assert not {item['id'] for item in listed['items']} & {'scenario/light', 'act/arrival', 'scene/dock'}
    found = call(client, 'search_lore', {**where, 'q': 'lighthouse'})['structuredContent']
    assert 'scenario/light' not in json.dumps(found)


def _received(access, owner, actors):
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "people")
    access.add_share_recipient(owner, U, "user/friend")
    access.link_campaign(friend, U, FRIEND, version_from="base")
    return friend


def test_base_tables_naming_a_withheld_scene_stay_hidden(realm, actors):
    """Préparation, propositions de l'IA, journal des écritures, musique : rien d'un scénario non reçu (revue du lot 0)."""
    from rpg_codex.domain.models import MusicTrack, PendingChange, PreparedElement, WriteJournal
    from rpg_codex.domain.preparation import element_id
    access, owner = realm
    friend = _received(access, owner, actors)
    with access.repository.transaction() as session:
        session.add(PreparedElement(id=element_id("scene/vault", "narration", "intro"), universe_id=U, owner_id="scene/vault",
                                    kind="narration", key="intro", text={"en": "The heist vault opens"}, status="ready",
                                    origin="generated", author_sub="service/prep"))
        session.add(PendingChange(id="pending/x1", universe_id=U, resource_id="scenario/heist", resource_kind="entity",
                                  operation="update", base_revision=1, before={"name": {"en": "heist"}},
                                  after={"name": {"en": "heist v2"}}, proposed_by="service/ai"))
        session.add(WriteJournal(universe_id=U, conversation_id="c1", group_id="g1", resource_id="scene/vault",
                                 resource_kind="entity", operation="create", actor_sub=owner.sub))
        session.add(MusicTrack(id="music/abc123abc123", universe_id=U, request_id="music-request/x", asset_ref="asset/1",
                               version=1, version_count=1, title="heist theme", description="heist theme",
                               scene_id="scene/vault", status="kept"))
    # Propositions et journal de la base : réservés à son équipe (lot 2), jamais lus depuis une campagne partagée.
    for attempt in (lambda: access.list_pending_changes(friend, U, campaign_ref=FRIEND),
                    lambda: access.list_conversation_writes(friend, U, campaign_ref=FRIEND)):
        with failure("forbidden"):
            attempt()
    for value in (access.list_prepared_elements(friend, U, campaign_ref=FRIEND),
                  access.list_universe_music(friend, U, campaign_ref=FRIEND)):
        assert not {"heist", "vault"} & set(json.dumps(value, default=str).replace("/", " ").replace('"', " ").split()), value
    assert "heist theme" in json.dumps(access.list_universe_music(owner, U))  # le créateur, lui, voit tout


def test_ai_gm_never_writes_the_original_and_ids_do_not_betray_scenarios(realm, actors):
    from rpg_codex.domain.music import SongCreate
    access, owner = realm
    friend = _received(access, owner, actors)
    access.grant_service(friend, U, "service/gm-agents", FRIEND, ["read", "write"])
    ai = actors("service/gm-agents", campaigns={FRIEND: "gm"})
    with failure("forbidden"):
        access.request_universe_song(ai, U, SongCreate(description="tavern song"), campaign_ref=FRIEND)
    for ident in ("scenario/heist", "scenario/nothing"):  # même réponse : l'id d'un scénario retenu n'est pas réservé
        access.create_entity(friend, EntityCreate(id=ident, universe_id=U, type="scenario", name={"en": "x", "fr": "x"}),
                             campaign_ref=FRIEND)


def test_a_received_campaign_starts_from_the_base_and_keeps_a_revoked_scenario(realm, actors):
    access, owner = realm
    friend = _received(access, owner, actors)
    access.set_sharing(owner, U, "people", scenario_id="scenario/rescue")
    access.add_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")
    assert {c["resource_id"] for c in access.base_updates(friend, U, campaign_ref=FRIEND)["items"]} >= SHARED_SCENARIO
    access.decide_base_updates(friend, U, campaign_ref=FRIEND, resource_ids=sorted(SHARED_SCENARIO), decision="accept")
    access.remove_share_recipient(owner, U, "user/friend", scenario_id="scenario/rescue")  # retrait après coup (PU-16)
    assert access.base_updates(friend, U, campaign_ref=FRIEND)["items"] == []
    assert "scenario/rescue" in ids(access.list_entities(friend, U, campaign_ref=FRIEND, limit=200))
    later = actors("user/friend", campaigns={FRIEND: "gm", "campaign/next": "gm"})
    with failure("forbidden"):
        access.link_campaign(later, U, "campaign/next", version_from=FRIEND)


def test_own_changes_of_a_received_campaign_never_betray_a_withheld_id(realm, actors):
    access, owner = realm
    friend = _received(access, owner, actors)
    for ident in ("scenario/heist", "scenario/nothing"):
        access.create_entity(friend, EntityCreate(id=ident, universe_id=U, type="scenario", name={"en": "x", "fr": "x"}),
                             campaign_ref=FRIEND)
    changes = {c["resource_id"] for c in access.version_changes(friend, U, campaign_ref=FRIEND)["items"]}
    assert changes == {"scenario/heist", "scenario/nothing"}


def test_cocreation_exits_stay_with_the_universe_team(realm, actors):
    """Partage d'univers, lot 2 : propositions, journal, historique, présence et flux en direct ne sortent jamais vers
    un membre qui a reçu l'univers, même quand une proposition nomme un scénario qu'il n'a pas reçu."""
    from rpg_codex.domain.cocreation import PresenceUpdate
    from rpg_codex.domain.repository import DomainError
    from rpg_codex.domain.schemas import RelationPatch
    access, owner = realm
    friend = actors("user/friend", campaigns={FRIEND: "gm"})
    access.set_sharing(owner, U, "people")
    access.add_share_recipient(owner, U, "user/friend")
    access.link_campaign(friend, U, FRIEND, version_from="base")
    access.membership.contributors = frozenset({("user/eve", U)})
    eve = actors("user/eve", campaigns={}, universes={U: "contributor"})
    access.create_entity(eve, EntityCreate(id="scene/traitor", universe_id=U, type="scene", name={"en": "The mayor is the traitor"},
                                           data={"act_id": "act/heist-1", "position": 1, "location_id": "location/castle"}))
    access.update_relation(eve, U, "relation/legend-vault", RelationPatch(expected_revision=1, visibility="players"))
    assert len(access.list_pending_changes(owner, U)["items"]) == 2
    for attempt in (lambda: access.list_pending_changes(friend, U, campaign_ref=FRIEND),
                    lambda: access.list_conversation_writes(friend, U, campaign_ref=FRIEND)):
        with failure("forbidden"):
            attempt()
    for who in (friend, actors("user/friend", campaigns={})):
        for attempt in (lambda: access.list_history(who, U), lambda: access.live_check(who, U),
                        lambda: access.announce_presence(who, U, PresenceUpdate(resource_id=None))):
            with pytest.raises(DomainError):
                attempt()
