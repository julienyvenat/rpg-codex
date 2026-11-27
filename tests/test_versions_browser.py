"""Studio réel (hub + Chromium) : versions d'univers par campagne (mémoire de campagne, MC-12 à MC-15)."""
import os
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

from playwright.sync_api import sync_playwright, expect
from tests.studio_browser_harness import live_fixture, login


def test_studio_shows_the_campaign_version_and_promotes_explicitly():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            me = login(page, fixture, 'reviewadmin')
            headers = {'Origin':fixture.codex_origin, 'X-CSRF-Token':me['csrf_token']}
            api = fixture.codex_origin+'/api/v1/universes'
            def call(method, path, value=None):
                result = context.request.fetch(api+path, method=method, data=value, headers=headers)
                assert result.status in (200, 201), result.text()
                return result.json()
            call('POST', '', {'id':'universe/realm', 'owner_sub':me['subject'], 'edition_id':'dnd5e-srd-5.2.1', 'name':{'en':'Realm'}})
            call('POST', '/realm/entities', {'id':'npc/king', 'type':'npc', 'universe_id':'universe/realm', 'name':{'en':'King'}, 'tags':['alive']})
            campaign = fixture.campaign.id

            page.goto(fixture.codex_origin+'/studio')
            expect(page.locator('#new-universe')).to_be_enabled()
            page.locator('#universe').select_option('realm')
            page.get_by_label('Campagne à associer', exact=True).select_option(campaign)
            # Par défaut la campagne lit la base jusqu'au lancement de la partie (le hub lui donne alors sa version).
            expect(page.get_by_label('Point de départ de sa version', exact=True)).to_have_value('')
            page.get_by_label('Point de départ de sa version', exact=True).select_option('base')
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/realm/campaigns')) as linked:
                page.get_by_role('button', name='Associer la campagne', exact=True).click()
            assert linked.value.status == 201 and linked.value.request.post_data_json['version_from'] == 'base'

            # Le roi meurt en partie : seulement dans la version de la campagne.
            call('PATCH', '/realm/entities/npc/king?campaign_ref='+campaign, {'expected_revision':1, 'tags':['dead']})
            assert call('GET', '/realm/entities/npc/king')['tags'] == ['alive']
            page.locator('#campaign').select_option(campaign)  # recharge l'univers courant, servi par la version
            expect(page.get_by_text('ce qui change ici ne touche pas l’univers de base', exact=False)).to_be_visible()

            page.get_by_role('button', name='Versions', exact=True).click()
            expect(page.get_by_text('1 changement(s) propre(s)', exact=False)).to_be_visible()
            page.get_by_role('button', name='Voir et remonter ses changements', exact=True).click()
            page.get_by_label('Remonter · King · PNJ · Modifié', exact=True).check()
            page.get_by_role('button', name='Remonter dans l’univers de base', exact=True).click()
            expect(page.locator('#status')).to_have_text('1 changement(s) remonté(s) dans l’univers de base.')
            assert call('GET', '/realm/entities/npc/king')['tags'] == ['dead']
            assert errors == []
        finally:
            browser.close()
