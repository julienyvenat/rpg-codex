"""Independent mobile form review; actual loopback Hub SSO and Codex mutations."""
import os
import re

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for isolated browser review', allow_module_level=True)
pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect, sync_playwright
from tests.studio_browser_harness import live_fixture, login


def test_names_replace_manual_references():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            login(page, fixture, 'reviewadmin')

            expect(page.locator('#campaign option').filter(has_text='Studio independent review')).to_have_count(1)
            page.get_by_role('button', name='Nouvel univers', exact=True).click()
            page.get_by_role('button', name='Partir de zéro', exact=True).click()
            expect(page.get_by_label('Identifiant de l’univers', exact=True)).to_be_hidden()
            page.get_by_label('Nom · Français', exact=True).fill('Forêt des étoiles')
            expect(page.get_by_label('Règles de l’univers', exact=True)).to_contain_text('D&D 5e · SRD 5.2.1')
            with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/api/v1/universes')) as created:
                page.get_by_role('button', name='Créer l’univers', exact=True).click()
            assert created.value.status == 201, created.value.text()
            universe = created.value.json()
            assert re.fullmatch(r'universe/foret-des-etoiles-[0-9a-f]{8}', universe['id'])
            page.get_by_role('navigation', name='Navigation du Studio').get_by_role('button', name='Univers', exact=True).click()
            page.get_by_role('button', name='Modifier l’univers', exact=True).wait_for()
            expect(page.get_by_label('Campagne à associer', exact=True)).to_contain_text('Studio independent review')
            page.get_by_role('button', name='PNJ', exact=True).click()
            page.get_by_role('button', name='Créer · PNJ', exact=True).click()
            page.get_by_label('Nom · English', exact=True).fill('Forest guardian')
            page.get_by_label('Renseigner · Statistiques', exact=True).check()
            page.get_by_label('Rechercher par nom', exact=True).fill('wolf')
            page.get_by_role('button', name='Rechercher', exact=True).click()
            page.get_by_label('Choisir dans les résultats', exact=True).select_option(label='Wolf')
            with page.expect_response(lambda response: response.request.method == 'POST' and '/entities' in response.url) as made:
                page.get_by_role('button', name='Enregistrer', exact=True).click()
            assert made.value.status == 201, made.value.text()
            entity = made.value.json()
            assert re.fullmatch(r'npc/forest-guardian-[0-9a-f]{8}', entity['id'])
            assert entity['data']['stat_block']['base']['ref'] == 'rules:monster/wolf'
            page.get_by_role('button', name='Modifier la fiche', exact=True).wait_for()
            page.get_by_role('button', name='Modifier la fiche', exact=True).click()
            expect(page.get_by_label('Identifiant de la fiche', exact=True)).to_be_disabled()
            expect(page.get_by_label('Identifiant de la fiche', exact=True)).to_have_value(entity['id'].split('/')[1])
            expect(page.get_by_label('Choisir dans les résultats', exact=True)).to_have_value('rules:monster/wolf')
            page.get_by_label('Nom · English', exact=True).fill('Renamed guardian')
            with page.expect_response(lambda response: response.request.method == 'PATCH' and '/entities/' in response.url) as updated:
                page.get_by_role('button', name='Enregistrer', exact=True).click()
            assert updated.value.status == 200, updated.value.text()
            assert updated.value.json()['id'] == entity['id']
            page.get_by_role('button', name='Modifier la fiche', exact=True).wait_for()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
        finally:
            context.close()
            browser.close()
