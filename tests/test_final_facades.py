"""Independent final proof: semantic search stays identical across facades."""
from rpg_codex.core.embeddings import DeterministicEmbeddings
from rpg_codex.domain.search import IndexWorker
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup, visible
from tests.test_rest import http
from tests.test_mcp import call


def test_semantic_rest_mcp_isolation_and_private_update_invariance(http):
    client, token, access, membership, owner = http
    provider = DeterministicEmbeddings(development=True)
    access.embeddings = provider
    access.create_entity(owner, visible('final-port', body={'en': 'GM_FINAL_MARKER'}))
    access.reveal(owner, 'universe/coast', 'location/final-port', 'campaign/a', scope='all_fields')
    access.create_entity(owner, visible('final-secret', visibility='gm'))
    access.create_entity(owner, visible('final-foreign', universe='island'))
    worker = IndexWorker(access.repository, provider)
    worker.run(limit=100)
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player', 'campaign/b': 'player'})
    args = {'universe_id': 'universe/coast', 'q': 'Public', 'mode': 'semantic', 'campaign_ref': 'campaign/a'}
    path = '/api/v1/universes/coast/search'
    params = {key: value for key, value in args.items() if key != 'universe_id'}
    rest = client.get(path, params=params)
    assert rest.status_code == 200, rest.text
    assert rest.json()['total'] == 1
    assert rest.json()['items'][0]['id'] == 'location/final-port'
    assert 'GM_FINAL_MARKER' not in rest.text
    assert call(client, 'search_lore', args)['structuredContent'] == rest.json()
    other = {**args, 'campaign_ref': 'campaign/b'}
    assert call(client, 'search_lore', other)['structuredContent']['total'] == 0
    access.update_entity(owner, 'universe/coast', 'location/final-port', EntityPatch(expected_revision=1, body={'en': 'NEW_GM_FINAL_MARKER'}))
    # Same public results both before and after indexing the private edit.
    assert client.get(path, params=params).json() == rest.json()
    worker.run(limit=100)
    assert call(client, 'search_lore', args)['structuredContent'] == rest.json()
    access.grant_service(owner, 'universe/coast', 'service/gm-agents', 'campaign/a', ['read'])
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents')
    assert not call(client, 'search_lore', args).get('isError')
    access.revoke_service(owner, 'universe/coast', 'service/gm-agents', 'campaign/a')
    revoked = call(client, 'search_lore', args)
    assert revoked['isError'] and revoked['structuredContent']['error']['code'] == 'not_found'
