"""CDC « Décors et cartes de combat en 3D », lot 1 : modèle de carte 3D (voie, version, auteur), réception et vérification
du paquet du kit Blender, stockage de la scène, des ambiances et des calques, contrôles à la réception, tests par rôle.

Le paquet de référence (``fixtures/carte3d-salle.zip``) est celui de l'essai du lot 0 (YVE-527), réexporté avec le kit
fusionné (``rpg_gm_agents/kit_carte3d.py`` 1.0.0, Blender 5.3.1) : une salle 8 x 6 cases avec une fenêtre, une porte, une
porte secrète, un coffre (ouvert / fermé), un piège réservé au MJ, une torche et une estrade.
"""
import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from rpg_codex.domain import maps3d
from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.maps import MapImport, MapPatch
from rpg_codex.domain.maps3d import Map3DImport
from rpg_codex.domain.models import MapFile
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps import b64, error, ok, png
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'
KIT = Path(__file__).parent / 'fixtures' / 'carte3d-salle.zip'
PLAYER_FILES = {'ambiances/jour.webp', 'calques/nuit/door.porte.open.png', 'calques/jour/prop.coffre.closed.png'}
GM_FILES = {'scene.blend', 'controle.png', 'calques/jour/gm.piege.png', 'calques/nuit/door.secrete.open.png',
            'calques/jour/door.secrete.closed.png'}


def kit_files():
    with zipfile.ZipFile(KIT) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def manifest(files):
    return json.loads(files['carte.json'])


def pack(files, change=None, *, resign=True):
    """Archive du paquet, après ``change(manifeste, fichiers)`` ; les sha256 sont recalculés sauf ``resign=False``."""
    files = dict(files)
    data = manifest(files)
    if change is not None:
        change(data, files)
    if resign:
        refs = [*data['ambiances'], data['scene'], data['control_render'],
                *(ref for layer in data['layers'] for ref in layer['files'].values())]
        for ref in refs:
            if ref['file'] in files:
                ref['sha256'] = hashlib.sha256(files[ref['file']]).hexdigest()
    files['carte.json'] = json.dumps(data).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return out.getvalue()


def package(change=None, **values):
    return {'package_base64': b64(pack(kit_files(), change)), **values}


def stored(access, version=None):
    with Session(access.repository.engine) as session:
        rows = session.exec(select(MapFile).where(MapFile.map_id == 'map/salle')).all()
        return {(row.version, row.path): row.visibility for row in rows if version is None or row.version == version}


def codes(view):
    return {(item['code'], item['element']) for item in view['scene3d']['report']['controls']}


# ---- 1. Modèle : voie, version, auteur ----

def test_migration_34_keeps_existing_maps_in_2d(engine):
    assert migrate(engine, target_version=33) == 33
    with engine.begin() as connection:
        # Installation existante : table des cartes d'avant la migration (ni voie, ni version, ni auteur, source sans scene3d).
        ddl = connection.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name = 'codex_map'").scalar()
        old = ddl.replace(",'scene3d')", ")")
        for column in ('way VARCHAR(2) DEFAULT \'2d\' NOT NULL', 'version INTEGER DEFAULT \'1\' NOT NULL',
                       'author VARCHAR(200)', 'scene3d JSON'):
            assert column in old, column
            old = old.replace('\t' + column + ', \n', '')
        old = old.replace('\tCONSTRAINT codex_map_way CHECK (way IN (\'2d\',\'3d\')), \n', '')
        assert 'way' not in old and 'scene3d' not in old
        connection.exec_driver_sql('DROP TABLE codex_map')
        connection.exec_driver_sql(old)
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                   "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{\"en\": \"Old\"}', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_entity (id, universe_id, type, name, visibility, data, field_visibility, "
                                   "tags, sources, revision, created_at, updated_at) VALUES ('location/inn', 'universe/old', "
                                   "'location', '{\"en\": \"Inn\"}', 'gm', '{}', '{}', '[]', '[]', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_map (id, universe_id, name, source, visibility, world, mime, width, height, "
                                   "sha256, image, origin, walls, lights, difficult_terrain, elevation_zones, wall_height, level, "
                                   "areas, revision, created_at, updated_at) VALUES ('map/old', 'universe/old', '{\"en\": \"Old\"}', "
                                   "'png', 'gm', false, 'image/png', 10, 10, 'x', X'00', '{}', '[]', '[]', '[]', '[]', 3, 'place', "
                                   "'[]', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_map_place (universe_id, map_id, location_id, x, y, known) "
                                   "VALUES ('universe/old', 'map/old', 'location/inn', 0.5, 0.5, false)")
    assert migrate(engine) == 35 and current_version(engine) == 35 and migrate(engine) == 35
    assert 'codex_map_file' in inspect(engine).get_table_names()
    with engine.connect() as connection:
        row = connection.execute(text("SELECT way, version, author, scene3d FROM codex_map WHERE id = 'map/old'")).one()
        assert tuple(row) == ('2d', 1, None, None)
        assert connection.execute(text("SELECT x FROM codex_map_place WHERE map_id = 'map/old'")).scalar() == 0.5
    assert any("'scene3d'" in value['sqltext'] for value in inspect(engine).get_check_constraints('codex_map'))


def test_a_map_carries_its_way_version_and_author(setup, actors):
    access, membership, owner = setup
    flat = access.import_map(owner, U, MapImport(id='map/cave', name={'en': 'Cave'}, image_base64=b64(png())))
    assert (flat['way'], flat['version'], flat['author'], flat['scene3d']) == ('2d', 1, owner.sub, None)
    built = access.import_map_3d(owner, U, Map3DImport(**package()))
    assert (built['way'], built['version'], built['author'], built['source']) == ('3d', 1, owner.sub, 'scene3d')
    assert built['scene3d']['kit'] == {'version': '1.0.0', 'blender': '5.3.1'}
    access.link_campaign(owner, U, 'campaign/a')  # début de séance : la carte reçue prend effet (DC-17)
    # Un joueur voit la voie et la version (la table choisit l'affichage), jamais l'auteur.
    access.update_map(owner, U, 'map/salle', MapPatch(expected_revision=1, visibility='players'))
    view = access.get_map(player(actors), U, 'map/salle', campaign_ref='campaign/a')
    assert (view['way'], view['version']) == ('3d', 1) and 'author' not in view


# ---- 2. Réception par REST et par MCP : murs, portes, fenêtres, lumières et hauteurs de la scène ----

def test_the_kit_package_gives_the_walls_doors_windows_lights_and_heights_of_the_scene(http):
    client, token, access, membership, owner = http
    data = manifest(kit_files())
    created = client.post('/api/v1/universes/coast/maps/3d', json=package())
    assert created.status_code == 201, created.text
    view = created.json()
    assert view['id'] == 'map/salle' and view['name']['text'] == "The keeper's lair" and view['source'] == 'scene3d'
    # 4e source de murs (DC-7) : exactement ceux de la scène, portes et porte secrète comprises.
    walls = {wall['id']: wall for wall in view['walls']}
    assert {wall['id'] for wall in data['walls']} == set(walls)
    assert walls['fenetre']['kind'] == 'window' and walls['porte']['kind'] == 'door' and walls['porte']['door'] == 'closed'
    assert walls['secrete']['secret'] is True and walls['secrete']['discovered'] is False
    assert all(wall['height'] == 3.0 for wall in view['walls'])
    for wall in data['walls']:
        assert walls[wall['id']]['c'] == wall['c'] and walls[wall['id']]['kind'] == wall['kind']
    assert view['lights'] == [{'id': 'torche', 'x': 0.25, 'y': 0.666667, 'bright': 20.0, 'dim': 40.0, 'color': '#ffcc66',
                               'on': True}]
    assert view['elevation_zones'] == data['elevation_zones'] and view['wall_height'] == 3.0
    assert view['origin'] == {'tool': 'blender-kit', 'format': 1, 'kit': {'version': '1.0.0', 'blender': '5.3.1'}}
    # L'image de la carte est la première ambiance : table et Studio d'aujourd'hui l'affichent sans changement.
    image = client.get('/api/v1/universes/coast/maps/salle/image')
    assert image.headers['content-type'] == 'image/webp' and image.content == kit_files()['ambiances/jour.webp']
    assert (view['width'], view['height']) == (320, 240)
    scene = view['scene3d']
    assert [ambiance['name'] for ambiance in scene['ambiances']] == ['jour', 'crepuscule', 'nuit']
    assert len(scene['layers']) == 7 and scene['report']['controls'] == [] and scene['scene']['size'] > 0
    assert scene['grid'] == {'cells': [8, 6], 'cell_px': 40, 'distance_per_cell': 5.0, 'unit': 'ft', 'cell_m': 1.5}
    assert client.get(scene['scene']['url']).content == kit_files()['scene.blend']
    # Même paquet par MCP (profil créateur) dans un autre univers : même carte.
    mcp = ok(call(client, 'import_map_3d', {'universe_id': 'universe/island', 'map': package()}))
    assert mcp['walls'] == view['walls'] and mcp['lights'] == view['lights'] and mcp['way'] == '3d'
    # Même lecture en REST et en MCP.
    assert client.get('/api/v1/universes/coast/maps/salle').json() == ok(call(client, 'get_map', {'universe_id': U,
                                                                                                    'map_id': 'map/salle'}))


def test_a_new_package_replaces_the_map_keeps_one_previous_version_and_needs_the_revision(http):
    client, token, access, membership, owner = http
    access.create_entity(owner, visible('crypt'))
    first = client.post('/api/v1/universes/coast/maps/3d', json=package(visibility='players', places=[
        {'location_id': 'location/crypt', 'x': 0.5, 'y': 0.5}])).json()
    assert client.post('/api/v1/universes/coast/maps/3d', json=package()).json()['error']['code'] == 'conflict'
    assert client.post('/api/v1/universes/coast/maps/3d', json=package(expected_revision=9)).status_code == 409

    def lighter(data, files):
        data['lights'][0]['on'] = False
    second = client.post('/api/v1/universes/coast/maps/3d', json=package(lighter, expected_revision=first['revision']))
    assert second.status_code == 200, second.text
    second = second.json()
    assert (second['version'], second['revision'], second['lights'][0]['on']) == (2, 2, False)
    # Lieux et visibilité gardés ; version précédente gardée, les plus anciennes supprimées.
    assert second['visibility'] == 'players' and second['places'][0]['location_id'] == 'location/crypt'
    assert {version for version, _ in stored(access)} == {1, 2}
    third = access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=2)))
    assert third['version'] == 3 and {version for version, _ in stored(access)} == {2, 3}


# ---- 3. Stockage et tests par rôle : scène et calques MJ jamais lisibles par un joueur ----

def test_scene_control_render_and_gm_layers_never_reach_a_player(http, actors):
    client, token, access, membership, owner = http
    access.import_map_3d(owner, U, Map3DImport(**package(visibility='players')))
    files = stored(access, 1)
    assert all(files[(1, path)] == 'gm' for path in GM_FILES) and all(files[(1, path)] == 'all' for path in PLAYER_FILES)
    access.link_campaign(owner, U, 'campaign/a')  # début de séance : la carte reçue prend effet (DC-17)
    # Créateur, MJ autorisé et service de table : tout.
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    service = actors('service/table', campaigns={'campaign/a': 'gm'})
    access.grant_service(owner, U, 'service/table', 'campaign/a', ['read'])
    for who in (owner, gm, service):
        view = access.get_map(who, U, 'map/salle', campaign_ref='campaign/a' if who is not owner else None)
        assert len(view['scene3d']['layers']) == 7 and view['scene3d']['scene']['url'].endswith('/scene.blend')
        for path in GM_FILES:
            assert access.map_file(who, U, 'map/salle', path, campaign_ref='campaign/a' if who is not owner else None)[0]
    # Joueur, par le domaine : la grille et le nom des ambiances, aucun fichier. L'image complète montre le non-exploré
    # et la pièce derrière la porte secrète ; seule la table, qui tient le brouillard, lui sert la carte (YVE-563).
    reader = player(actors)
    for view in (access.get_map(reader, U, 'map/salle', campaign_ref='campaign/a'),
                 access.list_maps(reader, U, campaign_ref='campaign/a')['items'][0],
                 access.get_map(gm, U, 'map/salle', campaign_ref='campaign/a', projection='players')):
        assert set(view['scene3d']) == {'grid', 'image', 'ambiances'}
        assert all(set(item) == {'name', 'width', 'height'} for item in view['scene3d']['ambiances'])
        dumped = json.dumps(view)
        for word in ('scene.blend', 'controle', 'piege', 'secrete', 'report', 'rights', 'secret', 'walls', 'author',
                     '/files/', 'porte', 'coffre'):
            assert word not in dumped, word
    for path in GM_FILES | PLAYER_FILES | {'carte.json', '../scene.blend', 'calques/jour/../../scene.blend'}:
        with failure('not_found'):
            access.map_file(reader, U, 'map/salle', path, campaign_ref='campaign/a')
        with failure('not_found'):
            access.map_file(gm, U, 'map/salle', path, campaign_ref='campaign/a', projection='players')
    with failure('not_found'):
        access.map_image(reader, U, 'map/salle', campaign_ref='campaign/a')
    with failure('not_found'):
        access.map_image(gm, U, 'map/salle', campaign_ref='campaign/a', projection='players')
    assert access.map_image(service, U, 'map/salle', campaign_ref='campaign/a')[0] == kit_files()['ambiances/jour.webp']
    # Joueur, en REST et en MCP.
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    rest = client.get('/api/v1/universes/coast/maps/salle', params={'campaign_ref': 'campaign/a'}).json()
    mcp = ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/salle', 'campaign_ref': 'campaign/a'}))
    listed = ok(call(client, 'list_maps', {'universe_id': U, 'campaign_ref': 'campaign/a'}))
    for view in (rest, mcp, listed):
        dumped = json.dumps(view)
        assert 'scene.blend' not in dumped and 'piege' not in dumped and 'secrete' not in dumped and 'controle' not in dumped
    for path in GM_FILES | PLAYER_FILES:
        answer = client.get('/api/v1/universes/coast/maps/salle/files/' + path, params={'campaign_ref': 'campaign/a'})
        assert answer.status_code == 404, path
    for size in ({}, {'size': 512}):
        answer = client.get('/api/v1/universes/coast/maps/salle/image', params={'campaign_ref': 'campaign/a', **size})
        assert answer.status_code == 404, size
    # Une carte réservée au MJ : rien pour un joueur, pas même ses ambiances.
    access.update_map(owner, U, 'map/salle', MapPatch(expected_revision=1, visibility='gm'))
    assert client.get('/api/v1/universes/coast/maps/salle/files/ambiances/jour.webp',
                      params={'campaign_ref': 'campaign/a'}).status_code == 404
    # Un joueur n'envoie pas de paquet ; un étranger ne voit rien.
    assert client.post('/api/v1/universes/coast/maps/3d', params={'campaign_ref': 'campaign/a'},
                       json=package(expected_revision=2)).status_code == 403
    with failure('not_found'):
        access.map_file(actors('user/stranger', campaigns={}), U, 'map/salle', 'ambiances/jour.webp')


def test_zones_on_a_3d_combat_map_do_not_give_its_image_to_a_player(setup, actors):
    """Une zone connue d'une carte de combat montrerait tout, pièce derrière une porte secrète comprise (YVE-563)."""
    from rpg_codex.domain.maps import AreasUpdate
    access, _, owner = setup
    made = access.import_map_3d(owner, U, Map3DImport(**package(visibility='players')))
    access.set_map_areas(owner, U, 'map/salle', AreasUpdate(expected_revision=made['revision'], areas=[
        {'id': 'tout', 'c': [0, 0, 1, 0, 1, 1, 0, 1], 'known': True}]))
    access.link_campaign(owner, U, 'campaign/a')
    with failure('not_found'):
        access.map_image(player(actors), U, 'map/salle', campaign_ref='campaign/a')


def test_the_scene_file_downloads_as_an_attachment_for_the_creator(http):
    client, token, access, membership, owner = http
    client.post('/api/v1/universes/coast/maps/3d', json=package())
    answer = client.get('/api/v1/universes/coast/maps/salle/files/scene.blend')
    assert answer.status_code == 200 and answer.headers['content-type'] == 'application/x-blender'
    assert answer.headers['content-disposition'].startswith('attachment')


# ---- 4. Paquet vérifié avant le stockage ; la scène n'est jamais exécutée ----

def remove(path):
    return lambda data, files: files.pop(path)


def add(path, content=b'x'):
    return lambda data, files: files.__setitem__(path, content)


def as_png(path):
    def change(data, files):
        out = io.BytesIO()
        Image.open(io.BytesIO(files[path])).save(out, format='PNG')
        files[path] = out.getvalue()
    return change


def fake_scene(data, files):
    files['scene.blend'] = b'#!/bin/sh\nrm -rf /\n'


def listed_traversal(data, files):
    data['ambiances'][0]['file'] = '../ambiances/jour.webp'
    files['../ambiances/jour.webp'] = files['ambiances/jour.webp']


@pytest.mark.parametrize('change, resign, path, issue', [
    (remove('scene.blend'), True, 'scene.blend', 'missing_file'),  # fichier annoncé absent
    (remove('calques/nuit/door.porte.open.png'), True, 'calques/nuit/door.porte.open.png', 'missing_file'),
    (as_png('ambiances/nuit.webp'), True, 'ambiances/nuit.webp', 'wrong_type'),  # type d'image faux, sha juste
    (add('calques/jour/prop.coffre.closed.png', b'GIF89a not a png'), True, 'calques/jour/prop.coffre.closed.png', 'wrong_type'),
    (fake_scene, True, 'scene.blend', 'wrong_type'),  # jamais ouverte, seulement reconnue
    (add('../../etc/passwd'), True, '../../etc/passwd', 'path_unsafe'),  # chemin ../
    (add('/etc/passwd'), True, '/etc/passwd', 'path_unsafe'),
    (add('calques\\..\\x.png'), True, 'calques\\..\\x.png', 'path_unsafe'),
    (listed_traversal, True, '../ambiances/jour.webp', 'path_unsafe'),
    (add('notes.txt'), True, 'notes.txt', 'unlisted_file'),
    (add('ambiances/jour.webp', b'changed'), False, 'ambiances/jour.webp', 'sha256_mismatch'),
])
def test_an_invalid_package_is_refused_before_anything_is_stored(http, change, resign, path, issue):
    client, token, access, membership, owner = http
    content = b64(pack(kit_files(), change, resign=resign))
    answer = client.post('/api/v1/universes/coast/maps/3d', json={'package_base64': content})
    assert answer.status_code == 422 and answer.json()['error']['code'] == 'map_package_invalid', answer.text
    # Par MCP (l'IA du créateur) : chaque manque, avec son chemin, pour corriger et renvoyer. Un nom refusé de l'archive
    # n'est jamais renvoyé : l'entrée est désignée par son rang.
    refused = error(call(client, 'import_map_3d', {'universe_id': U, 'map': {'package_base64': content}}))
    assert refused['code'] == 'map_package_invalid'
    wanted = 'archive.' if issue in ('path_unsafe', 'unlisted_file') else path
    assert any(item['path'].startswith(wanted) and item['issue'] == issue for item in refused['details']), refused
    assert path not in json.dumps(refused) or wanted == path
    assert access.list_maps(owner, U)['items'] == [] and stored(access) == {}


def test_too_large_archive_and_files_are_refused(http, monkeypatch):
    client, token, access, membership, owner = http
    monkeypatch.setattr(maps3d, 'MAX_SCENE_BYTES', 1024)
    assert client.post('/api/v1/universes/coast/maps/3d', json=package()).json()['error']['code'] == 'map_package_invalid'
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(**package()))
    assert caught.value.details[0]['issue'] == 'too_large' and caught.value.details[0]['path'].startswith('archive.')
    monkeypatch.setattr(maps3d, 'MAX_SCENE_BYTES', 48 * 1024 * 1024)
    monkeypatch.setattr(maps3d, 'MAX_PACKAGE_BYTES', 1024)
    assert client.post('/api/v1/universes/coast/maps/3d', json=package()).status_code == 413
    # Archive plus grosse que la limite du corps : refusée avant d'être lue en entier.
    monkeypatch.setattr('rpg_codex.api.routes.PACKAGE_BODY_BYTES', 2048)
    assert client.post('/api/v1/universes/coast/maps/3d', json=package()).json()['error']['code'] == 'map_too_large'
    # Bombe : petit zip, gros fichier décompressé.
    monkeypatch.setattr(maps3d, 'MAX_PACKAGE_BYTES', 48 * 1024 * 1024)
    monkeypatch.setattr(maps3d, 'MAX_UNPACKED_BYTES', 64 * 1024)
    with failure('map_too_large'):
        access.import_map_3d(owner, U, Map3DImport(**package(add('zzz.bin', bytes(10 * 1024 * 1024)))))
    assert stored(access) == {}


def test_a_zip_bomb_is_refused_without_decompressing_it(setup, monkeypatch):
    """Revue : entrées très compressées. Une taille annoncée trop grande est refusée avant la lecture ; bzip2 et lzma
    (lents à décompresser) sont refusés ; un paquet refusé n'est pas décompressé une seconde fois pour trouver son id."""
    access, membership, owner = setup
    reads = []
    real = maps3d.read_entry
    monkeypatch.setattr(maps3d, 'read_entry', lambda archive, entry, cap: reads.append(entry.filename) or real(archive, entry, cap))
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in kit_files().items():
            archive.writestr(name, content)
        for index in range(20):
            archive.writestr(f'bombe/{index}.bin', bytes(17 * 1024 * 1024))  # 17 Mio de zéros, quelques Ko compressés
        archive.writestr('lent.bin', b'x' * 1000, compress_type=zipfile.ZIP_BZIP2)
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(package_base64=b64(out.getvalue())))
    issues = [item['issue'] for item in caught.value.details]
    assert issues.count('too_large') == 20 and 'compression' in issues
    assert not any(name.startswith('bombe/') or name == 'lent.bin' for name in reads)
    # Le refus est noté sans relire toute l'archive : seul carte.json est relu pour trouver l'id de la carte.
    assert reads.count('carte.json') == 2 and reads.count('scene.blend') == 1
    assert stored(access) == {}


def layer_too_big(data, files):
    out = io.BytesIO()
    Image.new('RGBA', (2000, 2000)).save(out, format='PNG')
    files['calques/jour/prop.coffre.closed.png'] = out.getvalue()


def test_a_layer_larger_than_the_map_or_too_many_pixels_is_refused_before_decoding(setup, monkeypatch):
    access, membership, owner = setup
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(**package(layer_too_big)))
    assert [(item['path'], item['issue']) for item in caught.value.details] == [
        ('calques/jour/prop.coffre.closed.png', 'image_size')]
    monkeypatch.setattr(maps3d, 'MAX_DECODED_PIXELS', 320 * 240)  # une seule ambiance de la salle
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(**package()))
    assert {item['issue'] for item in caught.value.details} == {'image_size'}
    assert stored(access) == {}


def test_a_new_3d_map_at_world_level_is_the_world_map(setup):
    access, membership, owner = setup
    access.import_map(owner, U, MapImport(id='map/monde', name={'en': 'World'}, image_base64=b64(png()), world=True))
    built = access.import_map_3d(owner, U, Map3DImport(**package(level='world')))
    assert (built['level'], built['world']) == ('world', True)
    old = access.get_map(owner, U, 'map/monde')
    assert (old['world'], old['level']) == (False, 'region')


@pytest.mark.parametrize('content, issue', [(b'not a zip', 'not_a_zip'), (None, 'missing_file')])
def test_not_a_zip_or_no_manifest_is_refused(setup, content, issue):
    access, membership, owner = setup
    if content is None:
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as archive:
            archive.writestr('salle/carte.json', '{}')  # dossier zippé sans carte.json à la racine
        content = out.getvalue()
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(package_base64=b64(content)))
    assert caught.value.details[0]['issue'] == issue


def test_a_manifest_outside_the_format_is_refused_with_its_paths(setup):
    access, membership, owner = setup

    def broken(data, files):
        data['version'] = 2
        data['walls'][0]['c'] = [0.1, 0.1, 0.1, 0.1]
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(**package(broken)))
    assert caught.value.details[0] == {'path': 'carte.json.version', 'issue': 'manifest_invalid', 'message':
                                       'This field does not follow the package format v1 (rpg-platform docs/paquet-carte-3d.md).'}

    def degenerate(data, files):
        data['walls'][0]['c'] = [0.1, 0.1, 0.1, 0.1]
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(**package(degenerate)))
    assert caught.value.details[0]['path'] == 'carte.json.walls.0.c'


def test_an_unknown_key_of_the_manifest_is_never_sent_back(setup):
    access, membership, owner = setup

    def extra(data, files):
        data['<b>' + 'x' * 5000] = 1
        data['inconnu'] = 1
    with failure('map_package_invalid') as caught:
        access.import_map_3d(owner, U, Map3DImport(**package(extra)))
    assert sorted(item['path'] for item in caught.value.details) == ['carte.json.*', 'carte.json.inconnu']


# ---- 5. Vérifications à la réception : signalées dans le rapport, sans bloquer ----

def wall_named(data, ident):
    return next(wall for wall in data['walls'] if wall['id'] == ident)


def scale(data, files):
    data['grid']['cell_px'] = 50  # l'image (320 x 240) ne fait plus 8 x 6 cases de 50 px


def metres(data, files):
    data['grid']['cell_m'] = 2.0  # 5 ft = 1,5 m


def open_wall(data, files):
    data['walls'] = [wall for wall in data['walls'] if wall['id'] != 'ouest']


def off_grid_door(data, files):
    door = wall_named(data, 'porte')
    door['c'] = [door['c'][0] + 0.02, door['c'][1], door['c'][2] + 0.02, door['c'][3]]


def door_without_layers(data, files):
    data['layers'] = [layer for layer in data['layers'] if layer['element'] != 'door:porte']
    for name in list(files):
        if '.porte.' in name:
            files.pop(name)


def door_without_open_state(data, files):
    data['layers'] = [layer for layer in data['layers'] if (layer['element'], layer['state']) != ('door:porte', 'open')]
    for name in list(files):
        if 'door.porte.open' in name:
            files.pop(name)


def layer_wrong_size(data, files):
    layer = next(layer for layer in data['layers'] if layer['element'] == 'prop:coffre' and layer['state'] == 'open')
    layer['bbox'] = [0.0, 0.0, 0.5, 0.5]


def two_initial_states(data, files):
    for layer in data['layers']:
        if layer['element'] == 'prop:coffre':
            layer['initial'] = True


def incomplete_layer(data, files):
    layer = next(layer for layer in data['layers'] if layer['element'] == 'prop:coffre' and layer['state'] == 'open')
    files.pop(layer['files'].pop('nuit')['file'])


def layer_without_door(data, files):
    door = wall_named(data, 'porte')  # la porte devient un mur : ses calques n'ont plus de porte
    door['kind'] = 'wall'
    door.pop('door', None)
    door.pop('secret', None)


def secret_prop(data, files):
    for layer in data['layers']:
        if layer['element'] == 'prop:coffre':
            layer['secret'] = True


def empty_layer(data, files):
    layer = next(layer for layer in data['layers'] if layer['element'] == 'prop:coffre' and layer['state'] == 'open')
    layer['bbox'] = [0.5, 0.5, 0.5, 0.6]


def no_walls(data, files):
    data['walls'] = []


def twilight_missing(data, files):
    gone = next(ambiance for ambiance in data['ambiances'] if ambiance['name'] == 'crepuscule')
    data['ambiances'].remove(gone)
    files.pop(gone['file'])
    for layer in data['layers']:
        files.pop(layer['files'].pop('crepuscule')['file'])


@pytest.mark.parametrize('change, expected', [
    (layer_without_door, ('calque_sans_porte', 'door:porte')),
    (secret_prop, ('secret_incoherent', 'prop:coffre')),
    (empty_layer, ('calque_invalide', 'prop:coffre')),
    (no_walls, ('aucun_mur', None)),
    (twilight_missing, ('ambiance_manquante', None)),
    (scale, ('echelle', None)),
    (metres, ('echelle', None)),
    (open_wall, ('mur_ouvert', 'wall:sud-o')),
    (off_grid_door, ('porte_non_alignee', 'door:porte')),
    (door_without_layers, ('porte_sans_calque', 'door:porte')),
    (door_without_open_state, ('etat_manquant', 'door:porte')),
    (layer_wrong_size, ('calque_taille', 'prop:coffre')),
    (two_initial_states, ('etat_initial', 'prop:coffre')),
    (incomplete_layer, ('calque_incomplet', 'prop:coffre')),
])
def test_each_reception_check_is_reported_without_blocking(setup, change, expected):
    access, membership, owner = setup
    view = access.import_map_3d(owner, U, Map3DImport(**package(change)))
    assert view['way'] == '3d' and expected in codes(view), codes(view)
    assert view['scene3d']['report']['total'] == len(view['scene3d']['report']['controls'])


def many_walls(long):
    def coords(i):
        if long:  # diagonales sur toute la carte
            e = (i % 97) / 1000
            return [e, 0.01, 1.0 - e, 0.99]
        x, y = 0.4 + (i % 70) * 0.12 / 200, 0.4 + (i // 70) * 0.12 / 200  # courts murs ouverts, serrés
        return [x, y, x + 0.05 / 200, y]

    def change(data, files):
        data['grid']['cells'] = [200, 200]
        tmpl = {key: value for key, value in wall_named(data, 'ouest').items() if key not in ('door', 'secret')}
        data['walls'] = [{**tmpl, 'id': f'w{i}', 'kind': 'wall', 'c': coords(i)} for i in range(maps3d.MAX_WALLS)]
    return change


@pytest.mark.parametrize('long', [True, False])
def test_the_open_wall_check_is_bounded_with_the_most_walls_allowed(long):
    import time
    files = kit_files()
    data = manifest(files)
    many_walls(long)(data, files)
    parsed = maps3d.Manifest.model_validate(data)
    start = time.monotonic()
    controls, _ = maps3d.inspect_package(parsed, files)
    assert time.monotonic() - start < 10
    assert any(item['code'] in ('mur_ouvert', 'murs_non_verifies') for item in controls)


def test_a_layer_that_would_show_a_secret_is_made_stricter_and_reported(setup, actors):
    access, membership, owner = setup

    def leaky(data, files):
        for layer in data['layers']:
            if layer['element'] == 'gm:piege':
                layer['visibility'] = 'all'  # piège montré aux joueurs
            if layer['element'] == 'door:secrete':
                layer['secret'] = False  # porte secrète montrée avant sa découverte
    view = access.import_map_3d(owner, U, Map3DImport(**package(leaky, visibility='players')))
    assert {('secret_visible', 'gm:piege'), ('secret_visible', 'door:secrete')} <= codes(view)
    layers = {(layer['element'], layer['state']): layer for layer in view['scene3d']['layers']}
    assert layers[('gm:piege', None)]['visibility'] == 'gm' and layers[('door:secrete', 'open')]['secret'] is True
    access.link_campaign(owner, U, 'campaign/a')  # début de séance : la carte reçue prend effet (DC-17)
    reader = player(actors)
    assert 'layers' not in access.get_map(reader, U, 'map/salle', campaign_ref='campaign/a')['scene3d']
    for path in ('calques/jour/gm.piege.png', 'calques/jour/door.secrete.open.png'):
        with failure('not_found'):
            access.map_file(reader, U, 'map/salle', path, campaign_ref='campaign/a')


def test_a_clean_kit_package_has_an_empty_report_and_keeps_the_kit_controls_apart(setup):
    access, membership, owner = setup

    def kit_said(data, files):
        data['controls'] = [{'code': 'porte_non_alignee', 'element': 'door:porte', 'detail': {'at': [3.0, 5.0]}}]
    report = access.import_map_3d(owner, U, Map3DImport(**package(kit_said)))['scene3d']['report']
    assert report['controls'] == [] and report['kit_controls'][0]['code'] == 'porte_non_alignee'


# ---- 6. Paquet incomplet : signalé, la carte précédente est conservée ----

def test_an_incomplete_package_is_reported_and_the_previous_map_is_kept(http, actors):
    client, token, access, membership, owner = http
    # Carte 2D de secours déjà là, puis une carte 3D.
    flat = access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Fallback'}, image_base64=b64(png()),
                                                 visibility='players'))
    image = client.get('/api/v1/universes/coast/maps/salle/image').content
    refused = client.post('/api/v1/universes/coast/maps/3d', json=package(remove('scene.blend'), expected_revision=1))
    assert refused.status_code == 422 and refused.json()['error']['code'] == 'map_package_invalid'
    kept = access.get_map(owner, U, 'map/salle')
    assert (kept['way'], kept['version'], kept['revision'], kept['name']['text']) == ('2d', 1, 1, 'Fallback')
    assert client.get('/api/v1/universes/coast/maps/salle/image').content == image and stored(access) == {}
    rejected = kept['origin']['last_rejected']
    assert rejected['by'] == owner.sub and rejected['problems'][0]['issue'] == 'missing_file'
    access.link_campaign(owner, U, 'campaign/a')  # début de séance : la carte reçue prend effet (DC-17)
    assert 'origin' not in access.get_map(player(actors), U, 'map/salle', campaign_ref='campaign/a')
    # Le paquet complet remplace la 2D de secours (DC-16) : version 2, voie 3D.
    built = access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=flat['revision'])))
    assert (built['way'], built['version'], built['source']) == ('3d', 2, 'scene3d') and 'last_rejected' not in built['origin']
    # Un paquet 3D incomplet ensuite : la carte 3D reste entière, fichiers compris.
    before = stored(access)
    with failure('map_package_invalid'):
        access.import_map_3d(owner, U, Map3DImport(**package(remove('ambiances/nuit.webp'), expected_revision=2)))
    after = access.get_map(owner, U, 'map/salle')
    assert (after['version'], after['revision']) == (2, 2) and stored(access) == before
    assert after['scene3d'] == built['scene3d']


def test_undoing_an_ai_package_brings_back_the_previous_map(http):
    client, token, access, membership, owner = http
    access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Fallback'}, image_base64=b64(png())))
    image = client.get('/api/v1/universes/coast/maps/salle/image').content
    ok(call(client, 'import_map_3d', {'universe_id': U, 'conversation_id': 'conv-3d',
                                      'map': package(expected_revision=1)}))
    assert {version for version, _ in stored(access)} == {2}
    undone = ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-3d'}}))
    assert undone['undone'][0]['operation'] == 'update'
    back = access.get_map(owner, U, 'map/salle')
    assert (back['way'], back['version'], back['source'], back['scene3d']) == ('2d', 1, 'png', None)
    assert client.get('/api/v1/universes/coast/maps/salle/image').content == image and stored(access) == {}
    # Renvoyer le paquet redonne la version 2.
    assert access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=back['revision'])))['version'] == 2


# ---- 7. Déclaration de droits sur les modèles et textures (DC-22) ----

@pytest.mark.parametrize('declared', [True, False])
def test_the_rights_declaration_is_recorded(setup, actors, declared):
    access, membership, owner = setup

    def rights(data, files):
        data['rights']['declared'] = declared
    view = access.import_map_3d(owner, U, Map3DImport(**package(rights, visibility='players')))
    recorded = view['scene3d']['rights']
    assert recorded['declared'] is declared and recorded['by'] == owner.sub and recorded['at']
    assert (('droits_non_declares', None) in codes(view)) is not declared
    access.link_campaign(owner, U, 'campaign/a')  # début de séance : la carte reçue prend effet (DC-17)
    assert 'rights' not in access.get_map(player(actors), U, 'map/salle', campaign_ref='campaign/a')['scene3d']


def test_a_contributor_or_gm_without_edit_right_cannot_send_a_package(setup, actors):
    access, membership, owner = setup
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    with failure('forbidden'):
        access.import_map_3d(gm, U, Map3DImport(**package()), campaign_ref='campaign/a')
