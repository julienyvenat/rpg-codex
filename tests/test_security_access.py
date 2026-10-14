from tests.test_access import actors, engine, setup, visible, player, failure
from rpg_codex.domain.schemas import EntityPatch, UniverseCreate
from rpg_codex.domain.models import Revelation
from sqlmodel import Session
from sqlalchemy.exc import IntegrityError
import pytest


def test_service_operation_and_campaign_boundaries(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible())
    service = actors('service/gm-agents')
    access.grant_service(owner, 'universe/coast', service.sub, 'campaign/a', ['read'])
    for campaign in (None, 'campaign/b'):
        with failure('not_found'):
            access.get_entity(service, 'universe/coast', 'location/port', campaign_ref=campaign)
    with failure('not_found'):
        access.reveal(service, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    membership.denied.add((service.sub, 'campaign/a'))
    with failure('forbidden'):
        access.get_entity(service, 'universe/coast', 'location/port', campaign_ref='campaign/a')
    service_player = actors('service/gm-agents', campaigns={'campaign/a': 'player'})
    with failure('not_found'):
        access.get_entity(service_player, 'universe/coast', 'location/port', campaign_ref='campaign/a')


def test_hidden_resources_and_tags_do_not_change_page(setup, actors):
    access, _, owner = setup
    p = player(actors)
    access.create_entity(owner, visible('public'))
    access.reveal(owner, 'universe/coast', 'location/public', 'campaign/a', scope='presence')
    before = access.list_entities(p, 'universe/coast', campaign_ref='campaign/a', limit=1)
    access.create_entity(owner, visible('aaaa', tags=['SECRET'], visibility='gm'))
    assert access.list_entities(p, 'universe/coast', campaign_ref='campaign/a', limit=1) == before
    assert access.list_entities(p, 'universe/coast', campaign_ref='campaign/a', tags=['SECRET'])['total'] == 0
    assert access.list_entities(p, 'universe/coast', campaign_ref='campaign/a', tags=['public'])['total'] == 0


def test_read_claims_and_fail_closed_reveal(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible())
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='presence')
    gm = actors('user/gm')
    access.grant_gm(owner, 'universe/coast', gm.sub, can_edit=True)
    membership.unavailable = True
    with failure('service_unavailable'):
        access.get_entity(gm, 'universe/coast', 'location/port', campaign_ref='campaign/a')
    with failure('service_unavailable'):
        access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    assert access.get_entity(player(actors), 'universe/coast', 'location/port', campaign_ref='campaign/a') == {'id':'location/port','type':'location','lang':'en'}
    with failure('service_unavailable'):
        access.create_universe(owner, UniverseCreate(id='universe/blocked', owner_sub=owner.sub, edition_id='test', name={'en':'x'}))
    with failure('not_found'):
        access.get_universe(owner, 'universe/blocked')


def test_db_rejects_duplicate_and_null_presence(setup):
    access, _, owner = setup
    access.create_entity(owner, visible())
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='presence')
    for path in ('', None):
        with pytest.raises(IntegrityError):
            with Session(access.repository.engine) as session:
                session.add(Revelation(id='revelation/duplicate', universe_id='universe/coast', campaign_ref='campaign/a', resource_id='location/port', scope='presence', field_path=path, revealed_by=owner.sub))
                session.commit()


def test_owner_and_gm_without_grant_read_boundaries(setup, actors):
    access, _, owner = setup
    access.create_entity(owner, visible())
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='presence')
    owner_no_campaign = actors(campaigns={})
    assert access.get_entity(owner_no_campaign, 'universe/coast', 'location/port', campaign_ref='campaign/a')['body']['text'] == 'FIELD_SECRET'
    with failure('forbidden'):
        access.reveal(owner_no_campaign, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    gm = actors('user/no-grant')
    assert access.get_entity(gm, 'universe/coast', 'location/port', campaign_ref='campaign/a') == {'id':'location/port','type':'location','lang':'en'}
    with failure('forbidden'):
        access.update_entity(gm, 'universe/coast', 'location/port', EntityPatch(expected_revision=1, tags=[]), campaign_ref='campaign/a')


def test_global_future_fields_and_visibility_revocation(setup, actors):
    access, _, owner = setup
    p = player(actors)
    access.create_entity(owner, visible())
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    assert 'body' not in access.get_entity(p, 'universe/coast', 'location/port', campaign_ref='campaign/a')
    access.update_entity(owner, 'universe/coast', 'location/port', EntityPatch(expected_revision=1, field_visibility={'body':'players'}))
    result = access.get_entity(p, 'universe/coast', 'location/port', campaign_ref='campaign/a')
    assert result['body']['text'] == 'FIELD_SECRET' and 'name' not in result
    access.update_entity(owner, 'universe/coast', 'location/port', EntityPatch(expected_revision=2, visibility='gm'))
    with failure('not_found'):
        access.get_entity(p, 'universe/coast', 'location/port', campaign_ref='campaign/a')
    assert access.list_entities(p, 'universe/coast', campaign_ref='campaign/a')['total'] == 0
