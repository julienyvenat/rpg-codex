"""Changement de style dans le Studio, avec un vrai hub et Chromium (direction artistique, lot 4 : DAU-13 à DAU-15 ;
facultatif : CODEX_TEST_HUB_ROOT). rpg-media est simulé : révisions de fiche par image et fichiers."""
import os

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)

from playwright.sync_api import expect, sync_playwright
from sqlmodel import select

from rpg_codex.domain.models import NpcIdentity, PreparedElement, UniverseTask
from rpg_codex.domain.preparation import element_id
from tests.studio_browser_harness import PASSWORD, live_fixture
from tests.test_maps import png

U = 'universe/review-world'
ENTITIES = [('npc/keeper', 'Gardien', {}), ('npc/sailor', 'Marin', {}), ('location/port', 'Port', {}),
            ('scenario/tale', 'Conte', {}), ('act/arrival', 'Arrivée', {'scenario_id': 'scenario/tale', 'position': 0}),
            ('scene/storm', 'Tempête', {'act_id': 'act/arrival', 'position': 0})]


def ref(n):
    return f'media:asset/{n:08x}-0000-4000-8000-000000000000'


class Media:
    """rpg-media simulé : les images 1 à 3 faites avec la révision 1 de la fiche, la 4 avec la révision courante."""
    def art_directions(self, universe_id, refs):
        return {value: {'revision': 2 if value == ref(4) else 1, 'source': 'universe', 'precision_revision': None}
                for value in refs}

    def file(self, value, universe_id):
        return png(48, 32), 'image/png'


def test_creator_chooses_the_images_to_regenerate_or_regenerates_all_after_confirming(tmp_path):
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
        api = fixture.codex_origin + '/api/v1/universes/review-world'
        created = page.context.request.post(fixture.codex_origin + '/api/v1/universes', headers=write,
            data={'id': U, 'owner_sub': fixture.owner.id, 'edition_id': 'dnd5e-srd-5.2.1', 'name': {'fr': 'Monde'}})
        assert created.status == 201, created.text()
        for element, name, data in ENTITIES:
            made = page.context.request.post(api + '/entities', headers=write, data={
                'id': element, 'universe_id': U, 'type': element.split('/')[0], 'name': {'fr': name, 'en': name}, 'data': data})
            assert made.status == 201, made.text()
        for revision in (None, 1):  # la fiche change : révision courante 2
            body = {'images': {'style': {'fr': 'Gravure sombre'}}}
            changed = page.context.request.put(api + '/art-direction', headers=write,
                                               data={**body, **({'expected_revision': revision} if revision else {})})
            assert changed.ok, changed.text()
        access = fixture.codex.state.access_service
        fixture.codex.state.prepared_media = Media()
        main, reef = element_id('scene/storm', 'image', 'main'), element_id('scene/storm', 'image', 'encounter/reef')
        with access.repository.transaction() as session:
            for kind, target in (('npc_portrait', 'npc/keeper'), ('npc_portrait', 'npc/sailor'), ('location_image', 'location/port')):
                session.merge(UniverseTask(universe_id=U, kind=kind, target_id=target, status='ready', requested_revision=1,
                                           processed_revision=1, result={'assets': [ref(4)]} if kind == 'location_image' else None))
            session.merge(NpcIdentity(universe_id=U, owner_id='npc/keeper', portrait={'candidates': [], 'confirmed': {
                'id': 'c1', 'asset_ref': ref(1), 'prompt': 'A stern keeper', 'seed': 1}}))
            session.merge(NpcIdentity(universe_id=U, owner_id='npc/sailor', portrait={'candidates': [], 'confirmed': {
                'id': 'c1', 'asset_ref': ref(2), 'title': 'Import du créateur'}}))
            session.merge(PreparedElement(id=reef, universe_id=U, owner_id='scene/storm', kind='image', key='encounter/reef',
                                          status='ready', media={'assets': [ref(3)], 'replaced': True}, origin='creator',
                                          corrected=True, author_sub=fixture.owner.id))
        page.reload()
        page.locator('#universe').select_option('review-world')
        page.wait_for_load_state('networkidle')
        page.get_by_role('button', name='Direction artistique', exact=True).click()
        section = page.locator('#restyle')
        expect(section.get_by_role('heading', name='Images de l’univers', exact=True)).to_be_visible()
        cards = section.locator('article')
        expect(cards).to_have_count(4)
        keeper = section.locator('article', has_text='Portrait · Gardien')
        expect(keeper.get_by_text('Style précédent', exact=True)).to_be_visible()
        expect(section.locator('article', has_text='Lieu · Port').get_by_text('Style actuel', exact=True)).to_be_visible()
        expect(section.locator('article', has_text='Portrait · Marin').get_by_text('Corrigée à la main', exact=True)).to_be_visible()
        assert keeper.locator('img').evaluate('image => image.complete && image.naturalWidth === 48')
        if shots:
            page.screenshot(path=shots + '/restyle-list.png', full_page=True)

        def restyled():
            with access.repository.transaction() as session:
                tasks = {row.target_id for row in session.exec(select(UniverseTask)) if row.reason == 'restyle'}
                element = session.get(PreparedElement, (reef, U))
                return tasks, (element.corrected, element.status)

        # « Tout regénérer » : nombre et temps estimé avant confirmation ; annuler ne relance rien.
        asked = []

        def dismiss(dialog):
            asked.append(dialog.message)
            dialog.dismiss()
        page.once('dialog', dismiss)
        section.get_by_role('button', name='Tout regénérer (1)', exact=True).click()
        page.wait_for_timeout(300)
        assert asked and 'Regénérer 1 image(s)' in asked[0] and 'environ 1 min' in asked[0], asked
        assert restyled() == (set(), (True, 'ready'))
        page.once('dialog', lambda dialog: dialog.accept())
        section.get_by_role('button', name='Tout regénérer (1)', exact=True).click()
        expect(page.get_by_text('1 image(s) relancée(s)', exact=False)).to_be_visible()
        # DAU-15 : le portrait importé et la carte de rencontre corrigée n'ont pas bougé.
        assert restyled() == ({'npc/keeper'}, (True, 'ready'))
        expect(section.locator('article', has_text='Portrait · Gardien').get_by_text('Regénération en file', exact=True)).to_be_visible()
        expect(section.locator('article', has_text='Portrait · Gardien').get_by_role('checkbox')).to_be_disabled()
        # Cochée, l'image corrigée à la main repart ; rien de coché : refusé sans appel.
        page.evaluate("document.getElementById('status').textContent = ''")
        section.get_by_role('button', name='Regénérer la sélection', exact=True).click()
        expect(page.get_by_text('Cochez au moins une image.', exact=True)).to_be_visible()
        section.locator('article', has_text='encounter/reef').get_by_role('checkbox').check()
        section.get_by_role('button', name='Regénérer la sélection', exact=True).dblclick()
        expect(page.get_by_text('image(s) relancée(s)', exact=False)).to_be_visible()
        assert restyled() == ({'npc/keeper'}, (False, 'in_progress'))
        expect(section.locator('article', has_text='Portrait · Marin').get_by_role('checkbox')).not_to_be_checked()
        page.set_viewport_size({'width': 390, 'height': 800})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        if shots:
            page.screenshot(path=shots + '/restyle-mobile.png', full_page=True)
        assert errors == []
        browser.close()
