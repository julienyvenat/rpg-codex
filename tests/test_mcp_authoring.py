"""CDC « Créer un univers par chat », lot 0 : outils MCP d'écriture, provenance, versions par élément et erreurs exploitables."""
import json
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import inspect

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.onboarding import OnboardingService
from rpg_codex.domain.pending import PendingDecision
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityPatch, UniverseCreate
from tests.test_access import Membership, actors, engine, setup, visible  # noqa: F401 (fixtures)
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_scenarios import hierarchy, story_entity

U = 'universe/brume'
CONV = 'conv-2026-11-28'


def text(en, fr=None):
    return {'en': en, 'fr': fr}


def ok(result):
    assert not result.get('isError'), json.dumps(result.get('structuredContent'))
    return result['structuredContent']


def error(result):
    assert result.get('isError'), result
    return result['structuredContent']['error']


def entity(type, slug, data=None, **fields):
    return {'id': f'{type}/{slug}', 'universe_id': U, 'type': type, 'name': text(slug.title(), slug.title()),
            'data': data or {}, **fields}


def create(client, value):
    return call(client, 'create_entity', {'universe_id': U, 'entity': value, 'conversation_id': CONV})


def build_universe(client):
    """A complete universe written only through the MCP tools, in the order the creation guide follows."""
    universe = ok(call(client, 'create_universe', {'universe_id': U, 'name': text('Mist Isles', 'Îles des Brumes'),
                                                    'edition_id': 'dnd5e-srd-5.2.1', 'description': text('Foggy archipelago'),
                                                    'conversation_id': CONV}))
    assert universe['owner_sub'] == 'user/owner' and universe['revision'] == 1
    steps = [
        entity('lore', 'origins', {'summary': text('The mist came from the sea.', 'La brume vint de la mer.')}),
        entity('calendar', 'tides', {'era': text('Age of Mist'), 'months': [
            {'id': 'flood', 'name': text('Flood', 'Crue'), 'days': 30}, {'id': 'ebb', 'name': text('Ebb', 'Reflux'), 'days': 28}],
            'weekdays': [text('Moonday', 'Lundi')], 'current_date': {'year': 312, 'month_id': 'ebb', 'day': 3},
            'events': [{'id': 'great-fog', 'name': text('Great Fog'), 'date': {'year': 1}, 'recurring': False}]}),
        entity('location', 'trouville', {'terrain': text('Harbour town'), 'population': 1200}),
        entity('location', 'lighthouse', {'terrain': text('Cliff')}),
        entity('race', 'tidefolk', {'appearance': text('Grey skin'), 'traits': [text('Breathes water')],
                                    'languages': [text('Tidespeech')], 'homeland_id': 'location/trouville'}),
        entity('faction', 'thieves', {'purpose': text('Smuggling', 'Contrebande')}),
        entity('npc', 'keeper', {'role': text('Lighthouse keeper', 'Gardien du phare'), 'race_id': 'race/tidefolk'}),
        entity('item', 'lantern', {'category': 'gear', 'weight_kg': 1.5, 'properties': text('Never goes out')}),
        entity('ability', 'fog-step', {'kind': 'spell', 'effect': text('Step through the mist')}),
        entity('scenario', 'beacon', {'summary': text('Relight the beacon'), 'objectives': [text('Reach the lighthouse')]}),
        entity('act', 'arrival', {'scenario_id': 'scenario/beacon', 'position': 0}),
        entity('scene', 'dock', {'act_id': 'act/arrival', 'position': 0, 'location_id': 'location/trouville',
                                 'npc_ids': ['npc/keeper']}),
    ]
    for value in steps:
        created = ok(create(client, value))
        assert created['id'] == value['id'] and created['revision'] == 1 and created['visibility'] == 'gm'
    ok(call(client, 'create_relation', {'universe_id': U, 'conversation_id': CONV, 'relation': {
        'id': 'relation/keeper-in-lighthouse', 'universe_id': U, 'source_id': 'npc/keeper', 'target_id': 'location/lighthouse',
        'kind': 'located_in'}}))
    return [value['id'] for value in steps]


def test_mcp_client_creates_a_complete_universe_with_ai_provenance(http):
    client, token, access, membership, owner = http
    names = {tool['name'] for tool in client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
             headers={'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}).json()['result']['tools']}
    assert {'get_authoring_schema', 'create_universe', 'update_universe', 'get_entity', 'list_entities', 'create_entity',
            'update_entity', 'delete_entity', 'create_relation', 'update_relation', 'delete_relation', 'reorder_children',
            'get_provenance'} <= names
    guide = ok(call(client, 'get_authoring_schema', {}))
    assert {'race', 'calendar', 'location', 'npc', 'faction', 'item', 'lore', 'scenario'} <= set(guide['entity_types'])
    assert 'RaceData' in guide['schemas'] and 'CalendarData' in guide['schemas'] and guide['conventions']

    ids = build_universe(client)
    page = ok(call(client, 'list_entities', {'universe_id': U, 'limit': 200}))
    assert sorted(row['id'] for row in page['items']) == sorted(ids)
    keeper = ok(call(client, 'get_entity', {'universe_id': U, 'entity_id': 'npc/keeper'}))
    assert keeper['data']['race_id'] == 'race/tidefolk' and keeper['name'] == text('Keeper', 'Keeper')

    for resource_id in (U, 'race/tidefolk', 'relation/keeper-in-lighthouse'):
        provenance = ok(call(client, 'get_provenance', {'universe_id': U, 'resource_id': resource_id}))['provenance']
        assert provenance['created']['origin'] == provenance['updated']['origin'] == 'ai'
        assert provenance['created']['by'] == 'user/owner' and provenance['created']['conversation_id'] == CONV
    # Same validations and result as the Studio: the REST read sees the element written by the AI.
    assert client.get('/api/v1/universes/brume/entities/calendar/tides').json()['data']['current_date']['day'] == 3

    # A manual correction in the Studio keeps the creation provenance and marks the last write as manual.
    assert client.patch('/api/v1/universes/brume/entities/race/tidefolk',
                        json={'expected_revision': 1, 'body': text('Corrected by hand')}).status_code == 200
    provenance = ok(call(client, 'get_provenance', {'universe_id': U, 'resource_id': 'race/tidefolk'}))['provenance']
    assert provenance['created']['origin'] == 'ai' and provenance['updated']['origin'] == 'manual'
    assert provenance['updated']['conversation_id'] is None

    # Enrichment: update, reorder and delete through the chat.
    ok(call(client, 'update_universe', {'universe_id': U, 'patch': {'expected_revision': 1, 'description': text('Rewritten')},
                                        'conversation_id': CONV}))
    ok(create(client, entity('scene', 'tower', {'act_id': 'act/arrival', 'position': 1})))
    reordered = ok(call(client, 'reorder_children', {'universe_id': U, 'request': {'parent_id': 'act/arrival', 'child_type': 'scene',
        'items': [{'id': 'scene/dock', 'position': 1, 'expected_revision': 1},
                  {'id': 'scene/tower', 'position': 0, 'expected_revision': 1}]}}))
    assert [row['id'] for row in reordered['items']] == ['scene/tower', 'scene/dock']
    ok(call(client, 'delete_entity', {'universe_id': U, 'entity_id': 'item/lantern', 'expected_revision': 1}))
    assert error(call(client, 'get_provenance', {'universe_id': U, 'resource_id': 'item/lantern'}))['code'] == 'not_found'


def test_invalid_writes_are_refused_with_actionable_details_and_change_nothing(http):
    client, token, access, membership, owner = http
    build_universe(client)
    before = ok(call(client, 'list_entities', {'universe_id': U, 'limit': 200}))['total']

    def refused(result, code, path, issue=None):
        value = error(result)
        assert value['code'] == code, value
        matches = [item for item in value['details'] if item['path'] == path and (issue is None or item['issue'] == issue)]
        assert matches and all(item['message'] for item in matches), value['details']
        return matches[0]

    # A link to an element of the wrong type.
    found = refused(create(client, entity('npc', 'bad', {'race_id': 'location/trouville'})), 'validation_error',
                    'data.race_id', 'wrong_reference_type')
    assert 'race' in found['message']
    # A link to an element that does not exist yet.
    refused(create(client, entity('scene', 'ghost', {'act_id': 'act/missing', 'position': 5})), 'not_found',
            'data.act_id', 'unknown_reference')
    # Calendar coherence, checked by the same validators as the Studio form.
    found = refused(create(client, entity('calendar', 'bad', {'months': [{'id': 'flood', 'name': text('Flood'), 'days': 30}],
                                                              'current_date': {'year': 1, 'month_id': 'flood', 'day': 31}})),
                    'validation_error', 'entity.data')
    assert 'Day exceeds' in found['message']
    # Id prefix, unknown field and missing field.
    found = refused(create(client, {**entity('race', 'x'), 'id': 'npc/x'}), 'validation_error', 'entity')
    assert "must start with 'race/'" in found['message']
    refused(create(client, entity('location', 'y', {'altitude': 3})), 'validation_error', 'entity.data', 'extra_forbidden')
    # A stored element revalidated by update_entity reports the path inside `data`.
    refused(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'location/trouville',
                                           'patch': {'expected_revision': 1, 'data': {'population': -1}}}),
            'validation_error', 'data.population', 'greater_than_equal')
    refused(call(client, 'create_entity', {'universe_id': U, 'entity': {'universe_id': U, 'type': 'lore', 'name': text('n')}}),
            'validation_error', 'entity.id', 'missing')
    # An id already used, or a position already taken.
    refused(create(client, entity('location', 'trouville')), 'conflict', 'id', 'id_taken')
    refused(create(client, entity('scene', 'clash', {'act_id': 'act/arrival', 'position': 0})), 'conflict', 'data.position',
            'position_taken')
    # Patch data is revalidated as a whole.
    refused(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'race/tidefolk',
                                           'patch': {'expected_revision': 1, 'data': {'homeland_id': 'npc/keeper'}}}),
            'validation_error', 'data.homeland_id', 'wrong_reference_type')
    # Deleting an element still in use says which element to change first.
    found = refused(call(client, 'delete_entity', {'universe_id': U, 'entity_id': 'race/tidefolk', 'expected_revision': 1}),
                    'conflict', 'entity_id', 'still_referenced')
    assert 'npc/keeper' in found['message']
    found = refused(call(client, 'delete_entity', {'universe_id': U, 'entity_id': 'location/lighthouse', 'expected_revision': 1}),
                    'conflict', 'entity_id', 'still_linked')
    assert 'relation/keeper-in-lighthouse' in found['message']
    # A relation kind between the wrong types says which types it links.
    found = refused(call(client, 'create_relation', {'universe_id': U, 'relation': {'id': 'relation/bad', 'universe_id': U,
        'source_id': 'location/trouville', 'target_id': 'npc/keeper', 'kind': 'knows'}}), 'validation_error', 'kind', 'relation_types')
    assert found['message'] == 'A knows relation goes from npc to npc.'
    # Bad conversation id format is reported on the argument itself.
    refused(call(client, 'create_entity', {'universe_id': U, 'entity': entity('lore', 'z'), 'conversation_id': 'bad id!'}),
            'validation_error', 'conversation_id')

    assert ok(call(client, 'list_entities', {'universe_id': U, 'limit': 200}))['total'] == before
    tidefolk = ok(call(client, 'get_entity', {'universe_id': U, 'entity_id': 'race/tidefolk'}))
    assert tidefolk['revision'] == 1 and tidefolk['data']['homeland_id'] == 'location/trouville'


def test_two_writes_on_the_same_element_the_second_is_refused(http):
    client, token, access, membership, owner = http
    build_universe(client)
    first = call(client, 'update_entity', {'universe_id': U, 'entity_id': 'location/trouville',
                                           'patch': {'expected_revision': 1, 'body': text('Written by co-creator A')}})
    second = call(client, 'update_entity', {'universe_id': U, 'entity_id': 'location/trouville',
                                            'patch': {'expected_revision': 1, 'body': text('Written by co-creator B')}})
    assert ok(first)['revision'] == 2
    value = error(second)
    assert value['code'] == 'conflict'
    assert value['details'][0]['issue'] == 'stale_revision' and value['details'][0]['current_revision'] == 2
    assert ok(call(client, 'get_entity', {'universe_id': U, 'entity_id': 'location/trouville'}))['body'] == text('Written by co-creator A')
    stale = error(call(client, 'update_universe', {'universe_id': U, 'patch': {'expected_revision': 9, 'name': text('Other')}}))
    assert stale['code'] == 'conflict' and stale['details'][0]['current_revision'] == 1


def test_concurrent_writes_on_one_element_only_one_wins(setup, actors):
    access, membership, owner = setup
    author = access.as_author('ai', 'race')
    # Créé par l'IA : ses écritures restent directes (un élément corrigé à la main passerait par l'avant / après, lot 5).
    author.create_entity(owner, visible('port'))

    def write(index):
        try:
            author.update_entity(actors(), 'universe/coast', 'location/port',
                                 EntityPatch(expected_revision=1, body={'en': f'writer {index}'}))
            return 'ok'
        except Exception as exception:  # DomainError('conflict') for the loser
            return getattr(exception, 'code', type(exception).__name__)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(write, range(4)))
    assert results.count('ok') == 1 and results.count('conflict') == 3, results
    assert access.get_entity(owner, 'universe/coast', 'location/port')['revision'] == 2


def test_writes_are_refused_outside_the_members_universes(http):
    client, token, access, membership, owner = http
    build_universe(client)
    attempts = [('create_entity', {'universe_id': U, 'entity': entity('lore', 'intruder')}),
                ('update_entity', {'universe_id': U, 'entity_id': 'location/trouville', 'patch': {'expected_revision': 1, 'body': text('x')}}),
                ('delete_entity', {'universe_id': U, 'entity_id': 'lore/origins', 'expected_revision': 1}),
                ('update_universe', {'universe_id': U, 'patch': {'expected_revision': 1, 'name': text('Stolen')}}),
                ('create_relation', {'universe_id': U, 'relation': {'id': 'relation/x', 'universe_id': U, 'source_id': 'npc/keeper',
                                                                    'target_id': 'location/trouville', 'kind': 'knows'}}),
                ('get_entity', {'universe_id': U, 'entity_id': 'npc/keeper'}),
                ('get_provenance', {'universe_id': U, 'resource_id': 'npc/keeper'})]
    stranger = token('user/stranger', campaigns={})
    read_only = token('user/owner', scopes=['codex:read'])
    for bearer, codes in ((stranger, {'not_found'}), (read_only, {'forbidden'})):
        client.headers['Authorization'] = 'Bearer ' + bearer
        for name, arguments in attempts:
            if name in ('get_entity', 'get_provenance') and bearer == read_only:
                ok(call(client, name, arguments))  # reading is allowed with codex:read; only writes need codex:write
                continue
            value = error(call(client, name, arguments))
            assert value['code'] in codes, (name, value)
            assert value['details'] == []  # access refusals stay sealed: no hint about the universe content
    # A service token cannot create a universe for a member.
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents', campaigns={'campaign/a': 'gm'})
    assert error(call(client, 'create_universe', {'universe_id': 'universe/other', 'name': text('x'),
                                                  'edition_id': 'dnd5e-srd-5.2.1'}))['code'] == 'forbidden'
    # Read tools keep their sealed errors, without details.
    client.headers['Authorization'] = 'Bearer ' + token()
    assert error(call(client, 'get_location', {'universe_id': U, 'location_id': 'location/trouville', 'extra': 1}))['details'] == []
    assert ok(call(client, 'list_entities', {'universe_id': U}))['total'] == 12


def test_rest_and_studio_writes_record_manual_provenance(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible('port'))
    hierarchy(access, owner)
    provenance = access.get_provenance(owner, 'universe/coast', 'location/port')['provenance']
    assert provenance['created']['origin'] == 'manual' and provenance['created']['conversation_id'] is None
    assert access.get_provenance(owner, 'universe/coast', 'universe/coast')['provenance']['created']['origin'] == 'manual'
    with_grant = actors('user/player', campaigns={'campaign/a': 'player'})
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    try:
        access.get_provenance(with_grant, 'universe/coast', 'location/port', campaign_ref='campaign/a')
        raise AssertionError('a player must not read provenance')
    except Exception as exception:
        assert getattr(exception, 'code', None) == 'forbidden'


def test_campaign_version_with_provenance_can_be_unlinked(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible('port'))
    access.link_campaign(owner, 'universe/coast', 'campaign/a', version_from='base')
    access.as_author('ai', CONV).update_entity(owner, 'universe/coast', 'location/port',
                                               EntityPatch(expected_revision=1, body={'en': 'Improvised'}), campaign_ref='campaign/a')
    access.unlink_campaign(owner, 'universe/coast', 'campaign/a')
    assert access.get_entity(owner, 'universe/coast', 'location/port')['body'] == {'text': 'FIELD_SECRET', 'content_lang': 'en'}


def test_migration_10_adds_race_calendar_and_provenance_and_keeps_data(engine, actors):
    assert migrate(engine, target_version=9) == 9
    repository = Repository(engine)
    access = AccessService(repository, Membership())
    owner = actors()
    access.create_universe(owner, UniverseCreate(id='universe/coast', owner_sub=owner.sub, edition_id='dnd5e-srd-5.2.1',
                                                 name={'en': 'coast'}))
    access.create_entity(owner, visible('port', visibility='gm'))
    assert 'codex_provenance' not in inspect(engine).get_table_names()
    assert migrate(engine) == 25 and migrate(engine) == 25
    assert 'codex_provenance' in inspect(engine).get_table_names()
    access = AccessService(Repository(engine), Membership())
    assert access.get_entity(owner, 'universe/coast', 'location/port')['revision'] == 1
    assert access.get_provenance(owner, 'universe/coast', 'location/port')['provenance'] is None  # written before tracking
    access.create_entity(owner, visible('tidefolk', type='race', data={'homeland_id': 'location/port'}, field_visibility={}))
    assert access.get_provenance(owner, 'universe/coast', 'race/tidefolk')['provenance']['created']['origin'] == 'manual'


SECRET = 'PRIVATE_INPUT_SECRET'


def test_error_details_never_repeat_keys_or_values_chosen_by_the_caller(http):
    client, token, access, membership, owner = http
    build_universe(client)
    attempts = [
        ('create_entity', {'universe_id': U, 'entity': entity('location', 'k1', {SECRET: 3})}),
        ('create_entity', {'universe_id': U, 'entity': entity('location', 'k2', {'terrain': {'en': 'a', SECRET: 'b'}})}),
        ('create_entity', {'universe_id': U, 'entity': {**entity('lore', 'k3'), 'name': {'en': 'a', SECRET: 'b'}}}),
        ('create_entity', {'universe_id': U, 'entity': {**entity('lore', 'k4'), 'field_visibility': {SECRET: 'bad'}}}),
        ('create_entity', {'universe_id': U, 'entity': {**entity('lore', 'k5'), 'type': SECRET}}),
        ('create_entity', {'universe_id': U, 'entity': entity('lore', 'k6', {'summary': SECRET})}),
        ('update_entity', {'universe_id': U, 'entity_id': 'location/trouville', 'patch': {'expected_revision': 1, 'data': {SECRET: 1}}}),
        ('update_entity', {'universe_id': U, 'entity_id': 'location/trouville', 'patch': {'expected_revision': 1, SECRET: 1}}),
        ('update_universe', {'universe_id': U, 'patch': {'expected_revision': 1, 'name': {SECRET: 'x'}}}),
        ('create_universe', {'universe_id': 'universe/k7', 'name': {'en': 'x', SECRET: 'y'}, 'edition_id': 'dnd5e-srd-5.2.1'}),
        ('create_relation', {'universe_id': U, 'relation': {'id': 'relation/k8', 'universe_id': U, 'source_id': 'npc/keeper',
                                                            'target_id': 'location/trouville', 'kind': SECRET}}),
        ('update_relation', {'universe_id': U, 'relation_id': 'relation/keeper-in-lighthouse',
                             'patch': {'expected_revision': 1, 'field_visibility': {SECRET: 'gm'}, SECRET: 2}}),
        ('reorder_children', {'universe_id': U, 'request': {'parent_id': 'act/arrival', 'child_type': 'scene', 'items': [
            {'id': 'scene/dock', 'position': 0, 'expected_revision': 1, SECRET: 1}]}}),
        ('delete_entity', {'universe_id': U, 'entity_id': 'lore/origins', 'expected_revision': 1, SECRET: 1}),
        ('create_entity', {'universe_id': U, 'entity': entity('lore', 'k9'), 'conversation_id': SECRET + ' !'}),
    ]
    for name, arguments in attempts:
        value = error(call(client, name, arguments))
        assert value['code'] == 'validation_error' and value['details'], (name, value)
        assert SECRET not in json.dumps(value), (name, value)
    assert ok(call(client, 'list_entities', {'universe_id': U, 'limit': 200}))['total'] == 12


def test_every_studio_write_path_records_provenance(setup, actors):
    access, membership, owner = setup
    onboarding = OnboardingService(access)
    onboarding.from_example(owner, UniverseCreate(id='universe/example', owner_sub=owner.sub, edition_id='dnd5e-srd-5.2.1',
                                                  name={'en': 'Example'}))
    page = access.list_entities(owner, 'universe/example', limit=200)['items']
    relations = access.list_relations(owner, 'universe/example', limit=200)['items']
    assert page and relations
    for resource_id in ['universe/example'] + [row['id'] for row in page + relations]:
        provenance = access.get_provenance(owner, 'universe/example', resource_id)['provenance']
        assert provenance is not None and provenance['created']['origin'] == 'manual', resource_id
    onboarding.all_gm_only(owner, 'universe/example')

    # Versions: a campaign version keeps the provenance it copies; promote and accepted base updates sign their writes.
    access.create_entity(owner, visible('port'))
    # Élément écrit à la main : la modification de l'IA attend le créateur (lot 5), qui la confirme.
    proposal = access.as_author('ai', CONV).update_entity(owner, 'universe/coast', 'location/port',
                                                          EntityPatch(expected_revision=1, body={'en': 'AI text'}))
    assert proposal['revision'] == 1 and proposal['pending_change']['status'] == 'pending'
    access.decide_pending_change(owner, 'universe/coast', proposal['pending_change']['id'], PendingDecision(decision='accept'))
    access.link_campaign(owner, 'universe/coast', 'campaign/a', version_from='base')
    copied = access.get_provenance(owner, 'universe/coast', 'location/port', campaign_ref='campaign/a')['provenance']
    assert copied['updated']['origin'] == 'ai' and copied['updated']['conversation_id'] == CONV
    assert access.get_provenance(owner, 'universe/coast', 'universe/coast', campaign_ref='campaign/a')['provenance'] is not None
    access.update_entity(owner, 'universe/coast', 'location/port', EntityPatch(expected_revision=2, body={'en': 'In campaign'}),
                         campaign_ref='campaign/a')
    access.promote(owner, 'universe/coast', campaign_ref='campaign/a', resource_ids=['location/port'])
    promoted = access.get_provenance(owner, 'universe/coast', 'location/port')['provenance']
    assert promoted['created']['origin'] == 'manual'
    assert promoted['updated']['origin'] == 'manual' and promoted['updated']['conversation_id'] is None
    access.create_entity(owner, story_entity('lore', 'news', {}))
    access.decide_base_updates(owner, 'universe/coast', campaign_ref='campaign/a', resource_ids=['lore/news'], decision='accept')
    accepted = access.get_provenance(owner, 'universe/coast', 'lore/news', campaign_ref='campaign/a')['provenance']
    assert accepted['created']['origin'] == 'manual' and accepted['created']['by'] == owner.sub


def test_service_tokens_do_not_learn_which_element_blocks_a_delete(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, visible('port', visibility='gm'))
    access.create_entity(owner, visible('tidefolk', type='race', data={'homeland_id': 'location/port'}, field_visibility={},
                                        visibility='gm'))
    access.grant_service(owner, 'universe/coast', 'service/gm-agents', 'campaign/a', ['write'])
    service = actors('service/gm-agents', campaigns={'campaign/a': 'gm'})
    for who, campaign_ref, named in ((owner, None, True), (service, 'campaign/a', False)):
        try:
            access.delete_entity(who, 'universe/coast', 'location/port', 1, campaign_ref=campaign_ref)
            raise AssertionError('the race still references the location')
        except Exception as exception:
            assert exception.code == 'conflict'
            assert any('race/tidefolk' in value['message'] for value in exception.details) is named


def test_migration_10_keeps_a_populated_version_9_database(engine, actors):
    from sqlalchemy import text as sql
    assert migrate(engine, target_version=9) == 9
    access = AccessService(Repository(engine), Membership())
    owner = actors()
    access.create_universe(owner, UniverseCreate(id='universe/coast', owner_sub=owner.sub, edition_id='dnd5e-srd-5.2.1',
                                                 name={'en': 'coast'}))
    hierarchy(access, owner)
    access.create_entity(owner, visible('port', visibility='gm'))
    access.create_entity(owner, visible('tower', visibility='gm'))
    from rpg_codex.domain.schemas import RelationCreate
    access.create_relation(owner, RelationCreate(id='relation/road', universe_id='universe/coast', source_id='location/port',
                                                 target_id='location/tower', kind='contains'))
    access.link_campaign(owner, 'universe/coast', 'campaign/a', version_from='base')
    tables = ('codex_entity', 'codex_relation', 'codex_scenario_position', 'codex_reserved_id', 'codex_universe',
              'codex_universe_version', 'codex_version_baseline', 'codex_index_job', 'codex_revelation')

    def counts():
        with engine.connect() as connection:
            return {name: connection.execute(sql(f'SELECT COUNT(*) FROM {name}')).scalar() for name in tables}
    before = counts()
    assert migrate(engine) == 25
    assert counts() == before
    if engine.dialect.name == 'sqlite':
        with engine.connect() as connection:
            assert connection.exec_driver_sql('PRAGMA foreign_key_check').fetchall() == []
    access = AccessService(Repository(engine), Membership())
    assert access.get_relation(owner, 'universe/coast', 'relation/road')['revision'] == 1
    access.unlink_campaign(owner, 'universe/coast', 'campaign/a')
    assert counts()['codex_universe_version'] == 0
