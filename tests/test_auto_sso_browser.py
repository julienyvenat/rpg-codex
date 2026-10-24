"""Real four-service browser SSO; no injected browser JWT, AI call or production state."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import os
import subprocess
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for isolated multi-service SSO review', allow_module_level=True)
pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect, sync_playwright
from tests.studio_browser_harness import PASSWORD, live_fixture, listener, logout as codex_logout

ROOT = Path(__file__).resolve().parents[2]
from rpg_hub.core.accounts import now


@contextmanager
def services():
    with live_fixture() as fixture, ExitStack() as stack:
        char_socket, table_socket = listener(), listener()
        stack.callback(char_socket.close); stack.callback(table_socket.close)
        char_url = 'http://127.0.0.1:'+str(char_socket.getsockname()[1])
        table_url = 'http://127.0.0.1:'+str(table_socket.getsockname()[1])
        hub = fixture.hub
        _, owner_cookie = hub.state.accounts.login('reviewadmin', PASSWORD, 'isolated-auto-sso-setup')

        def secret_file(name, scopes):
            secret = hub.state.issuer.register_service(fixture.owner.id, owner_cookie, name,
                {'rpg-hub':scopes}, {fixture.campaign.id:'gm'}, global_membership=True)
            path = fixture.directory/(name+'.secret')
            path.touch(mode=0o600); path.write_text(secret)
            return path

        char_secret = secret_file('characters', ['hub:membership','hub:read'])
        table_secret = secret_file('table', ['hub:membership','hub:read','hub:append'])
        for name, callback in [('characters',char_url+'/auth/callback'),
                               ('table',table_url+'/auth/callback'),
                               ('table-presence',table_url+'/auth/presence/callback')]:
            hub.state.issuer.register_ui(fixture.owner.id, owner_cookie, name, callback)
        unused = 'http://127.0.0.1:9'
        char_env = {'CHARACTERS_DATA_DIR':str(fixture.directory/'characters-auto'),
            'CHARACTERS_DEVELOPMENT':'true','CHARACTERS_JWT_ISSUER':fixture.hub_origin,
            'CHARACTERS_JWKS_URL':fixture.hub_origin+'/.well-known/jwks.json',
            'CHARACTERS_UI_ORIGIN':char_url,'CHARACTERS_HUB_ORIGIN':fixture.hub_origin,
            'CHARACTERS_HUB_SECRET_FILE':str(char_secret),'CHARACTERS_CODEX_ORIGIN':fixture.codex_origin,
            'CHARACTERS_RULES_ORIGIN':unused,'CHARACTERS_MEDIA_ORIGIN':unused,'CHARACTERS_GM_AGENTS_ORIGIN':unused}
        table_env = {'TABLE_DATABASE_URL':'sqlite:///'+str(fixture.directory/'auto-table.sqlite'),
            'TABLE_DEVELOPMENT':'true','TABLE_ISSUER':fixture.hub_origin,
            'TABLE_JWKS_URL':fixture.hub_origin+'/.well-known/jwks.json',
            'TABLE_UI_ORIGIN':table_url,'TABLE_ALLOWED_ORIGINS':table_url,
            'TABLE_HUB_ORIGIN':fixture.hub_origin,'TABLE_HUB_SECRET_FILE':str(table_secret),
            'TABLE_CODEX_ORIGIN':fixture.codex_origin,'TABLE_CHARACTERS_ORIGIN':char_url,
            'TABLE_RULES_ORIGIN':unused,'TABLE_MEDIA_ORIGIN':unused,'TABLE_GM_AGENTS_ORIGIN':unused}
        session = hub.state.sessions.plan(fixture.owner_actor, fixture.campaign.id, {'en':'Auto SSO table'}, now())
        session = hub.state.sessions.update(fixture.owner_actor,session.id,session.version,state='open')
        for name, sock, url, config in [('characters',char_socket,char_url,char_env),('table',table_socket,table_url,table_env)]:
            port=sock.getsockname()[1];sock.close()
            log=stack.enter_context((fixture.directory/(name+'-auto.log')).open('w'))
            process=subprocess.Popen([str(ROOT/('rpg-'+name)/'.venv/bin/python'),'-m',
                'rpg_'+name+'.cli','serve','--host','127.0.0.1','--port',str(port)],
                env=os.environ|config|{'PYTHONPATH':str(ROOT/('rpg-'+name))},
                cwd=fixture.directory,stdout=log,stderr=subprocess.STDOUT)
            def stop(process=process):
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=8)
                    except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
            stack.callback(stop)
            deadline=monotonic()+20
            while monotonic()<deadline:
                assert process.poll() is None, name+' test server stopped'
                try:
                    if httpx.get(url+'/healthz',timeout=.3,trust_env=False).status_code==200:break
                except httpx.HTTPError:pass
                sleep(.03)
            else:raise AssertionError(name+' test server did not become healthy')
        yield SimpleNamespace(fixture=fixture,char_url=char_url,table_url=table_url,
            session=session.id.removeprefix('session/'))


def hub_login(page, fixture):
    page.goto(fixture.hub_origin+'/login')
    page.locator('input[name="username"]').fill('reviewadmin')
    page.locator('input[name="password"]').fill(PASSWORD)
    page.get_by_role('button',name='Se connecter',exact=True).click()
    page.wait_for_url(fixture.hub_origin+'/dashboard')


def no_extra_consent(page):
    expect(page.locator('form[action="/oauth/authorize/confirm"]')).to_have_count(0)
    expect(page.get_by_role('button',name='Se connecter avec RPG Hub',exact=True)).to_have_count(0)
    expect(page.get_by_role('button',name='Continuer / Continue',exact=True)).to_have_count(0)


def test_logged_in_hub_visits_all_apps_and_table_presence_remains_explicit():
    with services() as world, sync_playwright() as pw:
        f = world.fixture
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390,'height':844})
        page = context.new_page()
        errors, urls = [], []
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda request:urls.append(request.url))
        try:
            hub_login(page,f)
            page.goto(f.codex_origin+'/studio')
            expect(page.get_by_role('heading',name='Codex Studio',exact=True)).to_be_visible()
            no_extra_consent(page)
            assert context.request.get(f.codex_origin+'/auth/me').json()['subject']==f.owner.id
            response=page.goto(world.char_url+'/characters/describe?lang=fr')
            assert response.status==200, {'status':response.status,'path':urlsplit(page.url).path,'body':response.text()[:300]}
            expect(page.get_by_role('heading',name='Décrire mon personnage',exact=True)).to_be_visible()
            assert page.url==world.char_url+'/characters/describe?lang=fr'
            no_extra_consent(page)
            assert context.request.get(world.char_url+'/auth/me').json()['subject']==f.owner.id
            page.goto(world.table_url+'/sessions/'+world.session)
            expect(page.get_by_role('heading',name='Auto SSO table',exact=True)).to_be_visible()
            no_extra_consent(page)
            expect(page.get_by_role('button',name='Rejoindre la session',exact=True)).to_be_visible()
            before=context.request.get(world.table_url+'/api/v1/sessions/'+world.session+'/browser-context').json()
            assert before['presence_ready'] is False
            assert not any('/auth/presence/' in url for url in urls)
            page.get_by_role('button',name='Rejoindre la session',exact=True).click()
            expect(page.get_by_role('button',name='Rejoindre la session',exact=True)).to_have_count(0)
            expect(page.get_by_role('button',name='Ouvrir la table',exact=True)).to_be_visible()
            no_extra_consent(page)
            after=context.request.get(world.table_url+'/api/v1/sessions/'+world.session+'/browser-context').json()
            assert after['presence_ready'] is True
            assert any('/auth/presence/callback' in url for url in urls)
            # Local logout must stay manual even while the Hub session remains valid.
            marker=len(urls)
            page.get_by_role('button',name='Déconnexion',exact=True).click()
            expect(page.get_by_role('button',name='Se connecter avec RPG Hub',exact=True)).to_be_visible()
            page.wait_for_timeout(200)
            assert context.request.get(world.table_url+'/auth/me').status==401
            assert not any(urlsplit(url).path=='/oauth/authorize' for url in urls[marker:])
            page.goto(world.char_url+'/characters/describe?lang=fr')
            expect(page.get_by_role('heading',name='Décrire mon personnage',exact=True)).to_be_visible()
            marker=len(urls)
            page.get_by_role('button',name='Déconnexion',exact=True).click()
            expect(page.get_by_role('button',name='Se connecter avec RPG Hub',exact=True)).to_be_visible()
            page.wait_for_timeout(200)
            assert context.request.get(world.char_url+'/auth/me').status==401
            assert not any(urlsplit(url).path=='/oauth/authorize' for url in urls[marker:])
            assert context.request.get(f.hub_origin+'/api/v1/auth/me').status==200
            assert not errors,errors
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        finally:
            context.close(); browser.close()


def test_signed_out_hub_requires_one_login_and_preserves_characters_deep_link():
    with services() as world, sync_playwright() as pw:
        f=world.fixture
        browser=pw.chromium.launch(headless=True)
        context=browser.new_context(viewport={'width':390,'height':844})
        page=context.new_page()
        try:
            response=page.goto(world.char_url+'/characters/describe?lang=fr')
            assert response.status==200, {'status':response.status,'path':urlsplit(page.url).path,'body':response.text()[:300]}
            expect(page.locator('input[name="username"]')).to_be_visible()
            assert urlsplit(page.url).netloc==urlsplit(f.hub_origin).netloc
            page.locator('input[name="username"]').fill('reviewadmin')
            page.locator('input[name="password"]').fill(PASSWORD)
            page.get_by_role('button',name='Se connecter',exact=True).click()
            expect(page.get_by_role('heading',name='Décrire mon personnage',exact=True)).to_be_visible()
            assert page.url==world.char_url+'/characters/describe?lang=fr'
            no_extra_consent(page)
        finally:
            context.close(); browser.close()


def test_local_logout_does_not_immediately_log_the_browser_back_in():
    with live_fixture() as f, sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        context=browser.new_context(viewport={'width':390,'height':844})
        page=context.new_page()
        try:
            hub_login(page,f)
            page.goto(f.codex_origin+'/studio')
            expect(page.get_by_role('heading',name='Codex Studio',exact=True)).to_be_visible()
            expect(page.get_by_role('button',name='Créer un univers',exact=True)).to_be_enabled()
            authorize=[]
            page.on('request',lambda request:authorize.append(request.url)
                if request.url.startswith(f.hub_origin+'/oauth/authorize?') else None)
            codex_logout(page,f)
            expect(page.get_by_role('button',name='Se connecter avec RPG Hub',exact=True)).to_be_visible()
            page.wait_for_timeout(300)
            assert urlsplit(page.url).netloc==urlsplit(f.codex_origin).netloc
            assert context.request.get(f.codex_origin+'/auth/me').status==401
            assert not authorize
        finally:
            context.close(); browser.close()


def test_failed_token_exchange_stops_at_manual_recovery_instead_of_redirecting_again():
    with live_fixture() as f, sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        context=browser.new_context(viewport={'width':390,'height':844})
        page=context.new_page()
        calls=[]
        def unavailable(request):
            calls.append(request.url.path)
            return httpx.Response(503,json={'error':{'code':'service_unavailable'}})
        f.codex.state.sso.transport=httpx.MockTransport(unavailable)
        try:
            hub_login(page,f)
            page.goto(f.codex_origin+'/studio')
            expect(page.get_by_role('heading',name='Connexion interrompue',exact=True)).to_be_visible()
            expect(page.get_by_role('link',name='Réessayer la connexion',exact=True)).to_be_visible()
            page.wait_for_timeout(300)
            assert calls==['/oauth/token']
            assert urlsplit(page.url).netloc==urlsplit(f.codex_origin).netloc
            assert context.request.get(f.codex_origin+'/auth/me').status==401
        finally:
            context.close(); browser.close()
