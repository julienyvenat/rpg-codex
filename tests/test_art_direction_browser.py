"""Écran « Direction artistique » du Studio avec un vrai hub et Chromium (facultatif : CODEX_TEST_HUB_ROOT)."""
import os

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)

from playwright.sync_api import expect, sync_playwright
from rpg_codex.domain.interface_theme import TITLE_FONTS, conform
from tests.studio_browser_harness import PASSWORD, live_fixture


def test_creator_fills_reopens_and_empties_the_sheet(tmp_path):
    shots = os.environ.get('CODEX_REVIEW_SHOTS')
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CODEX_TEST_CHROMIUM') or None)
        page = browser.new_page(viewport={'width': 1200, 'height': 900})
        page.set_default_timeout(8000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        # Connexion par l'API du hub (l'interface du hub n'a pas besoin d'être construite), puis le vrai parcours SSO.
        entered = page.context.request.post(fixture.hub_origin + '/api/v1/auth/login', headers={'Origin': fixture.hub_origin},
                                            data={'username': 'reviewadmin', 'password': PASSWORD})
        assert entered.ok, entered.text()
        page.goto(fixture.codex_origin + '/auth/login?return_to=/studio')
        page.wait_for_url(fixture.codex_origin + '/studio')
        token = page.context.request.get(fixture.codex_origin + '/auth/me').json()['csrf_token']
        created = page.context.request.post(fixture.codex_origin + '/api/v1/universes',
            headers={'Origin': fixture.codex_origin, 'X-CSRF-Token': token},
            data={'id': 'universe/review-world', 'owner_sub': fixture.owner.id, 'edition_id': 'dnd5e-srd-5.2.1',
                  'name': {'fr': 'Monde'}})
        assert created.status == 201, created.text()
        page.reload()
        page.locator('#universe').select_option('review-world')
        page.wait_for_load_state('networkidle')  # l'univers se charge, puis son écran s'affiche

        def opened():
            page.get_by_role('button', name='Direction artistique', exact=True).click()
            expect(page.get_by_role('heading', name='Direction artistique', exact=True)).to_be_visible()
        opened()
        expect(page.get_by_text('Fiche vide', exact=False)).to_be_visible()
        page.get_by_label('Style des images · Français', exact=True).fill('Gravure sombre')
        page.get_by_role('button', name='Ajouter une couleur', exact=True).click()
        page.get_by_label('Couleur 1', exact=True).fill('#112233')
        page.get_by_label('Accent propre à l’univers', exact=False).check()
        page.get_by_label('Couleur d’accent', exact=True).fill('#22d3ee')  # trop proche du cyan « bonus » (lot 6)
        fonts = page.get_by_label('Police des titres', exact=True)
        assert fonts.locator('option').all_inner_texts() == ['Celle de la charte (Cinzel)', *TITLE_FONTS]
        fonts.select_option('Orbitron')
        assert page.get_by_label('Couleur 1', exact=True).bounding_box()['height'] >= 44  # couleur visible et cliquable
        if shots:
            page.screenshot(path=shots + '/art-direction.png', full_page=True)
        page.get_by_role('button', name='Enregistrer', exact=True).click()
        expect(page.get_by_text('Modifiée par le créateur · révision 1')).to_be_visible()
        applied = conform('#22d3ee')[0]
        expect(page.locator('#status')).to_contain_text(
            'Accent #22d3ee trop proche de la couleur de sens « bonus » : remplacé par la teinte voisine ' + applied)
        if shots:
            page.screenshot(path=shots + '/art-direction-adjusted.png', full_page=True)
        page.get_by_role('button', name='Univers', exact=True).click()
        opened()
        expect(page.get_by_label('Style des images · Français', exact=True)).to_have_value('Gravure sombre')
        expect(page.get_by_label('Couleur 1', exact=True)).to_have_value('#112233')
        expect(page.get_by_label('Couleur d’accent', exact=True)).to_have_value(applied)
        expect(page.get_by_label('Police des titres', exact=True)).to_have_value('Orbitron')
        page.get_by_label('Style des images · Français', exact=True).fill('')
        page.get_by_role('button', name='Retirer la couleur 1', exact=True).click()
        page.get_by_label('Accent propre à l’univers', exact=False).uncheck()
        page.get_by_role('button', name='Enregistrer', exact=True).click()
        expect(page.get_by_text('Modifiée par le créateur · révision 2')).to_be_visible()
        page.set_viewport_size({'width': 390, 'height': 800})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert errors == []
        browser.close()
