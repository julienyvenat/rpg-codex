"""Studio réel (hub + Chromium) : univers par chat, lots 3 à 5. L'IA du créateur écrit par le vrai serveur MCP ; le
créateur voit le tableau de bord et la liste de tâches, tranche un avant / après et annule une écriture de la conversation."""
import os
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

import httpx
from playwright.sync_api import sync_playwright, expect
from tests.studio_browser_harness import PASSWORD, live_fixture, login

HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


def test_creator_reviews_dashboard_before_after_and_undo_in_the_studio():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            me = login(page, fixture, 'reviewadmin')
            headers = {'Origin': fixture.codex_origin, 'X-CSRF-Token': me['csrf_token']}
            api = fixture.codex_origin + '/api/v1/universes'

            def rest(method, path, value=None):
                result = context.request.fetch(api + path, method=method, data=value, headers=headers)
                assert result.status in (200, 201), result.text()
                return result.json()
            rest('POST', '', {'id': 'universe/realm', 'owner_sub': me['subject'], 'edition_id': 'dnd5e-srd-5.2.1',
                              'name': {'en': 'Realm', 'fr': 'Royaume'}})
            rest('POST', '/realm/entities', {'id': 'npc/king', 'type': 'npc', 'universe_id': 'universe/realm',
                                             'name': {'en': 'King', 'fr': 'Roi'}, 'body': {'en': 'Written by hand', 'fr': None}})

            # L'IA du créateur (son propre jeton, comme son Claude via la passerelle) écrit par MCP.
            _, cookie = fixture.hub.state.accounts.login('reviewadmin', PASSWORD, 'mcp-client')
            bearer = fixture.hub.state.issuer.user_token(cookie, 'rpg-codex')['access_token']

            def mcp(name, arguments):
                response = httpx.post(fixture.codex_origin + '/mcp', headers={**HEADERS, 'Authorization': 'Bearer ' + bearer},
                                      json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})
                result = response.json()['result']
                assert not result.get('isError'), result
                return result['structuredContent']
            mcp('create_entity', {'universe_id': 'universe/realm', 'conversation_id': 'chat-1', 'entity': {
                'id': 'location/castle', 'universe_id': 'universe/realm', 'type': 'location', 'name': {'en': 'Castle', 'fr': 'Château'},
                'data': {'population': 50}}})
            waiting = mcp('update_entity', {'universe_id': 'universe/realm', 'entity_id': 'npc/king', 'conversation_id': 'chat-1',
                                            'patch': {'expected_revision': 1, 'body': {'en': 'Rewritten by the AI', 'fr': None}}})
            assert waiting['pending_change']['status'] == 'pending'

            page.goto(fixture.codex_origin + '/studio')
            expect(page.locator('#new-universe')).to_be_enabled()
            page.locator('#lang').select_option('fr')
            page.locator('#universe').select_option('realm')

            # Tableau de bord : le bilan et les manques que l'IA lit aussi par MCP.
            page.get_by_role('button', name='Tableau de bord', exact=True).click()
            board = mcp('get_universe_dashboard', {'universe_id': 'universe/realm'})
            expect(page.get_by_text(board['summary']['fr'], exact=True)).to_be_visible()
            expect(page.get_by_text('Château n’a aucun PNJ.', exact=True)).to_be_visible()
            expect(page.get_by_text('Liste de tâches · 0 prête(s) sur 3', exact=True)).to_be_visible()
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/realm/tasks/launch')) as launched:
                page.get_by_role('button', name='Lancer la liste de tâches', exact=True).click()
            assert launched.value.status == 200

            # Avant / après : rien ne change tant que le créateur n'a pas choisi.
            assert rest('GET', '/realm/entities/npc/king?view=bilingual')['body']['en'] == 'Written by hand'
            page.get_by_role('button', name='À confirmer', exact=True).click()
            expect(page.get_by_text('Avant (votre version)', exact=True)).to_be_visible()
            expect(page.get_by_text('Rewritten by the AI', exact=True)).to_be_visible()
            page.get_by_role('button', name='Confirmer la nouvelle version · Roi', exact=True).click()
            expect(page.locator('#status')).to_have_text('Nouvelle version confirmée.')
            assert rest('GET', '/realm/entities/npc/king?view=bilingual')['body']['en'] == 'Rewritten by the AI'

            # Annuler le dernier appel de la conversation : la version confirmée est défaite, le château reste.
            expect(page.get_by_text('Conversation chat-1', exact=True)).to_be_visible()
            page.get_by_role('button', name='Annuler le dernier appel', exact=True).click()
            expect(page.locator('#status')).to_have_text('1 écriture(s) annulée(s).')
            assert rest('GET', '/realm/entities/npc/king?view=bilingual')['body']['en'] == 'Written by hand'
            assert rest('GET', '/realm/entities/location/castle')['id'] == 'location/castle'
            assert not errors, errors
        finally:
            context.close()
            browser.close()
