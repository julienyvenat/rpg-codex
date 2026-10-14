"""Independent workspace proof: actual hub issuer, membership and SSO."""
from contextlib import ExitStack
from html.parser import HTMLParser
from pathlib import Path
import sys
import os
import pytest
if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real sibling hub integration', allow_module_level=True)
sys.path.insert(0, os.environ['CODEX_TEST_HUB_ROOT'])
pytest.importorskip('argon2')
pytest.importorskip('alembic')
import httpx
from fastapi.testclient import TestClient
from rpg_hub.api.app import create_app as hub_app
from rpg_hub.config import Settings as HubSettings
from rpg_codex.api.app import create_app
from rpg_codex.config import Settings
from rpg_codex.core.sso import SSOSettings
from rpg_codex.core.membership import HubMembership
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import migrate
from rpg_codex.domain.repository import Repository
from tests.test_access import engine

PASSWORD='An-isolated-test-password'
HUB='https://hub.test'
UI='https://codex.test'
class Inputs(HTMLParser):
    def __init__(self, text):
        super().__init__(); self.values={}; self.feed(text)
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=='input' and 'name' in attrs: self.values[attrs['name']]=attrs.get('value','')

@pytest.fixture
def connected(engine,tmp_path):
    hub=hub_app(HubSettings(tmp_path/'hub','sqlite:///'+str(tmp_path/'hub.db'),origin=HUB))
    hub.state.issuer.rotate()
    admin=hub.state.accounts.bootstrap('admin',PASSWORD)
    _,admin_cookie=hub.state.accounts.login('admin',PASSWORD,'review')
    alice=hub.state.accounts.register('alice',PASSWORD,hub.state.accounts.invite(admin.id,cookie=admin_cookie))
    owner_actor={'sub':admin.id,'token_use':'user','scope':['hub:read','hub:write'],'campaigns':{}}
    player_actor={'sub':alice.id,'token_use':'user','scope':['hub:read','hub:write'],'campaigns':{}}
    campaign=hub.state.campaigns.create(owner_actor,{'en':'Real integration'},'codex:universe/real','dnd5e-srd-5.2.1','human')
    hub.state.campaigns.accept(player_actor,hub.state.campaigns.invite(owner_actor,campaign.id))
    secret=hub.state.issuer.register_service(admin.id,admin_cookie,'codex',{'rpg-hub':['hub:membership']},{campaign.id:'gm'},global_membership=True)
    hub.state.issuer.register_ui(admin.id,admin_cookie,'codex',UI+'/auth/callback')
    calls=[]
    with ExitStack() as stack:
        hub_browser=stack.enter_context(TestClient(hub,base_url=HUB))
        def upstream(request):
            assert request.url.host=='hub.test'
            calls.append((request.url.path,request.headers.get('X-Request-ID')))
            response=hub_browser.request(request.method,str(request.url),headers=dict(request.headers),content=request.content,follow_redirects=False)
            return httpx.Response(response.status_code,content=response.content,headers=response.headers)
        transport=httpx.MockTransport(upstream)
        membership=HubMembership(HUB,lambda: hub.state.issuer.service_token('codex',secret,'rpg-hub',['hub:membership'])['access_token'],transport=transport)
        migrate(engine)
        service=AccessService(Repository(engine),membership)
        app=create_app(Settings(data_dir=tmp_path/'codex',issuer=HUB,jwks_url=HUB+'/.well-known/jwks.json'),identity_transport=transport,sso_settings=SSOSettings('codex',tmp_path/'codex',ui_origin=UI,hub_origin=HUB),sso_transport=transport,access_service=service)
        client=stack.enter_context(TestClient(app,base_url=UI))
        yield hub,hub_browser,client,admin,alice,owner_actor,campaign,calls

def login(browser,client,username):
    prior=client.get('/auth/me')
    if prior.status_code==200:
        assert client.post('/auth/logout',headers={'Origin':UI,'X-CSRF-Token':prior.json()['csrf_token']},follow_redirects=False).status_code==303
    assert browser.post('/api/v1/auth/login',headers={'Origin':HUB},json={'username':username,'password':PASSWORD}).status_code==200
    started=client.post('/auth/start',data=Inputs(client.get('/').text).values,headers={'Origin':UI},follow_redirects=False)
    assert started.status_code==303
    consent=browser.get(started.headers['Location'])
    confirm=browser.post('/oauth/authorize/confirm',data=Inputs(consent.text).values,headers={'Origin':HUB},follow_redirects=False)
    assert confirm.status_code==303
    assert client.get(confirm.headers['Location'],follow_redirects=False).status_code==303
    return client.get('/auth/me').json()

def test_actual_hub_sso_cookie_api_and_membership_revocation(connected):
    hub,browser,client,admin,alice,owner_actor,campaign,calls=connected
    me=login(browser,client,'admin')
    headers={'Origin':UI,'X-CSRF-Token':me['csrf_token']}
    body={'id':'universe/real','owner_sub':admin.id,'edition_id':'dnd5e-srd-5.2.1','name':{'en':'Real world'}}
    assert client.post('/api/v1/universes',json=body).status_code==403
    made=client.post('/api/v1/universes',json=body,headers=headers)
    assert made.status_code==201,made.text
    base='/api/v1/universes/real'
    linked=client.post(base+'/campaigns',json={'campaign_ref':campaign.id},headers=headers)
    assert linked.status_code==201,linked.text
    entity={'id':'location/port','universe_id':'universe/real','type':'location','name':{'en':'Harbor'},'body':{'en':'PRIVATE_GM_TEXT'},'visibility':'players','field_visibility':{'name':'players'}}
    made=client.post(base+'/entities',json=entity,headers=headers)
    assert made.status_code==201,made.text
    reveal=client.post(base+'/revelations',json={'resource_id':'location/port','campaign_ref':campaign.id,'scope':'all_fields'},headers=headers)
    assert reveal.status_code==201,reveal.text
    # Actual hub consent for another user creates a separate local opaque session.
    player_me=login(browser,client,'alice')
    assert player_me['subject']==alice.id
    read=client.get(base+'/entities/location/port',params={'campaign_ref':campaign.id})
    assert read.status_code==200,read.text
    assert 'Harbor' in read.text and 'PRIVATE_GM_TEXT' not in read.text
    assert 'revision' not in read.json() and 'field_visibility' not in read.json()
    for value in ('','Basic bogus','Bearer invalid'):
        assert client.get(base+'/entities/location/port',params={'campaign_ref':campaign.id},headers={'Authorization':value}).status_code==401
    # Read claims are valid until expiry; a fresh SSO token must reflect removed membership.
    hub.state.campaigns.remove(owner_actor,campaign.id,alice.id)
    player_me=login(browser,client,'alice')
    assert campaign.id not in player_me['campaigns']
    revoked=client.get(base+'/entities/location/port',params={'campaign_ref':campaign.id})
    assert revoked.status_code==404,revoked.text
    assert all(request_id for path,request_id in calls if path=='/api/v1/identity/check')
    assert len(client.cookies.get('__Host-rpg-session'))==43
    assert 'access_token' not in player_me and 'eyJ' not in client.get('/').text
    assert client.post('/auth/logout',headers={'Origin':UI,'X-CSRF-Token':player_me['csrf_token']},follow_redirects=False).status_code==303
    assert client.get('/auth/me').status_code==401


def test_actual_hub_current_owner_check_refuses_disabled_account(connected):
    from sqlmodel import Session
    from rpg_hub.core.accounts import User
    hub,browser,client,admin,alice,owner_actor,campaign,calls=connected
    me=login(browser,client,'admin')
    headers={'Origin':UI,'X-CSRF-Token':me['csrf_token']}
    body={'id':'universe/real','owner_sub':admin.id,'edition_id':'dnd5e-srd-5.2.1','name':{'en':'Real world'}}
    assert client.post('/api/v1/universes',json=body,headers=headers).status_code==201
    with Session(hub.state.accounts.engine) as session:
        user=session.get(User,admin.id);user.active=False;session.add(user);session.commit()
    refused=client.patch('/api/v1/universes/real',json={'expected_revision':1,'name':{'en':'MUTATED'}},headers=headers)
    assert refused.status_code==403,refused.text
    assert 'MUTATED' not in client.get('/api/v1/universes/real').text
