import os
import time
from fastapi.testclient import TestClient
import pytest

from rpg_codex.core.rules import RulesProvider
from rpg_codex.core.sso import digest
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup, visible
from tests.test_rest import http


def test_studio_shell_private_assets_csp_and_bilingual_access(http):
    client, token, access, membership, owner = http
    assert client.get('/studio', follow_redirects=False).status_code == 303
    cookie = 'studio-session'
    with client.app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), token(), time.time()+300))
    client.cookies.set(client.app.state.sso.settings.cookie, cookie)
    schema=client.get('/api/v1/studio-schema')
    assert schema.status_code==200 and 'NPCData' in schema.json()['schemas']
    # Garde-fous (GF-5) : le formulaire du scénario propose les thèmes sensibles, chacun avec un libellé français.
    themes = schema.json()['schemas']['SensitiveTheme']['properties']
    assert 'sensitive_themes' in schema.json()['schemas']['ScenarioData']['properties']
    script = client.get('/studio/assets/studio.js').text
    for value in themes['theme']['enum'] + themes['treatment']['enum']:
        assert (f"'{value}':" in script or f",{value}:" in script or f"{{{value}:" in script), value
    shell = client.get('/studio')
    assert shell.status_code == 200 and 'Studio' in shell.text
    assert "script-src 'self'" in shell.headers['Content-Security-Policy']
    assert "'unsafe-inline'" not in shell.headers['Content-Security-Policy']
    for file in ('studio.js', 'studio.css'):
        asset = client.get('/studio/assets/' + file)
        assert asset.status_code == 200 and asset.headers['Cache-Control'] == 'no-store'
    full = client.get('/api/v1/universes/coast?view=bilingual').json()
    assert full['name'] == {'en': 'coast', 'fr': None}
    assert client.patch('/api/v1/universes/coast', json={'expected_revision': full['revision'], 'name': {'en': 'Coast', 'fr': 'Côte'}}).status_code == 200
    assert client.get('/api/v1/universes/coast?view=bilingual').json()['name'] == {'en': 'Coast', 'fr': 'Côte'}
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    assert client.get('/api/v1/universes/coast?campaign_ref=campaign/a&view=bilingual').status_code == 403
    context = client.get('/api/v1/universes/coast/studio-context?campaign_ref=campaign/a').json()
    assert context == {'can_edit': False, 'can_reveal': False, 'owner': False, 'co_creator': False, 'full_view': False, 'campaign_version': False,
                       'contributor': False, 'can_propose': False, 'live': False, 'sub': 'user/player', 'creator_sub': 'user/owner'}


def test_preview_is_actual_server_player_projection_and_rechecks_membership(http):
    client, token, access, membership, owner = http
    access.create_entity(owner, visible('port', visibility='players'))
    access.create_entity(owner, visible('private', body={'en': 'PREVIEW_SECRET'}))
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    result = client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/a')
    assert result.status_code == 200 and 'PREVIEW_SECRET' not in result.text
    assert 'field_visibility' not in result.text and 'revision' not in result.text
    preview = result.json()
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    page = client.get('/api/v1/universes/coast/entities?campaign_ref=campaign/a').json()
    assert preview['entities'] == page['items']
    assert client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/a').status_code == 403
    client.headers['Authorization'] = 'Bearer ' + token()
    membership.denied.add(('user/owner', 'campaign/a'))
    assert client.get('/api/v1/universes/coast/preview-player?campaign_ref=campaign/a').status_code == 403


@pytest.mark.skipif(not os.environ.get('CODEX_TEST_RULES_URL'), reason='Real rules origin optional')
def test_rules_reference_options_are_real_bounded_and_editor_only(http):
    client, token, access, membership, owner = http
    access.rules = RulesProvider(os.environ['CODEX_TEST_RULES_URL'], development=True)
    result = client.get('/api/v1/universes/coast/rules-options?type=monster&q=wolf')
    assert result.status_code == 200, result.text
    assert any(row['ref'] == 'rules:monster/wolf' for row in result.json()['items'])
    assert result.json()['attribution'] and len(result.json()['items']) <= 50
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    assert client.get('/api/v1/universes/coast/rules-options?type=monster&campaign_ref=campaign/a').status_code == 403


@pytest.mark.parametrize('overrides', [{'hit_points':30}, {'actions':{'en':[{'name':'Bite revised','text_md':'Revised bite.'}]}}])
def test_typed_npc_partial_overrides_rest_and_mcp_preserve_unset_defaults(http, overrides):
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    value={'type':'npc','id':'npc/rest-guide','universe_id':'universe/coast','name':{'en':'Guide'},
           'data':{'stat_block':{'base':{'ref':'rules:monster/wolf','edition_id':'dnd5e-srd-5.2.1'},'overrides':overrides}}}
    created=client.post('/api/v1/universes/coast/entities',json=value)
    assert created.status_code==201,created.text
    expected={**overrides}
    if 'actions' in expected:
        expected['actions']={**expected['actions'],'fr':None}
    assert created.json()['data']['stat_block']['overrides']==expected
    value['id']='npc/mcp-guide'
    result=call(client,'create_entity',{'universe_id':'universe/coast','entity':value})
    assert not result.get('isError'),result
    assert result['structuredContent']['data']['stat_block']['overrides']==expected
    value['id']='npc/null-refused'
    value['data']['stat_block']['overrides']={'hit_points':None}
    assert client.post('/api/v1/universes/coast/entities',json=value).status_code==422
    assert call(client,'create_entity',{'universe_id':'universe/coast','entity':value})['isError']
