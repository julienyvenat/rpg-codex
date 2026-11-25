"""Real hub + Chromium: « Nouvel univers », vérification et prêt à jouer (lot 4)."""
from io import BytesIO
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

from playwright.sync_api import sync_playwright, expect
from tests.studio_browser_harness import live_fixture, login


def notes_zip():
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as archive:
        archive.writestr('Vault/Lieux/Port.md', '---\ndepart: true\n---\n# Port des brumes\nUn port <img src=x onerror=window.xss=1>.')
        archive.writestr('Vault/PNJ/Ilda.md', 'La passeuse.')
        archive.writestr('Vault/Scénarios/Brume.md', '# La brume monte\nUn mystère.')
        archive.writestr('Vault/.obsidian/app.json', '{}')
    return buffer.getvalue()


def test_new_universe_four_starts_review_and_ready_to_play():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 390, 'height': 844}).new_page()
        errors, external = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
        page.on('request', lambda request: external.append(request.url) if not request.url.startswith((fixture.hub_origin, fixture.codex_origin, 'blob:')) else None)
        page.on('dialog', lambda dialog: dialog.accept())
        button = lambda name: page.get_by_role('button', name=name, exact=True)
        nav = lambda name: page.get_by_role('navigation', name='Navigation du Studio').get_by_role('button', name=name, exact=True)
        try:
            login(page, fixture, 'reviewadmin')

            # U-1 : une seule entrée, quatre points de départ.
            button('Nouvel univers').click()
            for name in ('Partir d’un exemple', 'Importer des notes', 'Générer avec l’IA', 'Partir de zéro'):
                expect(button(name)).to_be_visible()
            assert page.locator('#generate').count() == 0
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')

            # Exemple → vérification (U-2, U-3).
            button('Partir d’un exemple').click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('demo-world')
            button('Créer l’univers').click()
            expect(page.get_by_role('heading', name='Vérification des fiches', exact=True)).to_be_visible()
            for heading in ('Lieux · 3', 'PNJ · 1', 'Factions · 1', 'Lore · 1', 'Scénarios · 1', 'Autres fiches · 1'):
                expect(page.get_by_role('heading', name=heading, exact=True)).to_be_visible()
            expect(page.get_by_text('Toutes les ressources sont « MJ seul ».', exact=True)).to_be_visible()
            assert page.locator('.badge.gm').count() == 8 and page.locator('.badge.players').count() == 0
            button('Garder · Mara').click()
            expect(page.get_by_text('1 fiche(s) vérifiée(s) sur 8.', exact=False)).to_be_visible()
            button('Retirer · The first lantern').click()
            expect(page.get_by_role('heading', name='Lore · 0', exact=True)).to_be_visible()
            # Modifier revient sur la vérification ; la visibilité « joueurs » est signalée puis annulée en bloc.
            button('Modifier · The coast').click()
            page.get_by_label('Visibilité de la ressource', exact=True).select_option('players')
            button('Enregistrer').click()
            expect(page.get_by_role('heading', name='Vérification des fiches', exact=True)).to_be_visible()
            expect(page.locator('.badge.players')).to_have_count(1)
            button('Tout passer en MJ seul').click()
            expect(page.get_by_text('Toutes les ressources sont « MJ seul ».', exact=True)).to_be_visible()

            # Prêt à jouer (U-4, U-5).
            button('Continuer vers « Prêt à jouer »').click()
            expect(page.get_by_label('Minimum jouable : 4 sur 4', exact=True)).to_have_attribute('value', '4')
            expect(button('Lancer une partie')).to_be_enabled()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')

            # De zéro : 2/4, lancement inactif, puis scénario et lieu de départ.
            button('Nouvel univers').click()
            button('Partir de zéro').click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('blank-world')
            page.get_by_label('Nom · Français', exact=True).fill('Monde vierge')
            button('Créer l’univers').click()
            expect(page.get_by_text('Aucune fiche pour le moment', exact=False)).to_be_visible()
            nav('Prêt à jouer').click()
            expect(page.get_by_label('Minimum jouable : 2 sur 4', exact=True)).to_have_attribute('value', '2')
            expect(button('Lancer une partie')).to_be_disabled()
            button('Créer un scénario').click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de la fiche', exact=True).fill('opening')
            page.get_by_label('Nom · Français', exact=True).fill('Ouverture')
            button('Enregistrer').click()
            expect(page.get_by_label('Minimum jouable : 3 sur 4', exact=True)).to_have_attribute('value', '3')
            expect(button('Lancer une partie')).to_be_disabled()

            # Import de notes Obsidian → même vérification, lieu de départ repris du front matter.
            button('Nouvel univers').click()
            button('Importer des notes').click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('vault-world')
            page.get_by_label('Nom · Français', exact=True).fill('Coffre')
            page.get_by_label('Notes à importer (ZIP)', exact=True).set_input_files({'name': 'vault.zip', 'mimeType': 'application/zip', 'buffer': notes_zip()})
            button('Créer l’univers').click()
            expect(page.get_by_text('3 fiche(s) importée(s), 1 fichier(s) ignoré(s).', exact=False)).to_be_visible()
            expect(page.get_by_role('heading', name='Vérification des fiches', exact=True)).to_be_visible()
            expect(page.get_by_text('Lieu de départ', exact=True)).to_be_visible()
            nav('Prêt à jouer').click()
            expect(button('Lancer une partie')).to_be_enabled()
            assert page.evaluate('window.xss') is None

            # Génération IA : univers créé puis guide vers l’architecte et la vérification.
            button('Nouvel univers').click()
            button('Générer avec l’IA').click()
            page.get_by_text('Options avancées · identifiant', exact=True).click()
            page.get_by_label('Identifiant de l’univers', exact=True).fill('ai-world')
            page.get_by_label('Nom · Français', exact=True).fill('Monde IA')
            button('Créer l’univers').click()
            expect(page.get_by_label('Référence de l’univers', exact=True)).to_have_value('codex:universe/ai-world')
            button('Vérifier les fiches générées').click()
            expect(page.get_by_role('heading', name='Vérification des fiches', exact=True)).to_be_visible()
            assert not errors and not external, (errors, external)
        finally:
            browser.close()
