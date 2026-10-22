"""Real loopback hub/Codex SSO browser fixture; no business UI implementation.
Run using the workspace interpreter with playwright + hub dependencies.
Import live_fixture() and login(page, fixture, username) for Studio reviews.
Temporary state, private credential, servers and browser are cleaned on exit.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
import os
import socket
import sys
import tempfile
import threading
import time

REPO = Path(os.environ.get('CODEX_REVIEW_ROOT', str(Path(__file__).resolve().parents[1])))
HUB_ROOT = Path(os.environ.get('CODEX_TEST_HUB_ROOT', str(REPO.parent / 'rpg-hub')))
sys.path[:0] = [str(REPO), str(HUB_ROOT)]
import httpx
import uvicorn
from rpg_hub.api.app import create_app as hub_app
from rpg_hub.config import Settings as HubSettings
from rpg_codex.api.app import create_app as codex_app
from rpg_codex.config import Settings
from rpg_codex.core.sso import SSOSettings
from rpg_codex.domain.database import make_engine, migrate

PASSWORD = 'Review-isolated-password-2026'

@dataclass
class Fixture:
    hub_origin: str
    codex_origin: str
    hub: object
    codex: object
    owner: object
    player: object
    campaign: object
    owner_actor: dict
    directory: Path
    token_file: Path

    def refresh_membership(self):
        token = self.hub.state.issuer.service_token('codex', self._service_secret,
                'rpg-hub', ['hub:membership'])['access_token']
        # Restrictive mode from creation; no token is printed or sent to the browser.
        descriptor = os.open(self.token_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(token)


def listener():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', 0))
    sock.listen(128)
    return sock


@contextmanager
def serve(app, sock):
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError('Loopback server failed to start')
            time.sleep(.025)
        yield server
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=3)
        sock.close()
        if thread.is_alive():
            raise RuntimeError('Loopback server did not stop')


@contextmanager
def live_fixture():
    """Independent issuer + accounts + campaign, real HTTP upstream, no mocks."""
    with tempfile.TemporaryDirectory(prefix='codex-studio-review-') as directory, ExitStack() as stack:
        directory = Path(directory)
        hub_socket, codex_socket = listener(), listener()
        stack.callback(hub_socket.close)
        stack.callback(codex_socket.close)
        hub_origin = f'http://127.0.0.1:{hub_socket.getsockname()[1]}'
        codex_origin = f'http://127.0.0.1:{codex_socket.getsockname()[1]}'
        previous = os.environ.get('HUB_CODEX_ORIGIN')
        os.environ['HUB_CODEX_ORIGIN'] = codex_origin
        def restore_origin():
            if previous is None:
                os.environ.pop('HUB_CODEX_ORIGIN', None)
            else:
                os.environ['HUB_CODEX_ORIGIN'] = previous
        stack.callback(restore_origin)
        hub = hub_app(HubSettings(directory/'hub', 'sqlite:///'+str(directory/'hub.db'),
                                  origin=hub_origin, development=True))
        stack.callback(hub.state.accounts.engine.dispose)
        hub.state.issuer.rotate()
        owner = hub.state.accounts.bootstrap('reviewadmin', PASSWORD)
        _, owner_cookie = hub.state.accounts.login('reviewadmin', PASSWORD, 'isolated-browser-review')
        player = hub.state.accounts.register('reviewplayer', PASSWORD,
                   hub.state.accounts.invite(owner.id, cookie=owner_cookie))
        owner_actor = {'sub':owner.id, 'token_use':'user', 'scope':['hub:read','hub:write'], 'campaigns':{}}
        player_actor = {'sub':player.id, 'token_use':'user', 'scope':['hub:read','hub:write'], 'campaigns':{}}
        campaign = hub.state.campaigns.create(owner_actor, {'en':'Studio independent review'},
                    'codex:universe/review-world', 'dnd5e-srd-5.2.1', 'human')
        hub.state.campaigns.accept(player_actor, hub.state.campaigns.invite(owner_actor, campaign.id))
        secret = hub.state.issuer.register_service(owner.id, owner_cookie, 'codex',
                    {'rpg-hub':['hub:membership','hub:read']}, {campaign.id:'gm'}, global_membership=True)
        hub.state.issuer.register_ui(owner.id, owner_cookie, 'codex', codex_origin+'/auth/callback')
        token_file = directory/'membership.token'
        settings = Settings(data_dir=directory/'codex', development=True, issuer=hub_origin,
                    jwks_url=hub_origin+'/.well-known/jwks.json',
                    database_url='sqlite:///'+str(directory/'codex.db'),
                    membership_token_file=token_file, embedding_provider='deterministic',
                    rules_origin=os.environ.get('CODEX_TEST_RULES_URL') or None)
        engine = make_engine(settings)
        try:
            migrate(engine)  # Explicit preparation before starting the application.
        finally:
            engine.dispose()
        codex = codex_app(settings, sso_settings=SSOSettings('codex', settings.data_dir,
                    development=True, ui_origin=codex_origin, hub_origin=hub_origin))
        # Browser catalogues use genuine Hub service tokens, separately scoped.
        codex.state.runtime.membership.read_provider = lambda: hub.state.issuer.service_token(
            'codex', secret, 'rpg-hub', ['hub:read'])['access_token']
        if not settings.rules_origin:
            from tests.rules_fixture import RulesFixture
            from rpg_codex.core.rules import RulesProvider
            def public_rules(request):
                lang = request.url.params.get('lang', 'en')
                if request.url.path == '/api/v1/editions':
                    return httpx.Response(200, json={'lang':lang, 'data':[
                        {'id':'dnd5e-srd-5.2.1', 'name':'D&D 5e · SRD 5.2.1'}]})
                if request.url.path == '/api/v1/editions/dnd5e-srd-5.2.1/entities':
                    kind = request.url.params.get('type', 'equipment')
                    return httpx.Response(200, json={'lang':lang, 'license':'CC-BY-4.0',
                        'attribution':'Isolated test catalogue', 'items':[
                            {'id':kind+'/wolf' if kind == 'monster' else kind+'/rope',
                             'name':'Wolf' if kind == 'monster' else 'Rope'}]})
                return httpx.Response(404)
            public = RulesProvider('https://rules.fixture', transport=httpx.MockTransport(public_rules))
            class BrowserRules(RulesFixture):
                editions = staticmethod(public.editions)
                options = staticmethod(public.options)
            codex.state.runtime.rules = BrowserRules()
        fixture = Fixture(hub_origin, codex_origin, hub, codex, owner, player,
                          campaign, owner_actor, directory, token_file)
        fixture._service_secret = secret
        fixture.refresh_membership()
        stack.enter_context(serve(hub, hub_socket))
        stack.enter_context(serve(codex, codex_socket))
        with httpx.Client(trust_env=False) as client:
            assert client.get(codex_origin+'/healthz').status_code == 200
            assert client.get(hub_origin+'/.well-known/jwks.json').status_code == 200
        yield fixture


def login(page, fixture, username):
    """Complete visible hub login + navigation to Codex + PKCE consent."""
    page.goto(fixture.hub_origin+'/login')
    page.locator('input[name="username"]').fill(username)
    page.locator('input[name="password"]').fill(PASSWORD)
    page.get_by_role('button', name='Se connecter', exact=True).click()
    page.wait_for_url(fixture.hub_origin+'/dashboard')
    page.get_by_role('link', name='Univers', exact=True).click()
    page.wait_for_url(fixture.codex_origin+'/')
    page.locator('form[action="/auth/start"] button').click()
    page.wait_for_url(fixture.hub_origin+'/oauth/authorize?**')
    page.locator('form[action="/oauth/authorize/confirm"] button').click()
    page.wait_for_url(fixture.codex_origin+'/**')
    response = page.context.request.get(fixture.codex_origin+'/auth/me')
    assert response.status == 200
    me = response.json()
    expected = fixture.owner if username == 'reviewadmin' else fixture.player
    assert me['subject'] == expected.id
    assert fixture.campaign.id in me['campaigns']
    assert 'access_token' not in me
    return me


def logout(page, fixture):
    """Use the page's logout form; verify the opaque session is invalidated."""
    page.goto(fixture.codex_origin+'/')
    page.locator('form[action="/auth/logout"] button').click()
    page.wait_for_url(fixture.codex_origin+'/**')
    assert page.context.request.get(fixture.codex_origin+'/auth/me').status == 401


def preflight():
    from playwright.sync_api import sync_playwright
    with live_fixture() as fixture, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for username in ('reviewadmin','reviewplayer'):
                context = browser.new_context(viewport={'width':390,'height':844})
                try:
                    page = context.new_page()
                    errors=[]
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    me = login(page, fixture, username)
                    assert page.evaluate('Object.keys(localStorage).length') == 0
                    assert page.evaluate('Object.keys(sessionStorage).length') == 0
                    assert 'eyJ' not in page.content()
                    assert 'access_token' not in page.url
                    cookie = next(c for c in context.cookies() if c['name']=='rpg-codex-dev-session')
                    assert cookie['httpOnly'] and cookie['sameSite']=='Lax'
                    assert len(cookie['value']) == 43
                    # Real HTTP current-membership check with the private service token.
                    assert fixture.codex.state.runtime.get().membership.check(me['subject'], fixture.campaign.id)['active']
                    logout(page, fixture)
                    assert not errors, errors
                    print(f'PASS SSO login/logout {username} viewport390')
                finally:
                    context.close()
        finally:
            browser.close()
    print('PASS isolated temporary state and both Uvicorn servers cleaned')

if __name__ == '__main__':
    preflight()
