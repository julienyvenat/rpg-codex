"""Studio réel (hub + Chromium) : co-création à deux (partage d'univers, lot 2 : PU-17 à PU-21)."""
import os
import time
from pathlib import Path

import pytest

if not os.environ.get('CODEX_TEST_HUB_ROOT'):
    pytest.skip('Set CODEX_TEST_HUB_ROOT for real Studio SSO browser checks', allow_module_level=True)
if not (Path(__file__).parent / 'studio_browser_harness.py').exists():
    pytest.skip('Independent Studio fixture not installed', allow_module_level=True)

from playwright.sync_api import sync_playwright, expect
from sqlmodel import Session
from tests.studio_browser_harness import live_fixture, login


def invite(fixture, role):
    """Le rôle tel que le hub le garde après une invitation acceptée (co-créateur ou contributeur)."""
    from rpg_hub.core.universes import UniverseCoCreator
    with Session(fixture.hub.state.accounts.engine) as session:
        row = session.get(UniverseCoCreator, ('universe/realm', fixture.player.id)) or UniverseCoCreator(
            universe_id='universe/realm', user_id=fixture.player.id, invited_by=fixture.owner.id)
        row.role, row.active = role, True
        session.add(row)
        session.commit()


def open_studio(page, fixture):
    """Studio ouvert sur l'univers, sans campagne, chargement terminé et flux en direct ouvert."""
    page.goto(fixture.codex_origin+'/studio')
    expect(page.locator('#new-universe')).to_be_enabled()
    if page.locator('#campaign').input_value():  # le joueur arrive sur sa campagne : la co-création se fait sans campagne
        page.locator('#campaign').select_option('')
        expect(page.locator('#new-universe')).to_be_enabled()
    if page.locator('#universe').input_value() != 'realm':
        page.locator('#universe').select_option('realm')
    page.wait_for_function("() => S.slug === 'realm' && S.live && S.live.readyState === 1")
    expect(page.get_by_role('heading', name='Realm', exact=True)).to_be_visible()


def test_a_contributor_proposes_and_two_editors_see_each_other_in_the_studio():
    with live_fixture() as fixture, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        owner_context, guest_context = browser.new_context(), browser.new_context()
        owner, guest = owner_context.new_page(), guest_context.new_page()
        errors = []
        for page in (owner, guest):
            page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            me = login(owner, fixture, 'reviewadmin')
            headers = {'Origin': fixture.codex_origin, 'X-CSRF-Token': me['csrf_token']}
            api = fixture.codex_origin+'/api/v1/universes'
            for path, value in (('', {'id': 'universe/realm', 'owner_sub': me['subject'], 'edition_id': 'dnd5e-srd-5.2.1',
                                      'name': {'en': 'Realm'}}),
                                ('/realm/entities', {'id': 'npc/king', 'type': 'npc', 'universe_id': 'universe/realm',
                                                     'name': {'en': 'King'}, 'tags': ['alive']})):
                assert owner_context.request.post(api+path, data=value, headers=headers).status == 201
            invite(fixture, 'contributor')
            login(guest, fixture, 'reviewplayer')
            open_studio(owner, fixture)
            open_studio(guest, fixture)

            # Le contributeur propose une faction : rien n'est écrit tant que le créateur ne l'a pas validée.
            expect(guest.get_by_text('Vous contribuez à cet univers', exact=False)).to_be_visible()
            guest.get_by_role('button', name='Factions', exact=True).click()
            guest.get_by_role('button', name='Créer · Factions', exact=True).click()
            guest.get_by_label('Nom · English', exact=True).fill('Guild')
            guest.get_by_role('button', name='Enregistrer', exact=True).click()
            expect(guest.locator('#status')).to_contain_text('Proposition envoyée')
            factions = lambda: [e['name']['text'] for e in owner_context.request.get(api+'/realm/entities?types=faction').json()['items']]
            assert factions() == []
            owner.get_by_role('button', name='À confirmer', exact=True).click()
            expect(owner.get_by_text('Création proposée · Guild', exact=True)).to_be_visible()
            expect(owner.get_by_text('Après (proposé par reviewplayer)', exact=True)).to_be_visible()
            owner.get_by_role('button', name='Confirmer la nouvelle version · Guild', exact=True).click()
            expect(owner.locator('#status')).to_have_text('Nouvelle version confirmée.')
            assert factions() == ['Guild']

            # Devenu co-créateur, il modifie le roi pendant que le créateur a sa fiche ouverte en édition.
            invite(fixture, 'co_creator')
            open_studio(guest, fixture)
            for page in (owner, guest):
                page.get_by_role('button', name='PNJ', exact=True).click()
                page.get_by_role('button', name='King', exact=True).first.click()
                page.get_by_role('button', name='Modifier la fiche', exact=True).click()
            expect(owner.locator('#presence-here')).to_have_text('reviewplayer a aussi ouvert cet élément.')
            guest.get_by_label('Tags (séparés par des virgules)', exact=True).fill('dead')
            saved = time.monotonic()
            guest.get_by_role('button', name='Enregistrer', exact=True).click()
            notice = owner.locator('#conflict-notice')
            expect(notice).to_contain_text('reviewplayer vient d’enregistrer cet élément', timeout=3000)
            assert time.monotonic() - saved < 3  # le seuil d'une seconde est vérifié sans navigateur (test_cocreation)
            notice.get_by_role('button', name='Voir sa version', exact=True).click()
            expect(notice.get_by_text('Version enregistrée (révision 2)', exact=True)).to_be_visible()
            owner.get_by_label('Tags (séparés par des virgules)', exact=True).fill('alive, crowned')
            owner.get_by_role('button', name='Enregistrer', exact=True).click()
            expect(owner.locator('#status')).to_have_text('Cet élément a changé depuis que vous l’avez ouvert.')

            # Historique : l'auteur de chaque modification, et le retour en arrière.
            owner.on('dialog', lambda dialog: dialog.accept())  # abandonner le brouillon, puis confirmer le retour
            owner.get_by_role('button', name='Historique', exact=True).click()
            expect(owner.get_by_text('Modification · King', exact=True)).to_be_visible()
            expect(owner.get_by_text('reviewplayer', exact=False).first).to_be_visible()
            owner.get_by_role('button', name='Revenir à avant · King', exact=False).first.click()
            expect(owner.locator('#status')).to_have_text('Élément rétabli.')
            assert owner_context.request.get(api+'/realm/entities/npc/king').json()['tags'] == ['alive']
            assert errors == []
        finally:
            browser.close()
