"""Précision de style d'un PNJ, d'un lieu et d'une scène dans le Studio, avec un vrai hub et Chromium (direction
artistique, lot 3 ; facultatif : CODEX_TEST_HUB_ROOT)."""
import os

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)

from playwright.sync_api import expect, sync_playwright
from tests.studio_browser_harness import PASSWORD, live_fixture

ELEMENTS = [('npc/keeper', 'PNJ', 'Gardien', {}), ('location/port', 'Lieux', 'Port', {}),
            ('scenario/tale', None, 'Conte', {}), ('act/arrival', None, 'Arrivée', {'scenario_id': 'scenario/tale', 'position': 0}),
            ('scene/storm', 'Scènes', 'Tempête', {'act_id': 'act/arrival', 'position': 0})]


def test_creator_adds_changes_and_removes_a_precision_on_an_npc_a_place_and_a_scene(tmp_path):
    shots = os.environ.get('CODEX_REVIEW_SHOTS')
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CODEX_TEST_CHROMIUM') or None)
        page = browser.new_page(viewport={'width': 1200, 'height': 900})
        page.set_default_timeout(8000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        entered = page.context.request.post(fixture.hub_origin + '/api/v1/auth/login', headers={'Origin': fixture.hub_origin},
                                            data={'username': 'reviewadmin', 'password': PASSWORD})
        assert entered.ok, entered.text()
        page.goto(fixture.codex_origin + '/auth/login?return_to=/studio')
        page.wait_for_url(fixture.codex_origin + '/studio')
        token = page.context.request.get(fixture.codex_origin + '/auth/me').json()['csrf_token']
        write = {'Origin': fixture.codex_origin, 'X-CSRF-Token': token}
        created = page.context.request.post(fixture.codex_origin + '/api/v1/universes', headers=write,
            data={'id': 'universe/review-world', 'owner_sub': fixture.owner.id, 'edition_id': 'dnd5e-srd-5.2.1',
                  'name': {'fr': 'Monde'}})
        assert created.status == 201, created.text()
        for element, _, name, data in ELEMENTS:
            made = page.context.request.post(fixture.codex_origin + '/api/v1/universes/review-world/entities', headers=write,
                data={'id': element, 'universe_id': 'universe/review-world', 'type': element.split('/')[0],
                      'name': {'fr': name, 'en': name}, 'data': data})
            assert made.status == 201, made.text()
        page.reload()
        page.locator('#universe').select_option('review-world')
        page.wait_for_load_state('networkidle')

        def opened(nav, name):
            page.get_by_role('button', name=nav, exact=True).click()
            page.locator('#content').get_by_role('button', name=name, exact=True).click()
            expect(page.get_by_role('heading', name='Précision de style', exact=True)).to_be_visible()

        text = page.get_by_label('Précision de style · Français', exact=True)
        mode = page.get_by_label('Effet de la précision', exact=True)
        for element, nav, name, _ in ELEMENTS:
            if nav is None:
                continue
            opened(nav, name)
            if element == 'scene/storm':  # la suite de la page (rencontres, indices) s'affiche encore après la précision
                expect(page.locator('#content').get_by_role('heading', name='Rencontres', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='Retirer la précision', exact=True)).to_have_count(0)
            text.fill('Cicatrice <b>"l\'ancien"</b>')
            page.evaluate("document.getElementById('status').textContent = ''")  # le message précédent reste affiché
            page.get_by_role('button', name='Enregistrer la précision', exact=True).click()
            expect(page.get_by_text('Précision de style enregistrée', exact=False)).to_be_visible()
            page.get_by_role('button', name='Univers', exact=True).click()
            opened(nav, name)
            expect(text).to_have_value('Cicatrice <b>"l\'ancien"</b>')
            expect(mode).to_have_value('complete')
            if shots and element == 'npc/keeper':
                page.screenshot(path=shots + '/style-precision.png', full_page=True)
            mode.select_option('replace')
            text.fill('Néon froid')
            page.evaluate("document.getElementById('status').textContent = ''")  # le message précédent reste affiché
            page.get_by_role('button', name='Enregistrer la précision', exact=True).click()
            expect(page.get_by_text('Précision de style enregistrée', exact=False)).to_be_visible()
            saved = page.context.request.get(fixture.codex_origin + '/api/v1/universes/review-world/style-precisions/' + element)
            assert (saved.json()['mode'], saved.json()['text']['fr'], saved.json()['revision']) == ('replace', 'Néon froid', 2)
            page.once('dialog', lambda dialog: dialog.accept())
            page.get_by_role('button', name='Retirer la précision', exact=True).click()
            expect(page.get_by_text('Précision de style retirée', exact=False)).to_be_visible()
            expect(text).to_have_value('')
            assert page.context.request.get(fixture.codex_origin + '/api/v1/universes/review-world/style-precisions/'
                                            + element).json()['revision'] is None
        # Vide : refusé sans appel, la fiche reste sans précision.
        opened('PNJ', 'Gardien')
        page.get_by_role('button', name='Enregistrer la précision', exact=True).click()
        expect(page.get_by_text('Écrivez la précision', exact=False)).to_be_visible()
        page.set_viewport_size({'width': 390, 'height': 800})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert errors == []
        browser.close()
