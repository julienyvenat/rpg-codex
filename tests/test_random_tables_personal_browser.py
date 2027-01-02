"""Chromium : table personnelle du MJ dans le Studio (CDC « Tables aléatoires » v1.1, TA-13). Le MJ la crée dans sa campagne,
la voit marquée « Personnelle » ; hors de sa campagne elle n'existe pas, et la table personnelle d'un autre MJ de la même
campagne ne s'affiche jamais. Facultatif : ignoré sans Playwright ni Chromium."""
import os

import pytest

pytest.importorskip('playwright.sync_api')

from rpg_codex.domain.random_tables import RandomTableCreate
from tests.test_access import actors, engine, setup  # noqa: F401 (fixtures)
from tests.test_maps_browser import studio  # noqa: F401 (fixture)
from tests.test_random_tables_browser import U, open_tables, saved


def tables_of(page, campaign):
    page.locator('#campaign').select_option(campaign)  # recharge l'univers courant, lu pour cette campagne
    page.get_by_role('button', name='Tables', exact=True).click()
    page.get_by_role('heading', name='Tables aléatoires').wait_for()
    page.wait_for_load_state('networkidle')
    page.get_by_role('button', name='Nouvelle table').wait_for()


NAME = 'Secrets <b>"l\'ombre"</b>'


def test_a_gm_writes_a_personal_table_nobody_else_sees(studio, actors):  # noqa: F811
    page, origin, access, owner, errors = studio
    access.create_random_table(owner, U, RandomTableCreate.model_validate(
        {'id': 'random-table/port', 'name': {'fr': 'Rumeurs du port'}, 'rows': [{'id': 'a', 'label': {'fr': 'Un navire'}}]}))
    helper = actors('user/helper', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, helper.sub, can_edit=True)
    access.create_random_table(helper, U, RandomTableCreate.model_validate(
        {'id': 'random-table/invite', 'name': {'fr': 'Noms du MJ invité'}, 'personal': True,
         'rows': [{'id': 'a', 'label': {'fr': 'Ragnar'}}]}), campaign_ref='campaign/a')
    open_tables(page, origin)
    tables_of(page, 'campaign/a')
    page.get_by_text('Rumeurs du port').wait_for()
    assert page.get_by_text('Noms du MJ invité').count() == 0  # la table personnelle d'un autre MJ de la campagne
    # Le MJ écrit sa table personnelle, avec un nom piégé.
    page.get_by_role('button', name='Nouvelle table').click()
    page.get_by_label('Nom · Français').fill(NAME)
    page.get_by_label('Texte · Français').first.fill('Une silhouette <i>encapuchonnée</i>')
    page.get_by_label('Table personnelle', exact=False).check()
    with saved(page, 'POST') as created:
        page.get_by_role('button', name='Enregistrer la table').click()
    assert created.value.status == 201, created.value.text()
    body = created.value.json()
    assert (body['personal'], body['campaign_ref'], body['name']['fr']) == (True, 'campaign/a', NAME)
    page.get_by_text('Table enregistrée.').wait_for()
    item = page.locator('li').filter(has_text=NAME)
    item.get_by_text('Personnelle', exact=True).wait_for()
    assert page.locator('b').filter(has_text='l\'ombre').count() == 0  # texte affiché tel quel, jamais interprété
    if os.environ.get('CODEX_SHOTS'):
        page.screenshot(path=os.path.join(os.environ['CODEX_SHOTS'], 'table-personnelle-campagne.png'), full_page=True)
    # Sans campagne (Studio de l'univers) : elle n'existe pas, et on ne peut pas en créer.
    tables_of(page, '')
    page.get_by_text('Rumeurs du port').wait_for()
    assert page.get_by_text(NAME).count() == 0 and page.get_by_text('Noms du MJ invité').count() == 0
    page.get_by_role('button', name='Nouvelle table').click()
    assert page.get_by_label('Table personnelle', exact=False).count() == 0
    if os.environ.get('CODEX_SHOTS'):
        page.screenshot(path=os.path.join(os.environ['CODEX_SHOTS'], 'table-personnelle-sans-campagne.png'), full_page=True)
    # Rechargée dans sa campagne : elle revient, modifiable, toujours personnelle.
    page.reload()
    open_tables(page, origin)
    tables_of(page, 'campaign/a')
    page.get_by_role('button', name='Modifier · ' + NAME).click()
    page.get_by_text('Table personnelle : vous seul la voyez, dans cette campagne.').wait_for()
    with saved(page, 'PATCH') as patched:
        page.get_by_role('button', name='Enregistrer la table').click()
    assert patched.value.status == 200 and patched.value.json()['personal'] is True
    assert not errors
