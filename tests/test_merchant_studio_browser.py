"""Studio réel (hub + Chromium) : la créatrice prépare un marchand dans une scène, sans JSON (BU-15, YVE-566)."""
import os
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

from playwright.sync_api import sync_playwright, expect
from tests.studio_browser_harness import live_fixture, login

SHOTS = os.environ.get('MERCHANT_SHOTS_DIR')
TRICKY = 'Brann l\'Enclume "le Fort" <b>gras</b>'


def open_scene(page):
    page.goto(page.url.split('/studio')[0] + '/studio')
    # Seul univers du compte : le Studio l'ouvre de lui-même ; choisir ici relancerait un chargement en travers du clic.
    expect(page.get_by_role('heading', name='Realm', exact=True)).to_be_visible()
    page.get_by_role('button', name='Préparation', exact=True).click()
    page.get_by_role('button', name='Ouvrir la préparation · Dock', exact=True).click()
    expect(page.get_by_role('heading', name='Préparation · Dock')).to_be_visible()


def shot(page, name):
    if SHOTS:
        page.screenshot(path=f'{SHOTS}/{name}.png', full_page=True)


def test_the_creator_prepares_edits_and_deletes_a_merchant_in_the_studio():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('dialog', lambda dialog: dialog.accept())
        try:
            me = login(page, fixture, 'reviewadmin')
            headers = {'Origin': fixture.codex_origin, 'X-CSRF-Token': me['csrf_token']}
            api = fixture.codex_origin + '/api/v1/universes'

            def call(method, path, value=None, ok=(200, 201, 204)):
                result = context.request.fetch(api + path, method=method, data=value, headers=headers)
                assert result.status in ok, result.text()
                return result.json() if result.status != 204 else None
            call('POST', '', {'id': 'universe/realm', 'owner_sub': me['subject'], 'edition_id': 'dnd5e-srd-5.2.1',
                              'name': {'en': 'Realm'}})
            for entity in ({'id': 'scenario/light', 'type': 'scenario', 'data': {'premise': {'en': 'Dark'}}},
                           {'id': 'act/one', 'type': 'act', 'data': {'scenario_id': 'scenario/light', 'position': 0}},
                           {'id': 'scene/dock', 'type': 'scene', 'data': {'act_id': 'act/one', 'position': 0}}):
                call('POST', '/realm/entities', {'universe_id': 'universe/realm', 'name': {'en': entity['id'].split('/')[1].title()},
                                                 **entity})

            def merchants():
                return call('GET', '/realm/prepared?kind=merchant&owner_id=scene/dock')['items']
            open_scene(page)
            card = page.locator('article').filter(has_text='Marchand')
            expect(card).to_have_count(0)
            page.get_by_role('button', name='Ajouter un marchand', exact=True).click()
            form = page.locator('form.merchant-form')
            expect(form).to_be_visible()
            shot(page, '1-formulaire-vide')

            # Essais de casse : rien ne s'écrit tant que le formulaire est invalide, la saisie reste.
            save = form.get_by_role('button', name='Enregistrer le marchand')
            save.click()
            expect(page.locator('#status')).to_have_text('Donnez un nom au marchand.')
            form.get_by_label('Nom du marchand (français)').fill(TRICKY)
            save.click()
            expect(page.locator('#status')).to_contain_text('Ajoutez une marchandise')
            form.get_by_label('Type de marchand').select_option('blacksmith')
            form.get_by_label('Taille du lieu').select_option('town')
            form.get_by_label('Difficulté de marchandage').fill('99')
            save.click()
            expect(page.locator('#status')).to_contain_text('entier de 1 à 40')
            form.get_by_label('Difficulté de marchandage').fill('15')
            form.get_by_role('button', name='Ajouter une marchandise').click()
            form.get_by_label('Marchandise 1 · nom').fill('Lame elfique')
            form.get_by_label('Marchandise 1 · prix en po').fill('-3')
            save.click()
            expect(page.locator('#status')).to_contain_text('Marchandise 1 : le prix')
            form.get_by_label('Marchandise 1 · prix en po').fill('250')
            form.get_by_label('Marchandise 1 · cachée').check()
            form.get_by_role('button', name='Ajouter une marchandise').click()
            form.get_by_label('Marchandise 2 · nom').fill('Corde')
            form.get_by_label('Marchandise 2 · quantité').fill('3')
            form.get_by_role('button', name='Ajouter une marchandise').click()
            form.get_by_role('button', name='Retirer la marchandise 3').click()
            expect(form.get_by_label('Marchandise 3 · nom')).to_have_count(0)
            assert merchants() == []
            shot(page, '2-formulaire-rempli')

            save.dblclick()  # double clic : un seul marchand
            expect(page.locator('#status')).to_contain_text('Marchand enregistré')
            card = page.locator('article').filter(has_text='Marchand')
            expect(card).to_have_count(1)
            rows = merchants()
            assert len(rows) == 1 and rows[0]['origin'] == 'creator' and rows[0]['corrected'] is True
            data = rows[0]['data']
            assert data['name'] == {'fr': TRICKY} and data['kind'] == 'blacksmith' and data['settlement'] == 'town'
            assert data['haggle_dc'] == 15 and data['buys'] is True
            assert [(i['name']['en'], i['price'].get('gp'), i['quantity'], i['hidden']) for i in data['stock']] == [
                ('Lame elfique', 250, 1, True), ('Corde', None, 3, False)]
            # Le nom s'affiche tel quel : aucune balise n'est interprétée.
            expect(card.get_by_role('heading')).to_contain_text(TRICKY)
            expect(card.locator('b')).to_have_count(0)
            expect(card.get_by_text('Lame elfique × 1 · 250 po (cachée)')).to_be_visible()
            expect(card.get_by_role('button', name='Regénérer')).to_have_count(0)
            shot(page, '3-carte-marchand')

            # Rechargement : le marchand est toujours là.
            open_scene(page)
            expect(page.locator('article').filter(has_text='Marchand')).to_have_count(1)

            # Modification dans le même formulaire ; deux onglets : le second reçoit un conflit sans perdre sa saisie.
            second = context.new_page()
            second.goto(page.url)
            open_scene(second)
            second.get_by_role('button', name='Modifier · Marchand').click()
            second.get_by_label('Difficulté de marchandage').fill('30')
            page.get_by_role('button', name='Modifier · Marchand').click()
            edit = page.locator('form.merchant-form')
            expect(edit.get_by_label('Nom du marchand (français)')).to_have_value(TRICKY)
            expect(edit.get_by_label('Marchandise 1 · cachée')).to_be_checked()
            edit.get_by_label('Difficulté de marchandage').fill('18')
            edit.get_by_label('Rachète ce que les joueurs vendent').uncheck()
            edit.get_by_role('button', name='Enregistrer le marchand').click()
            expect(page.locator('#status')).to_contain_text('Marchand enregistré')
            row = merchants()[0]
            assert row['data']['haggle_dc'] == 18 and row['data']['buys'] is False and row['revision'] == 2
            second.get_by_role('button', name='Enregistrer le marchand').click()
            expect(second.locator('#status')).to_contain_text('Conflit de révision')
            expect(second.get_by_label('Difficulté de marchandage')).to_have_value('30')
            assert merchants()[0]['data']['haggle_dc'] == 18
            second.close()

            # Nom très long : 5 000 caractères passent, 40 000 dépassent la borne d'un élément et sont refusés, saisie gardée.
            page.get_by_role('button', name='Modifier · Marchand').click()
            edit = page.locator('form.merchant-form')
            edit.get_by_label('Nom du marchand (français)').fill('x' * 5000)
            edit.get_by_role('button', name='Enregistrer le marchand').click()
            expect(page.locator('article').filter(has_text='Marchand').get_by_role('heading').first).to_contain_text('x' * 100)
            assert merchants()[0]['data']['name'] == {'fr': 'x' * 5000} and merchants()[0]['revision'] == 3
            page.get_by_role('button', name='Modifier · Marchand').click()
            edit = page.locator('form.merchant-form')
            edit.get_by_label('Nom du marchand (français)').fill('y' * 40000)
            edit.get_by_role('button', name='Enregistrer le marchand').click()
            expect(page.locator('#status')).to_contain_text('Certains champs sont invalides')
            expect(page.locator('#status')).to_have_class('error')
            expect(page.get_by_label('Nom du marchand (français)')).to_have_value('y' * 40000)
            assert merchants()[0]['data']['name'] == {'fr': 'x' * 5000}
            page.get_by_role('button', name='Annuler').click()  # confirm() accepté : brouillon abandonné

            # Supprimé ailleurs entre-temps : l'enregistrement échoue sans effacer la saisie.
            page.get_by_role('button', name='Modifier · Marchand').click()
            page.get_by_label('Difficulté de marchandage').fill('22')
            call('DELETE', f"/realm/prepared/{row['id'].split('/')[1]}?expected_revision=3")
            page.get_by_role('button', name='Enregistrer le marchand').click()
            expect(page.locator('#status')).to_have_class('error')
            expect(page.get_by_label('Difficulté de marchandage')).to_have_value('22')
            page.get_by_role('button', name='Annuler').click()

            # Suppression par la créatrice.
            open_scene(page)
            expect(page.locator('article').filter(has_text='Marchand')).to_have_count(0)
            page.get_by_role('button', name='Ajouter un marchand', exact=True).click()
            form = page.locator('form.merchant-form')
            form.get_by_label('Nom du marchand (français)').fill('Colporteur')
            form.get_by_label('Type de marchand').select_option('general_store')
            form.get_by_label('Taille du lieu').select_option('village')
            form.get_by_role('button', name='Enregistrer le marchand').click()
            card = page.locator('article').filter(has_text='Marchand')
            expect(card.get_by_text('Stock généré à la table')).to_be_visible()
            assert merchants()[0]['key'] == '1' and merchants()[0]['data']['stock'] == []
            card.get_by_role('button', name='Supprimer · Marchand').click()
            expect(page.locator('article').filter(has_text='Marchand')).to_have_count(0)
            assert merchants() == []
            shot(page, '4-apres-suppression')
            assert errors == []
        finally:
            browser.close()
