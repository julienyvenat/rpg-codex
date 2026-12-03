"""Studio réel (hub + Chromium) : IA intégrée au Studio avec la clé du membre (lot 7). Le faux gm-agents fait ce que fait
le vrai : il écrit par le vrai MCP du codex avec le jeton de la session Studio du membre, dans la conversation reçue."""
import json
import os
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

import httpx
from playwright.sync_api import sync_playwright, expect
from rpg_codex.core.assistant import StudioAssistant
from tests.studio_browser_harness import live_fixture, login

KEY = 'sk-or-v1-member-browser-key'
HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


def test_creator_chats_with_their_own_ai_key_and_the_universe_is_written():
    with live_fixture() as fixture, sync_playwright() as pw:
        received = []

        def gm_agents(request):
            body = json.loads(request.content)
            received.append(body)
            if body['messages'][-1]['content'] == 'Avec une clé révoquée.':
                return httpx.Response(422, json={'error': {'code': 'validation_error', 'message': 'x',
                                                           'details': [{'code': 'member_key_rejected'}]}})
            bearer = request.headers['Authorization']
            response = httpx.post(fixture.codex_origin + '/mcp', timeout=8, headers={**HEADERS, 'Authorization': bearer}, json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'create_entity', 'arguments': {
                    'universe_id': body['universe_id'], 'conversation_id': body['conversation_id'], 'entity': {
                        'id': 'location/harbor', 'universe_id': body['universe_id'], 'type': 'location',
                        'name': {'en': 'Harbor', 'fr': 'Port des brumes'}}}}})
            ok = not response.json()['result'].get('isError')
            return httpx.Response(200, json={'reply': 'J’ai créé le Port des brumes.', 'stopped': None, 'request_id': 'x',
                                             'writes': [{'tool': 'creator_create_entity', 'ok': ok}]})
        fixture.codex.state.studio_assistant = StudioAssistant('http://127.0.0.1:9', development=True,
                                                               transport=httpx.MockTransport(gm_agents))
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            me = login(page, fixture, 'reviewadmin')
            headers = {'Origin': fixture.codex_origin, 'X-CSRF-Token': me['csrf_token']}
            api = fixture.codex_origin + '/api/v1/universes'
            created = context.request.fetch(api, method='POST', headers=headers, data={
                'id': 'universe/mists', 'owner_sub': me['subject'], 'edition_id': 'dnd5e-srd-5.2.1',
                'name': {'en': 'Mists', 'fr': 'Brumes'}})
            assert created.status == 201, created.text()

            page.goto(fixture.codex_origin + '/studio')
            expect(page.locator('#new-universe')).to_be_enabled()
            page.locator('#lang').select_option('fr')
            page.locator('#universe').select_option('mists')
            page.get_by_role('button', name='Assistant IA', exact=True).click()
            page.get_by_label('Clé du fournisseur (gardée dans cet onglet seulement)').fill(KEY)
            page.get_by_label('Message', exact=True).fill('Ajoute un port dans les brumes.')
            page.get_by_role('button', name='Envoyer', exact=True).click()
            expect(page.get_by_text('J’ai créé le Port des brumes.', exact=True)).to_be_visible(timeout=30000)
            expect(page.get_by_text('1 écriture(s) dans le codex', exact=True)).to_be_visible()
            expect(page.locator('#outline').get_by_role('button', name='Port des brumes')).to_be_visible()

            (body,) = received
            assert body['api_key'] == KEY and body['provider'] == 'openrouter' and body['model'] == 'openrouter/auto'
            assert body['universe_id'] == 'universe/mists' and body['messages'][-1]['content'] == 'Ajoute un port dans les brumes.'
            # Écriture de l'IA (provenance « ai ») dans la conversation du Studio, annulable.
            journal = context.request.fetch(api + '/mists/conversations?conversation_id=' + body['conversation_id'],
                                            headers=headers).json()
            (conversation,) = journal['items']
            assert conversation['undoable'] == 1
            assert conversation['groups'][0]['writes'] == [{'resource_id': 'location/harbor', 'resource_kind': 'entity',
                                                            'operation': 'create'}]
            # La clé n'est gardée ni dans le stockage du navigateur ni dans un cookie.
            stored = page.evaluate('() => JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage}) + document.cookie')
            assert KEY not in stored and all(KEY not in c['value'] for c in context.cookies())

            # Clé refusée par le fournisseur du membre : message clair, le texte du créateur est conservé.
            page.get_by_label('Message', exact=True).fill('Avec une clé révoquée.')
            page.get_by_role('button', name='Envoyer', exact=True).click()
            expect(page.locator('#status')).to_contain_text('Votre fournisseur IA a refusé la clé ou le modèle')
            expect(page.get_by_label('Message', exact=True)).to_have_value('Avec une clé révoquée.')

            # Annuler les écritures de la conversation depuis le même écran.
            page.once('dialog', lambda dialog: dialog.accept())
            page.get_by_role('button', name='Annuler les écritures de cette conversation', exact=True).click()
            expect(page.locator('#status')).to_have_text('Écritures annulées : 1.')
            assert errors == []
        finally:
            context.close()
            browser.close()
