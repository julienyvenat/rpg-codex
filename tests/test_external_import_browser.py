"""Independent external-universe import review, actual Hub SSO and Codex at 390px."""
import json
import os

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for isolated browser review', allow_module_level=True)
pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect, sync_playwright
from tests.studio_browser_harness import live_fixture, login


def open_import(page, fixture):
    login(page, fixture, 'reviewadmin')
    page.get_by_role('link', name='Ouvrir le Studio', exact=True).click()
    page.get_by_role('button', name='Importer un univers', exact=True).click()
    expect(page.get_by_role('heading', name='Importer un univers extérieur', exact=True)).to_be_visible()
    expect(page.get_by_role('combobox', name='Règles du nouvel univers', exact=True)).to_contain_text('D&D 5e · SRD 5.2.1')


def confirm(page):
    with page.expect_response(lambda response: response.request.method == 'POST'
                              and response.url.endswith('/external-import/confirm')) as result:
        page.get_by_role('button', name='Créer l’univers avec les fiches sélectionnées', exact=True).dblclick()
    assert result.value.status == 201, result.value.text()
    payload = result.value.request.post_data_json
    value = result.value.json()
    page.get_by_role('button', name='Modifier l’univers', exact=True).wait_for()
    expect(page.locator('#content').get_by_role('heading', name=payload['draft']['name'], exact=True)).to_be_visible()
    return value, payload


def test_json_upload_edit_selection_private_universe_and_duplicate_confirmation():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        page = context.new_page()
        errors, confirmations = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: confirmations.append(request) if request.method == 'POST'
                and request.url.endswith('/external-import/confirm') else None)
        secret = 'PRIVATE_IMPORTED_LORE </textarea><script>window.IMPORT_XSS=1</script>'
        rows = [{'name':'Ancien gardien', 'description':secret, 'type':'lore', 'visibility':'players'},
                {'name':'Fiche écartée', 'description':'EXCLUDED_SOURCE_CONTENT', 'type':'item'},
                {'name':'La falaise', 'description':'PRIVATE_CLIFF_SOURCE', 'type':'location'}]
        try:
            open_import(page, fixture)
            page.get_by_role('textbox', name='Nom du nouvel univers', exact=True).fill('Archives du levant')
            page.get_by_label('Document à importer', exact=True).set_input_files({
                'name':'archives.json', 'mimeType':'application/json',
                'buffer':json.dumps(rows, ensure_ascii=False).encode()})
            with page.expect_response(lambda response: '/external-import/file-preview?' in response.url) as preview:
                page.get_by_role('button', name='Préparer l’aperçu', exact=True).click()
            assert preview.value.status == 200, preview.value.text()
            expect(page.get_by_role('heading', name='Aperçu modifiable · 3 fiche(s)', exact=True)).to_be_visible()
            assert context.request.get(fixture.codex_origin+'/api/v1/universes').json()['total'] == 0
            page.get_by_role('textbox', name='Nom de la fiche · 1', exact=True).fill('Gardien du phare')
            page.get_by_role('combobox', name='Catégorie · 1', exact=True).select_option('npc')
            body = page.get_by_role('textbox', name='Contenu de la fiche · 1', exact=True)
            assert 'PRIVATE_IMPORTED_LORE' in body.input_value()
            body.fill(secret+' Texte corrigé par le propriétaire.')
            page.get_by_text('Fiche écartée', exact=True).click()
            page.get_by_role('checkbox', name='Importer cette fiche · 2', exact=True).uncheck()
            assert page.evaluate('window.IMPORT_XSS') is None
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            value, payload = confirm(page)
            assert value['count'] == 2 and value['replayed'] is False
            assert len(confirmations) == 1
            ident = value['universe_id'].split('/')[1]
            universe = context.request.get(fixture.codex_origin+'/api/v1/universes/'+ident+'?view=bilingual').json()
            assert universe['name']['fr'] == 'Archives du levant'
            assert universe['edition_id'] == 'dnd5e-srd-5.2.1'
            entities = context.request.get(fixture.codex_origin+'/api/v1/universes/'+ident+'/entities?lang=fr').json()
            assert entities['total'] == 2
            guardian = next(row for row in entities['items'] if row['type'] == 'npc')
            assert 'Gardien du phare' in str(guardian['name'])
            assert 'Texte corrigé par le propriétaire.' in str(guardian['body'])
            assert all(row['visibility'] == 'gm' and not row['field_visibility'] for row in entities['items'])
            assert 'EXCLUDED_SOURCE_CONTENT' not in str(entities)
            me = context.request.get(fixture.codex_origin+'/auth/me').json()
            replay = context.request.post(fixture.codex_origin+'/api/v1/external-import/confirm',
                headers={'Origin':fixture.codex_origin, 'X-CSRF-Token':me['csrf_token']}, data=payload)
            assert replay.status == 201, replay.text()
            assert replay.json()['replayed'] is True and replay.json()['universe_id'] == value['universe_id']
            assert context.request.get(fixture.codex_origin+'/api/v1/universes').json()['total'] == 1
            assert context.request.get(fixture.codex_origin+'/api/v1/universes/'+ident+'/entities?lang=fr').json()['total'] == 2
            page.get_by_role('button', name='PNJ', exact=True).click()
            page.locator('#content').get_by_role('button', name='Gardien du phare', exact=True).click()
            expect(page.locator('#content')).to_contain_text('PRIVATE_IMPORTED_LORE')
            assert page.evaluate('window.IMPORT_XSS') is None
            other = browser.new_context(viewport={'width':390, 'height':844})
            try:
                login(other.new_page(), fixture, 'reviewplayer')
                hidden = other.request.get(fixture.codex_origin+'/api/v1/universes/'+ident)
                assert hidden.status == 404 and 'PRIVATE_IMPORTED' not in hidden.text()
                assert other.request.get(fixture.codex_origin+'/api/v1/universes').json()['total'] == 0
            finally:
                other.close()
            assert not errors, errors
        finally:
            context.close(); browser.close()


def test_pasted_markdown_preview_and_confirmation_keep_text_in_private_cards():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        page = context.new_page()
        try:
            open_import(page, fixture)
            page.get_by_role('textbox', name='Nom du nouvel univers', exact=True).fill('Carnet des brumes')
            page.get_by_role('combobox', name='Source à importer', exact=True).select_option('paste')
            text = '# Le port\nSECRET_PASTE Les lanternes s’allument.\n\n# La tour\nUn passage oublié.'
            page.get_by_role('textbox', name='Texte ou Markdown à importer', exact=True).fill(text)
            page.get_by_role('button', name='Préparer l’aperçu', exact=True).click()
            expect(page.get_by_role('heading', name='Aperçu modifiable · 2 fiche(s)', exact=True)).to_be_visible()
            assert context.request.get(fixture.codex_origin+'/api/v1/universes').json()['total'] == 0
            expect(page.get_by_role('textbox', name='Contenu de la fiche · 1', exact=True)).to_have_value('SECRET_PASTE Les lanternes s’allument.')
            value, _ = confirm(page)
            assert value['count'] == 2
            entries = context.request.get(fixture.codex_origin+'/api/v1/universes/'+value['universe_id'].split('/')[1]+'/entities?lang=fr').json()
            assert entries['total'] == 2 and 'SECRET_PASTE' in str(entries)
            assert all(row['visibility'] == 'gm' for row in entries['items'])
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        finally:
            context.close(); browser.close()
