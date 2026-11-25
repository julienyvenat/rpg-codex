"""Studio, onglet Capacités : navigateur réel à 390 px, hub/codex loopback (ignoré sans fixture hub)."""
import pytest

playwright = pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect, sync_playwright

try:
    from tests.studio_browser_harness import live_fixture, login
except ImportError as error:  # hub non installé à côté du dépôt
    pytest.skip('Fixture hub indisponible : %s' % error, allow_module_level=True)


def test_ability_tab_creation_labels_and_390px_layout():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
        try:
            login(page, fixture, 'reviewadmin')
            page.get_by_role('button', name='Nouvel univers', exact=True).click()
            page.get_by_role('button', name='Partir de zéro', exact=True).click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('ability-world')
            page.get_by_label('Nom · English', exact=True).fill('Ability world')
            page.get_by_role('button', name='Créer l’univers', exact=True).click()
            page.get_by_role('navigation', name='Navigation du Studio').get_by_role('button', name='Univers', exact=True).click()
            page.get_by_role('button', name='Associer la campagne', exact=True).wait_for()
            page.get_by_role('button', name='Capacités', exact=True).click()
            page.get_by_role('button', name='Créer · Capacités', exact=True).click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de la fiche', exact=True).fill('night-sight')
            page.get_by_label('Nom · English', exact=True).fill('Night sight')
            page.get_by_label('Nom · Français', exact=True).fill('Vision nocturne')
            page.get_by_label('Effet · English', exact=True).fill('The bearer sees in the dark.')
            page.get_by_label('Effet · Français', exact=True).fill('Le porteur voit dans le noir.')
            page.get_by_label('Coût · English', exact=True).fill('One prayer')
            page.get_by_label('Renseigner · Usages', exact=True).check()
            page.get_by_label('Utilisations maximales', exact=True).fill('2')
            page.get_by_label('Récupération', exact=True).select_option('long_rest')
            assert page.get_by_role('option', name='Repos long').count() == 1
            for label in ('Catégorie', 'Usages', 'Prérequis'):
                assert page.get_by_text(label).count() >= 1, label
            assert page.get_by_text('Relation', exact=True).count() == 0 and page.get_by_text('Relation :').count() == 0
            overflow = page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
            assert overflow <= 0, overflow
            with page.expect_response(lambda r: r.request.method == 'POST' and '/entities' in r.url) as response:
                page.get_by_role('button', name='Enregistrer', exact=True).click()
            assert response.value.status == 201, response.value.request.post_data_json
            page.get_by_role('button', name='Modifier la fiche', exact=True).wait_for()
            body = page.locator('main').inner_text()
            assert 'Effet :' in body and 'Catégorie : other' in body and 'Relation :' not in body, body
            assert page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth') <= 0
            stored = context.request.get(fixture.codex_origin + '/api/v1/universes/ability-world/entities/ability/night-sight?view=bilingual').json()
            assert stored['data']['effect'] == {'en': 'The bearer sees in the dark.', 'fr': 'Le porteur voit dans le noir.'}
            assert stored['data']['usage'] == {'max_uses': 2, 'recharge': 'long_rest'}
            assert not errors, errors
        finally:
            browser.close()
