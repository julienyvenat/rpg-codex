"""Chromium : vue « Tables » du Studio (CDC « Tables aléatoires », lot 1, TA-2 à TA-4) : corriger une table proposée par l'IA,
écrire une table du MJ avec un renvoi, l'essayer, erreurs de validation en clair, lisible à 390 px. Facultatif : ignoré sans
Playwright ni Chromium."""
import pytest

pytest.importorskip('playwright.sync_api')

from rpg_codex.domain.random_tables import RandomTableCreate
from tests.test_access import actors, engine, setup  # noqa: F401 (fixtures)
from tests.test_maps_browser import open_studio, studio  # noqa: F401 (fixture)

U = 'universe/coast'
PROPOSED = {'id': 'random-table/marsh', 'name': {'fr': 'Marais'}, 'category': 'encounter', 'dice': {'count': 1, 'faces': 6},
            'rows': [{'id': 'frogs', 'label': {'fr': 'Des grenouilles géantes'}, 'range': [1, 4]},
                     {'id': 'hag', 'label': {'fr': 'Une guenaude'}, 'range': [5, 6]}]}


def open_tables(page, origin):
    open_studio(page, origin)
    page.get_by_role('button', name='Tables', exact=True).click()
    page.get_by_role('heading', name='Tables aléatoires').wait_for()
    page.wait_for_load_state('networkidle')  # la vue se redessine une fois la campagne chargée
    page.get_by_role('button', name='Nouvelle table').wait_for()


def saved(page, method):
    return page.expect_response(lambda r: r.request.method == method and '/random-tables' in r.url and '/try' not in r.url)


def test_correct_a_proposed_table_write_one_with_a_link_and_try_it(studio, actors):  # noqa: F811
    page, origin, access, owner, errors = studio
    gateway = actors('user/owner', campaigns={}, universe=U)
    assert access.create_random_table(gateway, U, RandomTableCreate.model_validate(PROPOSED))['status'] == 'proposed'
    open_tables(page, origin)
    page.get_by_text('Proposée par l’IA · à relire').wait_for()
    # Tables de base : listées, sans bouton de modification.
    page.get_by_text('Tables de base du système (lecture seule)').wait_for()
    page.get_by_text('Trinkets').wait_for()
    assert page.get_by_role('button', name='Modifier · Trinkets').count() == 0
    # TA-2 : corriger la table proposée, elle passe à « corrigée ».
    page.get_by_role('button', name='Modifier · Marais').click()
    page.get_by_label('Nom · Français').fill('Marais putride')
    page.get_by_label('Texte · Français').nth(1).fill('Une guenaude des marais')
    with saved(page, 'PATCH') as patched:
        page.get_by_role('button', name='Enregistrer la table').click()
    assert patched.value.status == 200
    assert patched.value.json()['status'] == 'corrected' and patched.value.json()['origin'] == 'ai'
    page.get_by_text('Table enregistrée.').wait_for()
    page.get_by_text('Corrigée', exact=True).wait_for()
    # TA-3 + TA-4 : une table du MJ, avec un renvoi choisi dans la liste.
    page.get_by_role('button', name='Nouvelle table').click()
    page.get_by_label('Nom · Français').fill('Rumeurs du port')
    page.get_by_label('Catégorie').select_option('rumor')
    page.get_by_label('Texte · Français').first.fill('Un navire fantôme')
    page.get_by_role('button', name='Ajouter une ligne').click()
    page.get_by_label('Renvoi vers une autre table').nth(1).select_option('random-table/marsh')
    with saved(page, 'POST') as created:
        page.get_by_role('button', name='Enregistrer la table').click()
    assert created.value.status == 201, created.value.text()
    body = created.value.json()
    assert (body['origin'], body['status']) == ('gm', 'corrected')
    assert body['rows'][1]['table'] == 'random-table/marsh' and body['rows'][0]['weight'] == 1
    # Essai : rpg-rules tire, le résultat s'affiche.
    page.get_by_role('button', name='Essayer · Rumeurs du port').click()
    page.get_by_text('Tirage de « Rumeurs du port »').wait_for()
    page.get_by_text('Résultat :').wait_for()
    # Suppression.
    page.once('dialog', lambda dialog: dialog.accept())
    with saved(page, 'DELETE') as deleted:
        page.get_by_role('button', name='Supprimer · Rumeurs du port').click()
    assert deleted.value.status == 204
    assert errors == []


def test_ask_the_ai_to_propose_tables(studio):  # noqa: F811
    page, origin, access, owner, errors = studio
    open_tables(page, origin)
    with page.expect_response(lambda r: r.request.method == 'POST' and '/random-tables/propose' in r.url) as asked:
        page.get_by_role('button', name='Proposer des tables par l’IA').click()
    assert asked.value.status == 202, asked.value.text()
    assert asked.value.json()['kind'] == 'random_tables' and asked.value.json()['pending'] is True
    page.get_by_text('Proposition demandée', exact=False).wait_for()
    assert errors == []


def test_clear_validation_errors_and_narrow_screen(studio):  # noqa: F811
    page, origin, access, owner, errors = studio
    page.set_viewport_size({'width': 390, 'height': 800})
    open_tables(page, origin)
    page.get_by_role('button', name='Nouvelle table').click()
    page.get_by_label('Nom · Français').fill('Butin')
    page.get_by_label('Texte · Français').first.fill('Une bourse')
    page.get_by_label('Poids').fill('0')
    page.get_by_role('button', name='Enregistrer la table').click()
    page.get_by_text('Ligne 1 : le poids doit être un entier supérieur à 0.').wait_for()
    page.get_by_label('Poids').fill('2')
    page.get_by_label('Tirage').select_option('dice')
    page.get_by_label('Faces du dé').fill('6')
    page.get_by_label('À', exact=True).fill('4')
    page.get_by_role('button', name='Enregistrer la table').click()
    page.get_by_text('les faces 5 à 6 ne sont couvertes par aucune ligne').wait_for()
    page.get_by_role('button', name='Ajouter une ligne').click()
    page.get_by_label('Texte · Français').nth(1).fill('Une dague')
    page.get_by_label('De', exact=True).nth(1).fill('4')
    page.get_by_label('À', exact=True).nth(1).fill('6')
    page.get_by_role('button', name='Enregistrer la table').click()
    page.get_by_text('Ligne 2 : la plage chevauche la ligne précédente (face 4).').wait_for()
    assert access.list_random_tables(owner, U)['total'] == 0  # rien n'est parti au serveur
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    page.get_by_label('De', exact=True).nth(1).fill('5')
    with saved(page, 'POST') as created:
        page.get_by_role('button', name='Enregistrer la table').click()
    assert created.value.status == 201 and created.value.json()['dice'] == {'count': 1, 'faces': 6}
    page.get_by_text('Table enregistrée.').wait_for()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    assert errors == []
