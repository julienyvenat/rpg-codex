"""Studio réel (hub + Chromium) : un PNJ improvisé en partie apparaît marqué « improvisé », avec un filtre (PS-13, lot 6)."""
import os
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

from playwright.sync_api import sync_playwright, expect
from tests.studio_browser_harness import live_fixture, login


def test_an_npc_improvised_in_a_game_is_marked_and_filtered_in_the_studio():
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

            def call(method, path, value=None):
                result = context.request.fetch(api + path, method=method, data=value, headers=headers)
                assert result.status in (200, 201), result.text()
                return result.json()
            call('POST', '', {'id': 'universe/realm', 'owner_sub': me['subject'], 'edition_id': 'dnd5e-srd-5.2.1',
                              'name': {'en': 'Realm'}})
            call('POST', '/realm/entities', {'id': 'npc/king', 'type': 'npc', 'universe_id': 'universe/realm',
                                             'name': {'en': 'King'}})
            campaign = fixture.campaign.id
            call('POST', '/realm/campaigns', {'campaign_ref': campaign, 'version_from': 'base'})
            # En partie, le MJ invente un passeur : créé dans la version de la campagne, marqué « improvisé ».
            call('POST', '/realm/entities?campaign_ref=' + campaign, {'id': 'npc/ferryman', 'type': 'npc',
                 'universe_id': 'universe/realm', 'name': {'en': 'Ferryman'}})
            call('POST', '/realm/improvisations?campaign_ref=' + campaign,
                 {'resource_id': 'npc/ferryman', 'session_ref': 'session/s1', 'author_kind': 'human_gm'})

            page.goto(fixture.codex_origin + '/studio')
            expect(page.locator('#new-universe')).to_be_enabled()
            page.locator('#universe').select_option('realm')
            page.locator('#campaign').select_option(campaign)
            page.get_by_role('button', name='PNJ', exact=True).click()
            items = page.locator('ul.list li')
            expect(items).to_have_count(2)
            expect(items.filter(has_text='Ferryman').get_by_text('Improvisé en partie', exact=True)).to_be_visible()
            expect(items.filter(has_text='King').get_by_text('Improvisé en partie', exact=True)).to_have_count(0)
            page.get_by_label('Seulement ce qui a été improvisé en partie', exact=True).check()
            expect(items).to_have_count(1)
            items.get_by_role('button', name='Ferryman', exact=True).click()
            expect(page.get_by_text('Improvisé en partie · MJ humain · session/s1', exact=True)).to_be_visible()
            # L'univers de base, sans campagne, n'a reçu aucune improvisation : pas de filtre.
            page.locator('#campaign').select_option('')
            page.get_by_role('button', name='PNJ', exact=True).click()
            expect(page.locator('ul.list li')).to_have_count(1)
            expect(page.get_by_label('Seulement ce qui a été improvisé en partie', exact=True)).to_have_count(0)
            assert errors == []
        finally:
            browser.close()
