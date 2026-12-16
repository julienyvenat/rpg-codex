"""Chromium : outil de dessin des murs du Studio (CDC « Murs, portes, vision et éclairage », lot 1, MV-3) et import
Universal VTT (lot 0). Dessin de murs, portes, fenêtres et lumières, accrochage aux extrémités voisines, déplacement,
suppression, enregistrement d'un bloc. Facultatif : ignoré sans Playwright ni Chromium."""
import json

import pytest

pytest.importorskip('playwright.sync_api')

from rpg_codex.domain.maps import MapImport, WallsUpdate
from tests.test_access import actors, engine, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps import b64, png
from tests.test_maps_browser import open_studio, studio  # noqa: F401 (fixture)
from tests.test_walls import uvtt

U = 'universe/coast'


def at(page, x, y):
    stage = page.locator('.map-stage').bounding_box()
    return stage['x'] + stage['width'] * x, stage['y'] + stage['height'] * y


def drag(page, start, end):
    page.mouse.move(*at(page, *start))
    page.mouse.down()
    page.mouse.move(*at(page, *end), steps=6)
    page.mouse.up()


def open_map(page, origin, name='Crypte'):
    open_studio(page, origin)
    page.get_by_role('button', name='Cartes', exact=True).click()
    page.wait_for_load_state('networkidle')  # la liste se redessine une fois la campagne chargée
    page.get_by_role('button', name=name, exact=True).click()
    page.get_by_role('heading', name='Murs, portes et lumières').wait_for()


def save(page):
    with page.expect_response(lambda r: r.request.method == 'PUT' and '/walls' in r.url) as saved:
        page.get_by_role('button', name='Enregistrer les murs', exact=True).click()
    assert saved.value.status == 200, saved.value.text()
    page.get_by_text('Murs et lumières enregistrés.').wait_for()
    return saved.value.json()


def test_draw_snap_edit_move_and_delete_walls(studio):
    page, origin, access, owner, errors = studio
    access.import_map(owner, U, MapImport(id='map/crypt', name={'en': 'Crypte'}, image_base64=b64(png(800, 400))))
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=[
        {'id': 'w-old', 'c': [0.1, 0.1, 0.5, 0.1]}]))
    open_map(page, origin)
    # Mur : glisser depuis près de l'extrémité du mur voisin, qui l'accroche exactement.
    page.get_by_role('button', name='Mur', exact=True).click()
    drag(page, (0.505, 0.11), (0.5, 0.6))
    page.get_by_role('button', name='Porte', exact=True).click()
    drag(page, (0.2, 0.8), (0.4, 0.8))
    page.get_by_role('button', name='Fenêtre', exact=True).click()
    drag(page, (0.6, 0.8), (0.8, 0.8))
    page.get_by_role('button', name='Lumière', exact=True).click()
    page.mouse.click(*at(page, 0.7, 0.3))
    view = save(page)
    walls = view['walls']
    assert [w['kind'] for w in walls] == ['wall', 'wall', 'door', 'window']
    assert walls[1]['c'][:2] == [0.5, 0.1]  # accroché à l'extrémité du mur voisin
    assert abs(walls[1]['c'][3] - 0.6) < 0.02 and walls[2]['door'] == 'closed'
    light = view['lights'][0]
    assert abs(light['x'] - 0.7) < 0.02 and abs(light['y'] - 0.3) < 0.02 and light['on']

    # Propriétés d'une porte : verrouillée, secrète, difficulté (MJ seul).
    page.get_by_role('button', name='Porte 3', exact=True).click()
    page.get_by_label('État de la porte').select_option('locked')
    page.get_by_label('Porte secrète').check()
    page.get_by_label('Difficulté (MJ seul)').fill('14')
    # Lumière : rayons en pieds.
    page.get_by_role('button', name='Lumière 1', exact=True).click()
    page.get_by_label('Lumière vive (pieds)').fill('10')
    page.get_by_label('Pénombre, rayon extérieur (pieds)').fill('30')
    view = save(page)
    door = view['walls'][2]
    assert (door['door'], door['secret'], door['dc']) == ('locked', True, 14)
    assert (view['lights'][0]['bright'], view['lights'][0]['dim']) == (10.0, 30.0)

    # Déplacer la fenêtre à la souris (outil de sélection), puis au clavier.
    page.get_by_role('button', name='Sélection', exact=True).click()
    before = view['walls'][3]['c']
    drag(page, (0.7, 0.8), (0.7, 0.9))
    page.get_by_role('button', name='Fenêtre 4', exact=True).press('ArrowLeft')
    view = save(page)
    after = view['walls'][3]['c']
    assert abs(after[1] - (before[1] + 0.1)) < 0.02 and abs(after[3] - (before[3] + 0.1)) < 0.02
    assert abs(after[0] - (before[0] - 0.01)) < 0.005

    # Déplacer une extrémité de l'élément choisi : elle s'accroche à l'extrémité voisine (celle de la porte).
    page.get_by_role('button', name='Fenêtre 4', exact=True).click()
    drag(page, (after[0], after[1]), (0.405, 0.805))
    view = save(page)
    assert view['walls'][3]['c'][:2] == view['walls'][2]['c'][2:]

    # Supprimer : la lumière (bouton) et le premier mur (touche Suppr).
    page.get_by_role('button', name='Lumière 1', exact=True).click()
    page.get_by_role('button', name='Supprimer l’élément', exact=True).click()
    page.get_by_role('button', name='Mur 1', exact=True).press('Delete')
    view = save(page)
    assert view['lights'] == [] and [w['id'] for w in view['walls']][0] != 'w-old' and len(view['walls']) == 3
    assert access.get_map(owner, U, 'map/crypt')['walls'] == view['walls']
    assert errors == []


def test_import_universal_vtt_from_the_studio(studio, tmp_path):
    page, origin, access, owner, errors = studio
    path = tmp_path / 'keep.dd2vtt'
    path.write_text(json.dumps(uvtt()))
    open_studio(page, origin)
    page.get_by_role('button', name='Cartes', exact=True).click()
    page.wait_for_load_state('networkidle')  # la vue se redessine une fois la campagne chargée (formulaire vidé)
    form = page.locator('form', has=page.get_by_role('heading', name='Importer un fichier Universal VTT'))
    form.get_by_label('Nom de la carte').fill('Donjon')
    form.get_by_label('Fichier Universal VTT (.dd2vtt, .df2vtt, .uvtt)').set_input_files(str(path))
    with page.expect_response(lambda r: r.request.method == 'POST' and '/maps/uvtt' in r.url) as created:
        form.get_by_role('button', name='Importer le fichier', exact=True).click()
    assert created.value.status == 201, created.value.text()
    page.get_by_role('heading', name='Murs, portes et lumières').wait_for()
    page.get_by_text('Import : 3 mur(s), 2 porte(s), 0 fenêtre(s), 1 lumière(s)', exact=False).wait_for()
    page.get_by_text('2 élément(s) ignoré(s)', exact=False).wait_for()
    assert page.locator('.map-walls line.wall-door').count() == 2
    assert errors == []


def test_detected_walls_are_highlighted_corrected_then_saved(studio):
    """Lot 2 (MV-2) : « Détecter les murs » propose murs et portes en surbrillance ; rien n'est enregistré avant
    « Enregistrer les murs » ; « Écarter la proposition » les retire ; PC occupé : message clair, dessin intact."""
    from tests.test_walls_detection import FakeMedia
    page, origin, access, owner, errors = studio
    access.import_map(owner, U, MapImport(id='map/crypt', name={'en': 'Crypte'}, image_base64=b64(png(800, 400))))
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=[
        {'id': 'w-old', 'c': [0.1, 0.9, 0.5, 0.9]}]))
    access.media = FakeMedia()
    open_map(page, origin)
    detect = page.get_by_role('button', name='Détecter les murs', exact=True)
    detect.click()
    page.get_by_text('2 mur(s) et 1 porte(s) proposés en surbrillance', exact=False).wait_for()
    assert page.locator('.map-walls line.proposed').count() == 3
    page.get_by_text('3 élément(s) proposé(s) par l’IA', exact=False).wait_for()
    # Rien n'est enregistré tant que le créateur ne valide pas.
    assert [w['id'] for w in access.get_map(owner, U, 'map/crypt')['walls']] == ['w-old']
    # Écarter la proposition, puis la redemander.
    page.get_by_role('button', name='Écarter la proposition', exact=True).click()
    assert page.locator('.map-walls line.proposed').count() == 0
    detect.click()
    page.get_by_text('3 élément(s) proposé(s) par l’IA', exact=False).wait_for()
    # Corriger avec l'outil de dessin : supprimer le deuxième mur proposé, faire de la porte une porte verrouillée.
    page.get_by_role('button', name='Mur 3 (proposé)', exact=True).press('Delete')
    page.get_by_role('button', name='Porte 3 (proposé)', exact=True).click()
    page.get_by_label('État de la porte').select_option('locked')
    view = save(page)
    assert [(w['kind'], w['door']) for w in view['walls']] == [('wall', None), ('wall', None), ('door', 'locked')]
    assert view['walls'][1]['c'] == [0.1, 0.1, 0.9, 0.1] and 'proposed' not in json.dumps(view)
    assert page.locator('.map-walls line.proposed').count() == 0
    # Nouvelle détection : ce qui est déjà dessiné n'est pas reproposé (seul le mur supprimé revient).
    detect.click()
    page.get_by_text('1 mur(s) et 0 porte(s) proposés en surbrillance', exact=False).wait_for()
    assert page.locator('.map-walls line.proposed').count() == 1
    page.get_by_role('button', name='Écarter la proposition', exact=True).click()
    # PC occupé : message en français, les murs enregistrés restent.
    access.media = FakeMedia(error='wall_detection_busy')
    detect.click()
    page.get_by_text('Le PC de calcul est occupé', exact=False).wait_for()
    assert page.locator('.map-walls line.proposed').count() == 0 and page.locator('.map-walls line.wall-door').count() == 1
    assert errors == []


def test_draw_move_and_delete_difficult_terrain(studio):
    """CDC « Mesure des distances », lot 4 (MD-15) : le créateur dessine une zone de boue (rectangle glissé), la déplace,
    l'enregistre avec les murs, puis la supprime ; les murs ne bougent pas."""
    page, origin, access, owner, errors = studio
    access.import_map(owner, U, MapImport(id='map/crypt', name={'en': 'Crypte'}, image_base64=b64(png(800, 400))))
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=[{'id': 'w-old', 'c': [0.1, 0.1, 0.5, 0.1]}]))
    open_map(page, origin)
    page.get_by_role('button', name='Terrain difficile', exact=True).click()
    drag(page, (0.2, 0.3), (0.5, 0.7))
    view = save(page)
    [zone] = view['difficult_terrain']
    xs, ys = zone['c'][::2], zone['c'][1::2]
    assert len(zone['c']) == 8 and abs(min(xs) - 0.2) < 0.02 and abs(max(xs) - 0.5) < 0.02
    assert abs(min(ys) - 0.3) < 0.02 and abs(max(ys) - 0.7) < 0.02 and view['walls'][0]['id'] == 'w-old'
    # Un clic sans glisser ne crée pas de zone vide.
    page.mouse.click(*at(page, 0.8, 0.8))
    # Sélection : glisser la zone la déplace, la flèche aussi.
    page.get_by_role('button', name='Sélection', exact=True).click()
    drag(page, (0.35, 0.5), (0.45, 0.5))
    page.get_by_role('button', name='Terrain difficile 1', exact=True).press('ArrowDown')
    page.get_by_text('Le déplacement y coûte', exact=False).wait_for()
    moved = save(page)['difficult_terrain']
    assert len(moved) == 1 and abs(min(moved[0]['c'][::2]) - 0.3) < 0.02 and abs(min(moved[0]['c'][1::2]) - 0.31) < 0.02
    page.get_by_role('button', name='Terrain difficile 1', exact=True).press('Delete')
    view = save(page)
    assert view['difficult_terrain'] == [] and len(view['walls']) == 1
    assert errors == []


def test_draw_elevation_zone_and_set_wall_heights(studio):
    """CDC « Hauteur et altitude », lot 2 (HA-5, HA-7) : le créateur dessine une estrade de 2 m (affichée aussi en cases),
    règle une palissade à 1 m et la hauteur par défaut des murs, enregistre, puis relit la carte."""
    page, origin, access, owner, errors = studio
    access.import_map(owner, U, MapImport(id='map/crypt', name={'en': 'Crypte'}, image_base64=b64(png(800, 400))))
    open_map(page, origin)
    page.get_by_role('button', name='Zone d’altitude', exact=True).click()
    drag(page, (0.2, 0.3), (0.5, 0.7))
    page.get_by_label('Hauteur (m)', exact=True).fill('2')
    page.get_by_text('1,33 case(s)').wait_for()
    page.get_by_role('button', name='Mur', exact=True).click()
    drag(page, (0.2, 0.9), (0.8, 0.9))
    page.get_by_label('Hauteur du mur (m, vide : hauteur par défaut)').fill('1')
    page.get_by_label('Hauteur par défaut des murs (m)').fill('4')
    view = save(page)
    [zone] = view['elevation_zones']
    assert zone['height'] == 2 and len(zone['c']) == 8 and abs(min(zone['c'][::2]) - 0.2) < 0.02
    assert [wall['height'] for wall in view['walls']] == [1] and view['wall_height'] == 4
    # Relecture : la carte rouverte montre les mêmes valeurs.
    page.get_by_role('button', name='Zone d’altitude 1', exact=True).click()
    assert page.get_by_label('Hauteur (m)', exact=True).input_value() == '2'
    assert page.get_by_label('Hauteur par défaut des murs (m)').input_value() == '4'
    page.get_by_role('button', name='Mur 1', exact=True).click()
    assert page.get_by_label('Hauteur du mur (m, vide : hauteur par défaut)').input_value() == '1'
    page.get_by_role('button', name='Zone d’altitude 1', exact=True).press('Delete')
    assert save(page)['elevation_zones'] == []
    assert access.get_map(owner, U, 'map/crypt')['wall_height'] == 4 and errors == []
