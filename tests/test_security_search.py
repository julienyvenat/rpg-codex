from tests.test_search import indexed
from tests.test_access import actors, engine, setup, player, visible, failure
from rpg_codex.domain.schemas import EntityPatch
from rpg_codex.domain.schemas import EntityCreate
from rpg_codex.core.embeddings import HttpEmbeddings
from sqlalchemy import text
import pytest
import httpx
import json

@pytest.mark.parametrize('mode', ['text', 'semantic'])
def test_hidden_field_mutation_does_not_change_search_before_worker(indexed, actors, mode):
    access, worker, owner = indexed
    p = player(actors)
    access.create_entity(owner, visible())
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    worker.run()
    before = access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a', mode=mode)
    access.update_entity(owner, 'universe/coast', 'location/port', EntityPatch(expected_revision=1, body={'en':'GM ONLY EDIT'}))
    after = access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a', mode=mode)
    assert after == before


def test_actor_campaign_alternation_leaves_no_private_temp_corpus(indexed, actors):
    access, worker, owner = indexed
    access.create_entity(owner, visible(body={'en':'OWNER_SECRET'}))
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    worker.run()
    for _ in range(3):
        assert access.search(owner, 'universe/coast', 'OWNER_SECRET')['total'] == 1
        assert access.search(player(actors), 'universe/coast', 'OWNER_SECRET', campaign_ref='campaign/a')['total'] == 0
        assert access.search(player(actors, 'b'), 'universe/coast', 'Public', campaign_ref='campaign/b')['total'] == 0
    if access.repository.engine.dialect.name == 'sqlite':
        with access.repository.engine.connect() as c:
            assert c.execute(text("SELECT name FROM sqlite_temp_master WHERE name LIKE 'codex_visible_%'")).all() == []


def test_hidden_pending_jobs_and_foreign_universe_do_not_influence_public(indexed, actors):
    access, worker, owner = indexed
    access.create_entity(owner, visible())
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    worker.run()
    p = player(actors)
    before = access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a')
    access.create_entity(owner, EntityCreate(id='lore/hidden', universe_id='universe/coast', type='lore', name={'en':'Public '*100}))
    access.create_entity(owner, visible('foreign', universe='island'))
    assert access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a') == before
    worker.run()
    assert access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a') == before


def test_revelation_revoked_search_and_semantic_remove_before_worker(indexed, actors):
    access, worker, owner = indexed
    access.create_entity(owner, visible())
    marker = access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='field', field_path='name')
    worker.run()
    p = player(actors)
    assert access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a')['total'] == 1
    access.revoke_revelation(owner, 'universe/coast', marker['id'], campaign_ref='campaign/a')
    for mode in ('text', 'semantic'):
        result = access.search(p, 'universe/coast', 'Public', campaign_ref='campaign/a', mode=mode)
        assert result['total'] == 0 and not result['index_pending']


def test_external_search_only_sends_query_with_explicit_consent(indexed, actors):
    access, _, owner = indexed
    calls = []
    def respond(request):
        payload = json.loads(request.content)
        calls.append(payload['texts'])
        return httpx.Response(200, json={'model':'remote','vectors':[[1,0] for _ in payload['texts']]})
    provider = HttpEmbeddings('https://embedding.test', model='remote', dimensions=2, transport=httpx.MockTransport(respond))
    access.embeddings = provider
    from rpg_codex.domain.search import IndexWorker
    worker = IndexWorker(access.repository, provider)
    access.create_entity(owner, visible(body={'en':'PRIVATE_LORE'}))
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    worker.run()
    assert calls == []
    with failure('service_unavailable'):
        access.search(player(actors), 'universe/coast', 'query', campaign_ref='campaign/a', mode='semantic')
    assert calls == []
    access.set_embedding_consent(owner, 'universe/coast', True)
    worker.run()
    calls.clear()
    access.search(player(actors), 'universe/coast', 'EXPLICIT_QUERY', campaign_ref='campaign/a', mode='semantic')
    assert calls == [['EXPLICIT_QUERY']]
    access.set_embedding_consent(owner, 'universe/coast', False)
    calls.clear()
    with failure('service_unavailable'):
        access.search(player(actors), 'universe/coast', 'EXPLICIT_QUERY', campaign_ref='campaign/a', mode='semantic')
    worker.reindex('universe/coast')
    worker.run()
    assert calls == []
