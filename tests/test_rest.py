import json
import sqlite3
import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlmodel import Session

from rpg_codex.api.app import create_app
from rpg_codex.config import Settings
from rpg_codex.core.sso import csrf, digest
from rpg_codex.domain.search import IndexWorker
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup, visible
from tests.test_scenarios import hierarchy


@pytest.fixture
def http(setup, tmp_path):
    access, membership, owner = setup
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid='rest-key', alg='RS256', use='sig')
    jwks = tmp_path / 'rest-jwks.json'
    jwks.write_text(json.dumps({'keys': [public]}))
    app = create_app(Settings(data_dir=tmp_path, development=True, issuer='urn:rpg:dev:local', jwks_file=jwks), access_service=access)
    def token(subject='user/owner', scopes=None, campaigns=None, lifetime=300, roles=None, **extra):
        now = int(time.time())
        claims = dict(iss='urn:rpg:dev:local', aud='rpg-codex', sub=subject, iat=now, nbf=now, exp=now+lifetime,
                      jti=str(uuid4()), token_use='service' if subject.startswith('service/') else 'user',
                      scope=scopes if scopes is not None else ['codex:read', 'codex:write', 'codex:reveal'],
                      roles=roles or (['service'] if subject.startswith('service/') else ['user']),
                      campaigns=campaigns if campaigns is not None else {'campaign/a': 'gm', 'campaign/b': 'gm'}, **extra)
        return jwt.encode(claims, key, algorithm='RS256', headers={'kid': 'rest-key', 'typ': 'at+jwt'})
    with TestClient(app, base_url='http://localhost') as client:
        client.headers['Authorization'] = 'Bearer ' + token()
        yield client, token, access, membership, owner


def test_rest_crud_pagination_projection_campaigns_and_revisions(http):
    client, token, access, membership, owner = http
    value = visible('port', visibility='players', body={'en': 'Harbor lore', 'fr': None})
    r = client.post('/api/v1/universes/coast/entities', json=value.model_dump())
    assert r.status_code == 201, r.text
    assert r.json()['visibility'] == 'players'
    assert client.get('/api/v1/universes/coast/entities/location/port?lang=fr').json()['name']['content_lang'] == 'en'
    assert client.patch('/api/v1/universes/coast/entities/location/port', json={'expected_revision': 1, 'body': {'en': 'Changed'}}).status_code == 200
    assert client.patch('/api/v1/universes/coast/entities/location/port', json={'expected_revision': 1, 'body': {'en': 'stale'}}).status_code == 409
    revelation = client.post('/api/v1/universes/coast/revelations', json={'resource_id': 'location/port', 'campaign_ref': 'campaign/a', 'scope': 'all_fields'})
    assert revelation.status_code == 201, revelation.text
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player', 'campaign/b': 'player'})
    page = client.get('/api/v1/universes/coast/entities?campaign_ref=campaign/a&limit=1').json()
    assert page['total'] == 1 and page['items'][0]['name']['text'] == 'Public name'
    assert 'revision' not in page['items'][0] and 'field_visibility' not in page['items'][0]
    assert client.get('/api/v1/universes/coast/entities?campaign_ref=campaign/b').json()['total'] == 0
    assert client.get('/api/v1/universes/island/entities/location/port?campaign_ref=campaign/b').status_code == 404
    assert client.get('/api/v1/universes/coast/entities/location/port?campaign_ref=campaign/a&view=bilingual').status_code == 403
    assert client.patch('/api/v1/universes/coast/entities/location/port?campaign_ref=campaign/a', json={'expected_revision': 2, 'visibility': 'gm'}).status_code == 403
    client.headers['Authorization'] = 'Bearer ' + token()
    rid = revelation.json()['id'].split('/')[1]
    assert client.delete(f'/api/v1/universes/coast/revelations/{rid}?campaign_ref=campaign/a').status_code == 204
    assert client.delete('/api/v1/universes/coast/entities/location/port?expected_revision=2').status_code == 204
    assert client.get('/api/v1/universes/coast/entities/location/port').status_code == 404


def test_rest_strict_inputs_uniform_errors_and_current_membership(http):
    client, token, access, membership, owner = http
    for path in ('/api/v1/missing', '/api/v1/universes/coast?lang=es', '/api/v1/universes?limit=1.0',
                 '/api/v1/universes?limit=0', '/api/v1/universes?offset=-1', '/api/v1/universes?unknown=LORE_SECRET',
                 '/api/v1/universes?lang=en&lang=fr', '/api/v1/universes/coast/entities?types=invalid'):
        r = client.get(path)
        assert r.status_code in (404, 422), r.text
        assert r.json()['error']['details'] == [] and 'LORE_SECRET' not in r.text
        assert r.headers['X-Request-ID'] == r.json()['request_id'] and r.headers['Cache-Control'] == 'no-store'
    r = client.post('/api/v1/universes/coast/revelations', json={'resource_id': False, 'campaign_ref': 'campaign/a', 'scope': 'presence', '_restoring_history': True})
    assert r.status_code == 422
    membership.denied.add(('user/owner', None))
    r = client.patch('/api/v1/universes/coast', json={'expected_revision': 1, 'description': {'en': 'PRIVATE_SECRET'}})
    assert r.status_code == 403 and 'PRIVATE_SECRET' not in r.text
    membership.denied.clear()
    membership.unavailable = True
    r = client.patch('/api/v1/universes/coast', json={'expected_revision': 1, 'description': {'en': 'PRIVATE_SECRET'}})
    assert r.status_code == 503 and 'upstream' not in r.text
    client.headers['Authorization'] = 'Bearer ' + token(scopes=['codex:read'])
    assert client.post('/api/v1/universes', json={'id': 'universe/new', 'owner_sub': 'user/owner', 'edition_id': 'dnd5e-srd-5.2.1', 'name': {'en': 'new'}}).status_code == 403


def test_cookie_mutations_exact_origin_csrf_and_no_malformed_bearer_fallback(http):
    client, token, access, membership, owner = http
    cookie = 'session-cookie-fixture'
    with client.app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), token(), time.time()+300))
    del client.headers['Authorization']
    client.cookies.set(client.app.state.sso.settings.cookie, cookie)
    assert client.get('/api/v1/universes').status_code == 200
    path = '/api/v1/universes/coast'
    patch = {'expected_revision': 1, 'description': {'en': 'Edited'}}
    for headers in ({}, {'Origin': 'https://codex.jdr.yvenat.eu', 'X-CSRF-Token': 'bad'},
                    {'Origin': 'https://evil.example', 'X-CSRF-Token': csrf(cookie)}):
        assert client.patch(path, json=patch, headers=headers).status_code == 403
    for authorization in ('', 'Basic nope', 'Bearer', 'Bearer invalid'):
        assert client.get('/api/v1/universes', headers={'Authorization': authorization}).status_code == 401
        assert client.patch(path, json=patch, headers={'Authorization': authorization}).status_code == 401
    assert client.patch(path, json=patch, headers={'Origin': 'https://codex.jdr.yvenat.eu', 'X-CSRF-Token': csrf(cookie)}).status_code == 200


def test_rest_scenarios_relations_search_archive_and_openapi(http):
    client, token, access, membership, owner = http
    hierarchy(access, owner)
    assert client.get('/api/v1/universes/coast/scenarios/light/acts').status_code == 200
    assert client.get('/api/v1/universes/coast/acts/arrival/scenes').json()['total'] == 1
    assert client.get('/api/v1/universes/coast/scenes/dock/encounters').json()['total'] == 0
    access.create_entity(owner, visible('port', body={'en': 'Harbor lore'}))
    access.create_entity(owner, visible('ward'))
    r = client.post('/api/v1/universes/coast/relations', json={'id': 'relation/route', 'universe_id': 'universe/coast',
                    'source_id': 'location/port', 'target_id': 'location/ward', 'kind': 'contains'})
    assert r.status_code == 201, r.text
    assert client.get('/api/v1/universes/coast/relations/route').status_code == 200
    assert client.delete('/api/v1/universes/coast/relations/route?expected_revision=1').status_code == 204
    IndexWorker(access.repository).run(limit=100)
    assert client.get('/api/v1/universes/coast/search?q=Harbor').json()['total'] == 1
    exported = client.get('/api/v1/universes/coast/export')
    assert exported.status_code == 200 and exported.headers['Content-Type'] == 'application/zip'
    preview = client.post('/api/v1/universes/coast/import', content=exported.content, headers={'Content-Type': 'application/zip'})
    assert preview.status_code == 200 and preview.json()['dry_run']
    schema = client.get('/api/openapi.json').json()
    assert 'ErrorEnvelope' in schema['components']['schemas']
    assert 'ResourceView' in schema['components']['schemas']
    assert '_restoring_history' not in json.dumps(schema)
    assert schema['paths']['/api/v1/universes/{slug}/entities']['post']['security'] == [{'HTTPBearer': []}]


def test_optional_database_no_startup_migration_or_dependency(tmp_path):
    settings = Settings(data_dir=tmp_path, development=True, database_url=f"sqlite:///{tmp_path / 'unmigrated.db'}")
    with TestClient(create_app(settings)) as client:
        assert client.get('/api/v1/universes').status_code == 401
        assert not (tmp_path / 'unmigrated.db').exists()
        # /healthz contrôle la base (SELECT 1) sans la migrer.
        assert client.get('/healthz').json()['dependencies']['database']['status'] == 'ok'
    with sqlite3.connect(tmp_path / 'unmigrated.db') as connection:
        assert connection.execute("SELECT count(*) FROM sqlite_master").fetchone() == (0,)


def test_rest_gm_service_grants_nested_create_reorder_and_import_apply(http):
    client, token, access, membership, owner = http
    assert client.post('/api/v1/universes/coast/gm-grants', json={'user_sub': 'user/co-gm', 'can_edit': False}).status_code == 201
    client.headers['Authorization'] = 'Bearer ' + token('user/co-gm')
    assert client.get('/api/v1/universes/coast?campaign_ref=campaign/a').status_code == 200
    assert client.patch('/api/v1/universes/coast?campaign_ref=campaign/a', json={'expected_revision': 1, 'name': {'en': 'No'}}).status_code == 403
    client.headers['Authorization'] = 'Bearer ' + token()
    grant = client.post('/api/v1/universes/coast/service-grants', json={'service_sub': 'service/gm-agents', 'campaign_ref': 'campaign/a', 'operations': ['read']})
    assert grant.status_code == 201, grant.text
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents')
    assert client.get('/api/v1/universes/coast?campaign_ref=campaign/a').status_code == 200
    assert client.get('/api/v1/universes/coast?campaign_ref=campaign/b').status_code == 404
    assert client.patch('/api/v1/universes/coast?campaign_ref=campaign/a', json={'expected_revision': 1, 'name': {'en': 'No'}}).status_code == 404
    client.headers['Authorization'] = 'Bearer ' + token(scopes=['codex:write'])
    assert client.delete('/api/v1/universes/coast/service-grants/' + grant.json()['id'].split('/')[1]).status_code == 204
    assert client.delete('/api/v1/universes/coast/gm-grants/co-gm').status_code == 204
    client.headers['Authorization'] = 'Bearer ' + token()
    hierarchy(access, owner)
    scene = {'id': 'scene/tower', 'universe_id': 'universe/coast', 'type': 'scene', 'name': {'en': 'Tower'},
             'data': {'act_id': 'act/arrival', 'position': 1}}
    assert client.post('/api/v1/universes/coast/acts/arrival/scenes', json=scene).status_code == 201
    request = {'parent_id': 'act/arrival', 'child_type': 'scene', 'items': [
        {'id': 'scene/dock', 'position': 1, 'expected_revision': 1}, {'id': 'scene/tower', 'position': 0, 'expected_revision': 1}]}
    assert client.post('/api/v1/universes/coast/reorder', json=request).status_code == 200
    assert client.get('/api/v1/universes/coast/acts/arrival/scenes').json()['items'][0]['id'] == 'scene/tower'
    payload = client.get('/api/v1/universes/coast/export').content
    assert client.post('/api/v1/universes/coast/import?dry_run=false', content=payload, headers={'Content-Type': 'application/zip'}).status_code == 200
    assert client.post('/api/v1/universes/coast/import?dry_run=no', content=payload, headers={'Content-Type': 'application/zip'}).status_code == 422
    assert client.put('/api/v1/universes/coast/embedding-consent', json={'external_allowed': True}).status_code == 200
    assert client.get('/api/v1/universes/coast/embedding-consent').json()['external_allowed'] is True
    assert client.delete('/api/v1/universes/coast/campaigns/b').status_code == 204
    assert len(client.get('/api/v1/universes/coast/campaigns').json()['items']) == 1


@pytest.mark.parametrize('nested,change', [
    (False, {'id': 'npc/port'}),
    (False, {'id': 'weird/port'}),
    (False, {'field_visibility': {'not_a_field': 'players'}}),
    (True, {'id': 'npc/new-scene'}),
    (True, {'id': 'weird/new-scene'}),
    (True, {'field_visibility': {'not_a_field': 'players'}}),
])
def test_post_domain_validation_returns_422_without_writes(http, nested, change):
    client, token, access, membership, owner = http
    if nested:
        hierarchy(access, owner)
        value = {'id': 'scene/new-scene', 'universe_id': 'universe/coast', 'type': 'scene', 'name': {'en': 'New'},
                 'data': {'act_id': 'act/arrival', 'position': 1}}
        path = '/api/v1/universes/coast/acts/arrival/scenes'
    else:
        value = visible('port').model_dump()
        path = '/api/v1/universes/coast/entities'
    value.update(change)
    before = access.export_archive(owner, 'universe/coast')
    result = client.post(path, json=value)
    assert result.status_code == 422, result.text
    assert result.json()['error'] == {'code': 'validation_error', 'message': 'Invalid input', 'details': []}
    from rpg_codex.domain.archive import read_zip
    assert read_zip(access.export_archive(owner, 'universe/coast')) == read_zip(before)
