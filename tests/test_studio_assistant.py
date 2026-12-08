"""CDC « Créer un univers par chat », lot 7 (UC-1) : IA intégrée au Studio avec la clé du membre.

Le codex relaie à rpg-gm-agents le message du créateur ou d'un co-créateur invité, avec le jeton du membre et sa clé ;
aucune clé de la plateforme ; personne d'autre ne peut s'en servir ; la clé n'est ni journalisée ni renvoyée."""
import json
import logging

import httpx
import pytest

from rpg_codex.core.assistant import StudioAssistant
from tests.test_access import Membership, actors, engine, failure, setup  # noqa: F401 (fixtures)
from tests.test_rest import http  # noqa: F401 (fixture)

KEY = 'sk-or-v1-member-secret-key'
CO = 'user/cora'


def body(**over):
    return {'conversation_id': 'studio-1', 'lang': 'fr', 'provider': 'openrouter', 'model': 'openrouter/auto',
            'api_key': KEY, 'messages': [{'role': 'user', 'content': 'Ajoute une guilde de voleurs.'}]} | over


@pytest.fixture
def gm(http):
    client = http[0]
    seen = []
    replies = []

    def handler(request):
        seen.append(request)
        return replies.pop(0) if replies else httpx.Response(200, json={
            'reply': 'La guilde est créée.', 'writes': [{'tool': 'creator_create_entity', 'ok': True}],
            'stopped': None, 'request_id': 'x'})
    client.app.state.studio_assistant = StudioAssistant('http://127.0.0.1:9', development=True,
                                                        transport=httpx.MockTransport(handler))
    return seen, replies


def test_creator_message_goes_to_gm_agents_with_the_member_token_and_key(http, gm, caplog):
    client, token, *_ = http
    seen, _ = gm
    caplog.set_level(logging.DEBUG)
    r = client.post('/api/v1/universes/coast/assistant', json=body())
    assert r.status_code == 200, r.text
    assert r.json() == {'reply': 'La guilde est créée.', 'writes': [{'tool': 'creator_create_entity', 'ok': True}],
                        'stopped': None}
    (request,) = seen
    assert str(request.url) == 'http://127.0.0.1:9/api/v1/studio/assistant'
    assert request.headers['Authorization'] == client.headers['Authorization']  # le jeton du membre, pas du service
    sent = json.loads(request.content)
    assert sent['universe_id'] == 'universe/coast' and sent['api_key'] == KEY and sent['provider'] == 'openrouter'
    assert sent['conversation_id'] == 'studio-1' and sent['messages'][0]['content'] == 'Ajoute une guilde de voleurs.'
    assert KEY not in caplog.text


def test_invited_co_creator_may_use_it_but_not_a_gm_a_player_or_a_service(http, gm):
    client, token, access, membership, owner = http
    seen, _ = gm
    membership.co_creators = frozenset({(CO, 'universe/coast')})
    r = client.post('/api/v1/universes/coast/assistant', json=body(),
                    headers={'Authorization': 'Bearer ' + token(CO, campaigns={}, universes={'universe/coast': 'co_creator'})})
    assert r.status_code == 200, r.text
    for who in (token('user/mj', campaigns={'campaign/a': 'gm'}), token('user/player', campaigns={'campaign/a': 'player'}),
                token('user/eve', campaigns={}), token('service/gm-agents', scopes=['codex:read', 'codex:write'])):
        r = client.post('/api/v1/universes/coast/assistant', json=body(), headers={'Authorization': 'Bearer ' + who})
        assert r.status_code in (403, 404), r.text
    assert len(seen) == 1


def test_member_key_rejected_and_gm_agents_failures_are_reported_without_the_key(http, gm):
    client, *_ = http
    seen, replies = gm
    replies.append(httpx.Response(422, json={'error': {'code': 'validation_error', 'message': 'x',
                                                       'details': [{'code': 'member_key_rejected'}]}}))
    r = client.post('/api/v1/universes/coast/assistant', json=body())
    assert r.status_code == 422 and r.json()['error']['code'] == 'member_key_rejected' and KEY not in r.text
    for reply in (httpx.Response(503, json={'error': {'code': 'service_unavailable'}}),
                  httpx.Response(200, json={'reply': 3, 'writes': [], 'stopped': None}),
                  httpx.Response(200, content=b'not json')):
        replies.append(reply)
        r = client.post('/api/v1/universes/coast/assistant', json=body())
        assert r.status_code == 503 and r.json()['error']['code'] == 'assistant_unavailable'


def test_not_configured_and_invalid_body_never_reach_gm_agents(http, gm):
    client, *_ = http
    seen, _ = gm
    r = client.post('/api/v1/universes/coast/assistant', json=body(provider='platform'))
    assert r.status_code == 422 and KEY not in r.text
    r = client.post('/api/v1/universes/coast/assistant', json=body(messages=[]))
    assert r.status_code == 422
    client.app.state.studio_assistant = None
    r = client.post('/api/v1/universes/coast/assistant', json=body())
    assert r.status_code == 503 and r.json()['error']['code'] == 'assistant_unavailable'
    assert not seen


def test_gm_agents_origin_must_be_https_outside_development():
    with pytest.raises(ValueError):
        StudioAssistant('http://gm-agents:8080')
    with pytest.raises(ValueError):
        StudioAssistant('https://gm-agents.test/api')
    assert StudioAssistant('https://gm-agents.test/').origin == 'https://gm-agents.test'


def test_member_provider_rate_limit_and_busy_member_have_their_own_codes(http, gm):
    client, *_ = http
    seen, replies = gm
    replies.append(httpx.Response(503, json={'error': {'code': 'service_unavailable', 'message': 'x',
                                                       'details': [{'code': 'llm_rate_limited'}]}}))
    r = client.post('/api/v1/universes/coast/assistant', json=body())
    assert r.status_code == 429 and r.json()['error']['code'] == 'member_rate_limited'
    replies.append(httpx.Response(429, json={'error': {'code': 'rate_limited', 'message': 'x',
                                                       'details': [{'code': 'assistant_busy'}]}}))
    r = client.post('/api/v1/universes/coast/assistant', json=body())
    assert r.status_code == 429 and r.json()['error']['code'] == 'assistant_busy'


def test_dashboard_rules_version_follows_the_map_gaps(http):
    client, *_ = http
    assert client.get('/api/v1/universes/coast/dashboard').json()['rules']['version'] == 2
