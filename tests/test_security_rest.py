import time
from uuid import UUID
import pytest
from tests.test_rest import http
from tests.test_access import setup, actors, engine, visible
from rpg_codex.core.sso import csrf, digest
from rpg_codex.domain.archive import MAX_BYTES
from rpg_codex.domain.schemas import EntityPatch
from rpg_codex.domain.search import IndexWorker


def envelope(response, status, code, forbidden=()):
    assert response.status_code == status, response.text
    value = response.json()
    assert value['error']['code'] == code and value['error']['details'] == []
    assert str(UUID(value['request_id'])) == value['request_id'] == response.headers['X-Request-ID']
    assert response.headers['Cache-Control'] == 'no-store'
    assert all(secret not in response.text for secret in forbidden)
    if status == 401:
        assert response.headers['WWW-Authenticate'] == 'Bearer'


def test_cookie_fallback_and_csrf_matrix(http):
    client,token,access,_,owner = http
    cookie = 'independent-security-cookie'
    with client.app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)',(digest(cookie),token(),time.time()+250))
    del client.headers['Authorization']
    client.cookies.set(client.app.state.sso.settings.cookie,cookie)
    path = '/api/v1/universes/coast'
    patch = {'expected_revision':1,'name':{'en':'changed'}}
    for bad in ('','Basic bogus','Bearer','Bearer INVALID_SECRET','bearer\tbogus','Digest anything'):
        envelope(client.get(path,headers={'Authorization':bad}),401,'unauthorized',('INVALID_SECRET',))
        envelope(client.patch(path,json=patch,headers={'Authorization':bad,'Origin':'https://codex.jdr.yvenat.eu','X-CSRF-Token':csrf(cookie)}),401,'unauthorized')
    for origin,csrf_token in ((None,csrf(cookie)),('null',csrf(cookie)),('https://codex.jdr.yvenat.eu.evil.test',csrf(cookie)),('https://codex.jdr.yvenat.eu','wrong')):
        headers = {'X-CSRF-Token':csrf_token}
        if origin is not None:
            headers['Origin'] = origin
        envelope(client.patch(path,json=patch,headers=headers),403,'forbidden')
    assert access.get_universe(owner,'universe/coast')['revision'] == 1
    assert client.patch(path,json=patch,headers={'Origin':'https://codex.jdr.yvenat.eu','X-CSRF-Token':csrf(cookie)}).status_code == 200


def test_sanitized_validation_headers_framework_and_upstream(http):
    client,token,access,membership,owner = http
    for content in (b'{"name":"PRIVATE_SECRET"', b'{"name":"PRIVATE_SECRET","token":"JWT_SECRET"}'):
        envelope(client.post('/api/v1/universes',content=content,headers={'Content-Type':'application/json','X-Request-ID':'invalid'}),422,'validation_error',('PRIVATE_SECRET','JWT_SECRET'))
    envelope(client.get('/api/v1/PRIVATE_SECRET'),404,'not_found',('PRIVATE_SECRET',))
    canonical = 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'
    r = client.get('/api/v1/universes?unknown=PRIVATE_SECRET',headers={'X-Request-ID':canonical})
    envelope(r,422,'validation_error',('PRIVATE_SECRET',))
    assert r.json()['request_id'] == canonical.lower()
    membership.unavailable = True
    envelope(client.patch('/api/v1/universes/coast',json={'expected_revision':1,'description':{'en':'PRIVATE_SECRET'}}),503,'service_unavailable',('PRIVATE_SECRET','upstream'))
    assert access.get_universe(owner,'universe/coast')['revision'] == 1


def test_rest_player_search_isolation_revoke_and_secret_update(http):
    client,token,access,_,owner = http
    access.create_entity(owner,visible())
    access.reveal(owner,'universe/coast','location/port','campaign/a',scope='all_fields')
    IndexWorker(access.repository).run()
    client.headers['Authorization'] = 'Bearer '+token('user/player',campaigns={'campaign/a':'player','campaign/b':'player'})
    path = '/api/v1/universes/coast/search?q=Public&campaign_ref=campaign/a'
    before = client.get(path).json()
    assert before['total'] == 1 and not before['index_pending']
    assert 'FIELD_SECRET' not in str(before)
    access.update_entity(owner,'universe/coast','location/port',EntityPatch(expected_revision=1,body={'en':'ONLY_GM_CHANGED'}))
    assert client.get(path).json() == before
    assert client.get('/api/v1/universes/coast/search?q=Public&campaign_ref=campaign/b').json()['total'] == 0
    envelope(client.get('/api/v1/universes/island/search?q=Public&campaign_ref=campaign/a'),404,'not_found')
    envelope(client.get('/api/v1/universes/coast/gm-grants'),404,'not_found')
    envelope(client.get('/api/v1/universes/coast/export?campaign_ref=campaign/a'),403,'forbidden')
    access.update_entity(owner,'universe/coast','location/port',EntityPatch(expected_revision=2,visibility='gm'))
    hidden = client.get(path).json()
    assert hidden['total'] == 0 and not hidden['index_pending']


def test_internal_reveal_flag_and_raw_zip_stream_limits(http):
    client,_,access,_,owner = http
    access.create_entity(owner,visible(visibility='gm'))
    value={'resource_id':'location/port','campaign_ref':'campaign/a','scope':'presence','_restoring_history':True}
    envelope(client.post('/api/v1/universes/coast/revelations',json=value),422,'validation_error')
    assert access.list_revelations(owner,'universe/coast',campaign_ref='campaign/a')['total'] == 0
    def chunks():
        for _ in range(MAX_BYTES//65536+1):
            yield b'x'*65536
    r=client.post('/api/v1/universes/coast/import',content=chunks(),headers={'Content-Type':'application/zip'})
    envelope(r,422,'validation_error')
    valid=client.get('/api/v1/universes/coast/export').content
    for expected in ('[]','null','{"location/port":false}','{"location/port":"1"}'):
        r=client.post('/api/v1/universes/coast/import?dry_run=false',content=valid,headers={'Content-Type':'application/zip','X-Expected-Revisions':expected})
        if expected=='null':
            assert r.status_code==200 # Equivalent to absent expectations for an unchanged archive.
        else:
            envelope(r,422,'validation_error')
    assert access.get_entity(owner,'universe/coast','location/port')['revision']==1


def test_machine_delegation_revoke_and_write_only_scope(http):
    client,token,access,_,owner = http
    grant=access.grant_service(owner,'universe/coast','service/gm-agents','campaign/a',['read','write'])
    client.headers['Authorization']='Bearer '+token('service/gm-agents',scopes=['codex:write'])
    envelope(client.get('/api/v1/universes/coast?campaign_ref=campaign/a'),403,'forbidden')
    r=client.patch('/api/v1/universes/coast?campaign_ref=campaign/a',json={'expected_revision':1,'name':{'en':'machine'}})
    assert r.status_code==200
    envelope(client.patch('/api/v1/universes/coast?campaign_ref=campaign/b',json={'expected_revision':2,'name':{'en':'escape'}}),404,'not_found')
    client.headers['Authorization']='Bearer '+token(scopes=['codex:write'])
    assert client.delete('/api/v1/universes/coast/service-grants/'+grant['id'].split('/')[1]).status_code==204
    client.headers['Authorization']='Bearer '+token('service/gm-agents')
    envelope(client.get('/api/v1/universes/coast?campaign_ref=campaign/a'),404,'not_found')


@pytest.mark.parametrize('override',[{'id':'npc/wrong-type'},{'field_visibility':{'private_unknown_path':'players'}}])
def test_domain_validation_returns_sanitized_422_without_creation(http,override):
    client,_,access,_,owner=http
    value=visible('invalid').model_dump()
    value.update(override)
    value['body']={'en':'PRIVATE_INPUT_SECRET','fr':None}
    for path in ('/api/v1/universes/coast/entities','/api/v1/universes/coast/acts/missing/scenes'):
        envelope(client.post(path,json=value),422,'validation_error',('PRIVATE_INPUT_SECRET','private_unknown_path'))
    assert access.list_entities(owner,'universe/coast')['total']==0


def test_unexpected_error_has_no_sensitive_trace(http,monkeypatch):
    client,_,access,_,_=http
    def broken(*args,**kwargs):
        raise RuntimeError('PRIVATE_PROVIDER_SECRET JWT_SECRET traceback details')
    monkeypatch.setattr(access,'get_universe',broken)
    envelope(client.get('/api/v1/universes/coast'),500,'internal_error',('PRIVATE_PROVIDER_SECRET','JWT_SECRET','traceback'))
