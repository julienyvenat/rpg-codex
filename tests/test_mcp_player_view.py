"""MCP `view` argument: a delegated service may read the lore exactly as the campaign's players see it (never more)."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.schemas import EntityPatch
from tests.test_ability import ability
from tests.test_access import actors, engine, setup, visible
from tests.test_mcp import HEADERS, call, rpc
from tests.test_rest import http
from tests.test_scenarios import hierarchy

CAMPAIGN = 'campaign/a'
READ_TOOLS = ('search_lore', 'get_location', 'get_npc', 'get_ability', 'get_scene', 'list_scenes',
              'get_npc_identity',  # identité des PNJ : aperçu joueur (has_portrait seulement)
              'list_maps', 'get_map')  # carte du monde, lot 0 : projection joueur des cartes


@pytest.fixture
def lore(http):
    from rpg_codex.domain.search import IndexWorker
    client, token, access, membership, owner = http
    hierarchy(access, owner)
    for resource in ('scenario/light', 'act/arrival', 'scene/dock'):
        access.update_entity(owner, 'universe/coast', resource, EntityPatch(expected_revision=1, visibility='players'))
        access.reveal(owner, 'universe/coast', resource, CAMPAIGN, scope='all_fields')
    access.create_entity(owner, visible('port', visibility='players', body={'en': 'FIELD_SECRET harbor'}))
    access.reveal(owner, 'universe/coast', 'location/port', CAMPAIGN, scope='all_fields')
    access.create_entity(owner, visible('hidden', visibility='players'))  # visible to players but never revealed
    access.create_entity(owner, visible('vault', visibility='gm', field_visibility={}, name={'en': 'GM_ONLY_NAME'}))
    access.grant_service(owner, 'universe/coast', 'service/gm-agents', CAMPAIGN, ['read'])
    IndexWorker(access.repository).run(limit=100)
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents')
    return client, token, access, membership, owner


def location(client, slug, **extra):
    return call(client, 'get_location', {'universe_id': 'universe/coast', 'location_id': 'location/' + slug,
                                         'campaign_ref': CAMPAIGN} | extra)


def code(result):
    assert result['isError']
    return result['structuredContent']['error']['code']


def test_player_view_projects_revealed_entity_and_hides_everything_else(lore):
    client, token, access, membership, owner = lore
    full = location(client, 'port')['structuredContent']['location']
    assert 'FIELD_SECRET' in json.dumps(full) and 'revision' in full
    projected = location(client, 'port', view='player')['structuredContent']['location']
    assert projected['name']['text'] == 'Public name'
    assert 'body' not in projected and 'FIELD_SECRET' not in json.dumps(projected)
    assert not {'revision', 'visibility', 'field_visibility'} & set(projected)
    # gm entity and a players-visible entity without any revelation both vanish
    assert code(location(client, 'vault', view='player')) == 'not_found'
    assert code(location(client, 'hidden', view='player')) == 'not_found'
    assert not location(client, 'hidden').get('isError') and not location(client, 'vault').get('isError')
    # relations incident to a hidden endpoint do not leak through the player view
    assert 'GM_ONLY_NAME' not in json.dumps(location(client, 'port', view='player'))


def test_player_view_applies_to_every_read_tool(lore):
    client, token, access, membership, owner = lore
    base = {'universe_id': 'universe/coast', 'campaign_ref': CAMPAIGN}
    searched = call(client, 'search_lore', base | {'q': 'harbor', 'view': 'player'})['structuredContent']
    assert [row['id'] for row in searched['items']] == []  # body is not player-visible: no text hit
    searched = call(client, 'search_lore', base | {'q': 'Public', 'view': 'player'})['structuredContent']
    assert [row['id'] for row in searched['items']] == ['location/port']
    assert {row['id'] for row in call(client, 'search_lore', base | {'q': 'harbor'})['structuredContent']['items']} == {'location/port'}
    assert code(call(client, 'get_npc', base | {'npc_id': 'npc/none', 'view': 'player'})) == 'not_found'
    scene = call(client, 'get_scene', base | {'scene_id': 'scene/dock', 'view': 'player'})['structuredContent']
    assert 'revision' not in scene['scene'] and 'revision' in call(client, 'get_scene', base | {'scene_id': 'scene/dock'})['structuredContent']['scene']
    scenes = call(client, 'list_scenes', base | {'scenario_id': 'scenario/light', 'view': 'player'})['structuredContent']
    assert scenes['total'] == 1 and all('revision' not in row for row in scenes['items'])
    access.update_entity(owner, 'universe/coast', 'scene/dock', EntityPatch(expected_revision=2, visibility='gm'))
    assert call(client, 'list_scenes', base | {'scenario_id': 'scenario/light', 'view': 'player'})['structuredContent']['total'] == 0
    assert call(client, 'list_scenes', base | {'scenario_id': 'scenario/light'})['structuredContent']['total'] == 1


def test_default_and_explicit_gm_view_are_the_unchanged_full_view(lore):
    client, token, access, membership, owner = lore
    default = location(client, 'port')
    assert location(client, 'port', view='gm') == default
    assert 'revision' in default['structuredContent']['location']
    assert not location(client, 'vault').get('isError')


def test_player_view_still_requires_delegation_and_current_gm_membership(lore):
    client, token, access, membership, owner = lore
    client.headers['Authorization'] = 'Bearer ' + token('service/table')
    assert code(location(client, 'port', view='player')) == 'not_found'
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents', campaigns={CAMPAIGN: 'player'})
    assert code(location(client, 'port', view='player')) == 'not_found'
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents', scopes=['codex:write'])
    assert code(location(client, 'port', view='player')) == 'forbidden'
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents')
    membership.denied.add(('service/gm-agents', CAMPAIGN))
    assert code(location(client, 'port', view='player')) == 'forbidden'
    client.headers['Authorization'] = 'Bearer garbage'
    assert client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'get_location', 'arguments': {
        'universe_id': 'universe/coast', 'location_id': 'location/port', 'campaign_ref': CAMPAIGN, 'view': 'player'}}},
        headers=HEADERS | dict(client.headers)).status_code == 401


def test_view_never_elevates_a_player(lore):
    client, token, access, membership, owner = lore
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={CAMPAIGN: 'player'})
    plain = location(client, 'port')
    assert location(client, 'port', view='gm') == location(client, 'port', view='player') == plain
    assert 'revision' not in plain['structuredContent']['location']
    assert code(location(client, 'vault', view='gm')) == 'not_found'
    searched = call(client, 'search_lore', {'universe_id': 'universe/coast', 'q': 'harbor', 'campaign_ref': CAMPAIGN, 'view': 'gm'})
    assert searched['structuredContent']['items'] == []


def contract(schema):
    # `title` est ajouté (mcp < 2.4) ou non (mcp >= 2.4) par la bibliothèque : il ne fait pas partie du contrat.
    return {key: value for key, value in schema.items() if key != 'title'}


def test_view_is_a_closed_enum_on_read_tools_only(lore):
    client, token, access, membership, owner = lore
    tools = {row['name']: row for row in rpc(client, 'tools/list')['tools']}
    for name, row in tools.items():
        assert ('view' in row['inputSchema']['properties']) == (name in READ_TOOLS), name
        assert row['inputSchema']['additionalProperties'] is False
    assert contract(tools['get_location']['inputSchema']['properties']['view']) == {'default': 'gm', 'enum': ['gm', 'player'], 'type': 'string'}
    for bad in ('admin', 'PLAYER', '', None, True):
        error = location(client, 'port', view=bad)
        assert code(error) == 'validation_error' and 'admin' not in json.dumps(error['structuredContent'])
    error = call(client, 'reveal', {'universe_id': 'universe/coast', 'resource_id': 'location/port', 'campaign_ref': CAMPAIGN,
                                    'scope': 'presence', 'view': 'player'})
    assert code(error) == 'validation_error'


def test_player_view_does_not_leak_between_concurrent_calls(lore):
    client, token, access, membership, owner = lore
    headers = {'Authorization': 'Bearer ' + token('service/gm-agents')}

    def read(view):
        result = rpc(client, 'tools/call', {'name': 'get_location', 'arguments': {
            'universe_id': 'universe/coast', 'location_id': 'location/port', 'campaign_ref': CAMPAIGN, 'view': view}}, headers=headers)
        assert not result.get('isError')
        return view, 'revision' in result['structuredContent']['location']
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(read, ['player', 'gm'] * 20))
    assert all(full == (view == 'gm') for view, full in results)


def test_player_view_is_the_same_projection_as_rest_preview_player(lore):
    client, token, access, membership, owner = lore
    service = {'Authorization': 'Bearer ' + token('service/gm-agents')}
    preview = client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/a&lang=fr',
                         headers={'Authorization': 'Bearer ' + token()}).json()
    ids = {row['id'] for row in preview['entities']}
    assert 'location/port' in ids and not ids & {'location/vault', 'location/hidden'}
    for row in preview['entities']:
        kind, slug = row['id'].split('/')
        if kind == 'location':
            got = rpc(client, 'tools/call', {'name': 'get_location', 'arguments': {
                'universe_id': 'universe/coast', 'location_id': row['id'], 'campaign_ref': CAMPAIGN, 'lang': 'fr', 'view': 'player'}},
                      headers=service)['structuredContent']['location']
        else:
            got = rpc(client, 'tools/call', {'name': 'get_scene', 'arguments': {
                'universe_id': 'universe/coast', 'scene_id': row['id'], 'campaign_ref': CAMPAIGN, 'lang': 'fr', 'view': 'player'}},
                      headers=service)['structuredContent']['scene'] if kind == 'scene' else None
        if got is not None:
            assert got == row
    for kind in ('location/vault', 'location/hidden'):
        assert code(location(client, kind.split('/')[1], view='player', lang='fr')) == 'not_found'
    # the original (unnarrowed) service stays a full view and is untouched by narrowed copies
    assert AccessService.as_player_view.__doc__ and access._read_as_player is False
    assert 'revision' in location(client, 'port')['structuredContent']['location']


FIELDS = {'data': 'players', 'data.effect': 'players', 'data.usage': 'players', 'data.usage.max_uses': 'players',
          'data.usage.recharge': 'players'}


def get_ability(client, slug, **extra):
    return call(client, 'get_ability', {'universe_id': 'universe/coast', 'ability_id': 'ability/' + slug,
                                        'campaign_ref': CAMPAIGN} | extra)


@pytest.fixture
def abilities(lore):
    client, token, access, membership, owner = lore
    access.create_entity(owner, ability('open', visibility='players', field_visibility=FIELDS, body={'en': 'ABILITY_SECRET'}))
    access.reveal(owner, 'universe/coast', 'ability/open', CAMPAIGN, scope='all_fields')
    access.create_entity(owner, ability('unrevealed', visibility='players', field_visibility=FIELDS))
    access.create_entity(owner, ability('vault', visibility='gm', field_visibility={}))
    return lore


def test_get_ability_player_view_reveals_only_what_players_see(abilities):
    client, token, access, membership, owner = abilities
    full = get_ability(client, 'open')['structuredContent']
    assert 'ABILITY_SECRET' in json.dumps(full) and 'revision' in full and full['data']['cost']
    projected = get_ability(client, 'open', view='player')['structuredContent']
    assert projected['data']['usage']['max_uses'] == 2 and projected['data']['effect']['text']
    assert 'ABILITY_SECRET' not in json.dumps(projected) and 'cost' not in projected['data']
    assert not {'revision', 'visibility', 'field_visibility'} & set(projected)
    # same bytes as the player's own read (no elevation, no divergence)
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={CAMPAIGN: 'player'})
    assert get_ability(client, 'open')['structuredContent'] == projected


def test_get_ability_player_view_gm_only_and_unrevealed_are_not_found(abilities):
    client, token, access, membership, owner = abilities
    for slug in ('vault', 'unrevealed'):
        assert code(get_ability(client, slug, view='player')) == 'not_found'
        assert not get_ability(client, slug).get('isError')
        assert not get_ability(client, slug, view='gm').get('isError')


def test_get_ability_default_and_gm_view_are_unchanged(abilities):
    client, token, access, membership, owner = abilities
    default = get_ability(client, 'open')
    assert get_ability(client, 'open', view='gm') == default and 'revision' in default['structuredContent']
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={CAMPAIGN: 'player'})
    plain = get_ability(client, 'open')
    assert get_ability(client, 'open', view='gm') == get_ability(client, 'open', view='player') == plain
    assert code(get_ability(client, 'vault', view='gm')) == 'not_found'


def test_get_ability_view_schema_is_closed_and_still_checks_delegation(abilities):
    client, token, access, membership, owner = abilities
    tools = {row['name']: row for row in rpc(client, 'tools/list')['tools']}
    props = tools['get_ability']['inputSchema']
    assert contract(props['properties']['view']) == {'default': 'gm', 'enum': ['gm', 'player'], 'type': 'string'}
    assert props['additionalProperties'] is False and 'view' in tools['get_ability']['description']
    for bad in ('admin', 'PLAYER', '', None, True):
        assert code(get_ability(client, 'open', view=bad)) == 'validation_error'
    assert code(get_ability(client, 'open', extra='x')) == 'validation_error'
    client.headers['Authorization'] = 'Bearer ' + token('service/table')
    assert code(get_ability(client, 'open', view='player')) == 'not_found'
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents')
    membership.denied.add(('service/gm-agents', CAMPAIGN))
    assert code(get_ability(client, 'open', view='player')) == 'forbidden'
