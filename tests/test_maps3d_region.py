"""CDC « Décors et cartes de combat en 3D », lot 4 (DC-11, §14-2) : carte de région depuis une scène 3D, lien entre une
carte de combat découpée dans la scène de région et sa carte de région.

Paquets de référence : ceux de l'essai sous Blender du kit (rpg-gm-agents ``tests/kit_carte3d_region.py``, kit 1.1.0,
Blender 5.3.1). ``fixtures/carte3d-vallee.zip`` : vallée de 300 × 200 m (30 × 20 cases de 10 m) exportée avec
``--region`` ; ``fixtures/carte3d-clairiere.zip`` : clairière de 20 × 16 cases de 5 pieds (30 × 24 m) découpée dans sa
scène à (150, 40) m puis détaillée (un éboulis, un rocher déplaçable).
"""
import json
import zipfile
from pathlib import Path

import pytest

from rpg_codex.domain.maps import MapImport
from rpg_codex.domain.maps3d import Map3DImport
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401 (fixtures)
from tests.test_maps3d_upload import ask, send
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_maps import b64, png
from tests.test_maps3d import codes, pack

U = 'universe/coast'
FIXTURES = Path(__file__).parent / 'fixtures'


def files(name):
    with zipfile.ZipFile(FIXTURES / f'carte3d-{name}.zip') as archive:
        return {item: archive.read(item) for item in archive.namelist()}


def package(name, change=None, **values):
    return Map3DImport(package_base64=b64(pack(files(name), change)), **values)


def region_codes(view):
    return {c for c in codes(view) if c[0].startswith(('region', 'decoupe'))}


def test_a_region_scene_gives_the_region_map_without_combat_checks(setup):
    access, _, owner = setup
    view = access.import_map_3d(owner, U, package('vallee'))
    assert (view['id'], view['level'], view['way'], view['world']) == ('map/vallee', 'region', '3d', False)
    # Une carte de région n'a ni murs ni ambiances de crépuscule et de nuit : rien à signaler (DC-11).
    assert view['scene3d']['report']['controls'] == [] and 'region' not in view['scene3d']
    assert view['scene3d']['grid'] == {'cells': [30, 20], 'cell_px': 20, 'distance_per_cell': 10.0, 'unit': 'm',
                                       'cell_m': 10.0}
    image, mime, _ = access.map_image(owner, U, 'map/vallee')
    assert mime == 'image/webp' and image == files('vallee')['ambiances/jour.webp']
    # Le niveau demandé à l'envoi l'emporte : la scène de région devient la carte du monde.
    world = access.import_map_3d(owner, U, package('vallee', lambda m, f: m['map'].update(id='map/monde'),
                                                   level='world'))
    assert (world['level'], world['world']) == ('world', True)
    # Un paquet de région renvoyé sans niveau ne rétrograde pas la carte du monde.
    again = access.import_map_3d(owner, U, package('vallee', lambda m, f: m['map'].update(id='map/monde'),
                                                   expected_revision=world['revision']))
    assert (again['level'], again['world'], again['version']) == ('world', True, 2)


def test_a_glade_cut_in_the_region_keeps_its_place_on_the_region_map(setup):
    access, _, owner = setup
    region = access.import_map_3d(owner, U, package('vallee'))
    glade = access.import_map_3d(owner, U, package('clairiere'))
    assert glade['level'] == 'place' and glade['scene3d']['region'] == {'map_id': 'map/vallee',
                                                                        'bbox': [0.5, 0.68, 0.6, 0.8]}
    assert region_codes(glade) == set()
    # L'emprise correspond à la carte découpée : sa taille en mètres sur la carte de région est celle de la grille.
    x0, y0, x1, y1 = glade['scene3d']['region']['bbox']
    grid, cut = region['scene3d']['grid'], glade['scene3d']['grid']
    assert (x1 - x0) * grid['cells'][0] * grid['cell_m'] == pytest.approx(cut['cells'][0] * cut['cell_m'])
    assert (y1 - y0) * grid['cells'][1] * grid['cell_m'] == pytest.approx(cut['cells'][1] * cut['cell_m'])
    # Sur l'image de la région, l'emprise tombe sur la clairière : la rivière la traverse en son milieu.
    image = region['scene3d']['image']
    assert round(x0 * image['width']) == 300 and round(x1 * image['width']) == 360  # rivière de 322 à 338 px
    assert access.get_map(owner, U, 'map/clairiere')['scene3d']['region']['map_id'] == 'map/vallee'


@pytest.mark.parametrize('bbox, expected', [
    ([0.5, 0.68, 0.6, 0.8], set()),
    ([0.1, 0.1, 0.2, 0.22], set()),  # autre place, même taille : c'est au créateur de choisir où est la clairière
    ([0.5, 0.68, 0.605, 0.8], set()),  # 1,5 m de plus : une case de la clairière, tolérée
    ([0.5, 0.68, 0.61, 0.8], {('decoupe_incoherente', 'map/vallee')}),  # 3 m de plus : deux cases
    ([0.5, 0.68, 0.7, 0.8], {('decoupe_incoherente', 'map/vallee')}),  # deux fois trop large
    ([0.5, 0.6, 0.6, 0.8], {('decoupe_incoherente', 'map/vallee')}),  # deux fois trop haute
])
def test_a_footprint_that_does_not_match_the_cut_map_is_reported_without_blocking(setup, bbox, expected):
    access, _, owner = setup
    access.import_map_3d(owner, U, package('vallee'))
    view = access.import_map_3d(owner, U, package('clairiere', lambda m, f: m['region'].update(bbox=bbox)))
    assert view['scene3d']['region']['bbox'] == bbox
    assert region_codes(view) == expected


def test_a_missing_two_d_or_place_region_is_reported_and_the_link_kept(setup):
    access, _, owner = setup
    # Envoyée avant sa région : acceptée, le lien est gardé, le manque signalé.
    view = access.import_map_3d(owner, U, package('clairiere'))
    assert region_codes(view) == {('region_inconnue', 'map/vallee')} and view['scene3d']['region']
    # Carte de région en 2D (image importée) : pas d'étendue en mètres à comparer.
    access.import_map(owner, U, MapImport(id='map/vallee', name={'en': 'Valley'}, image_base64=b64(png()),
                                          level='region'))
    view = access.import_map_3d(owner, U, package('clairiere', expected_revision=view['revision']))
    assert region_codes(view) == {('region_sans_scene', 'map/vallee')}
    # Un lieu ne contient pas de carte de combat en extérieur ; une carte ne se découpe pas dans elle-même.
    access.import_map(owner, U, MapImport(id='map/auberge', name={'en': 'Inn'}, image_base64=b64(png())))
    view = access.import_map_3d(owner, U, package('clairiere', lambda m, f: m['region'].update(map_id='map/auberge'),
                                                  expected_revision=view['revision']))
    assert region_codes(view) == {('region_niveau', 'map/auberge')}
    view = access.import_map_3d(owner, U, package('clairiere', lambda m, f: m['region'].update(map_id='map/clairiere'),
                                                  expected_revision=view['revision']))
    assert region_codes(view) == {('region_inconnue', 'map/clairiere')}


@pytest.mark.parametrize('change, path', [
    (lambda m, f: m['region'].update(bbox=[0.6, 0.68, 0.5, 0.8]), '.region'),
    (lambda m, f: m['region'].update(bbox=[0.5, 0.68, 0.6, 1.2]), '.region.bbox.3'),
    (lambda m, f: m['region'].update(map_id='vallee'), '.region.map_id'),
    (lambda m, f: m['region'].update(extra=1), '.region.extra'),
    (lambda m, f: m['map'].update(level='region'), ''),  # une carte de région n'est pas découpée
    (lambda m, f: m['map'].update(level='world'), '.map.level'),
])
def test_a_malformed_region_link_is_refused(setup, change, path):
    access, _, owner = setup
    with pytest.raises(Exception) as caught:
        access.import_map_3d(owner, U, package('clairiere', change))
    assert caught.value.code == 'map_package_invalid'
    assert any(item['path'].startswith('carte.json' + path) for item in caught.value.details), caught.value.details


def test_the_region_link_is_for_the_creator_and_the_gm_only(setup, actors):
    access, _, owner = setup
    access.import_map_3d(owner, U, package('vallee', visibility='players'))
    access.import_map_3d(owner, U, package('clairiere', visibility='players'))
    access.link_campaign(owner, U, 'campaign/a')  # début de séance : la carte reçue prend effet (DC-17)
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    assert access.get_map(gm, U, 'map/clairiere', campaign_ref='campaign/a')['scene3d']['region']
    for view in (access.get_map(player(actors), U, 'map/clairiere', campaign_ref='campaign/a'),
                 access.get_map(gm, U, 'map/clairiere', campaign_ref='campaign/a', projection='players')):
        assert 'region' not in view['scene3d'] and 'vallee' not in json.dumps(view)


def test_the_effective_level_decides_the_combat_checks_and_the_region_link(setup):
    """Niveau effectif : celui de l'envoi, sinon celui de la carte remplacée, sinon celui du paquet."""
    access, _, owner = setup
    rename = lambda slug: lambda m, f: m['map'].update(id=slug)  # noqa: E731
    # Un lien de région sur une carte qui sera de région ou du monde est refusé, quel que soit le chemin du niveau.
    for values in ({'level': 'region'}, {'level': 'world'}):
        with pytest.raises(Exception) as caught:
            access.import_map_3d(owner, U, package('clairiere', rename('map/r2'), **values))
        assert caught.value.code == 'map_package_invalid'
        assert [item['path'] for item in caught.value.details] == ['carte.json.region']
    assert access.list_maps(owner, U)['items'] == []
    world = access.import_map_3d(owner, U, package('vallee', rename('map/monde'), level='world'))
    with pytest.raises(Exception) as caught:
        access.import_map_3d(owner, U, package('clairiere', rename('map/monde'), expected_revision=world['revision']))
    assert caught.value.code == 'map_package_invalid'
    kept = access.get_map(owner, U, 'map/monde')
    assert (kept['revision'], kept['version']) == (world['revision'], 1) and 'region' not in kept['scene3d']
    assert kept['origin']['last_rejected']['problems'][0]['path'] == 'carte.json.region'
    # Une carte du monde remplacée par un paquet sans niveau n'a pas de faux contrôles de combat.
    again = access.import_map_3d(owner, U, package('vallee', lambda m, f: (m['map'].update(id='map/monde'),
                                                                         m['map'].pop('level')),
                                                   expected_revision=world['revision']))
    assert (again['level'], again['scene3d']['report']['controls']) == ('world', [])
    # Une carte de combat remplacée par un paquet marqué région garde ses contrôles de combat (DC-14).
    glade = access.import_map_3d(owner, U, package('clairiere'))
    flat = access.import_map_3d(owner, U, package('vallee', rename('map/clairiere'),
                                                  expected_revision=glade['revision']))
    assert flat['level'] == 'place'
    assert {('aucun_mur', None), ('ambiance_manquante', None)} <= codes(flat)


def test_a_region_link_sent_to_a_one_time_address_is_kept_and_checked(http):
    client, token, access, membership, owner = http
    for name in ('vallee', 'clairiere'):
        upload = ask(client).json()
        sent = send(client, upload['upload_url'], pack(files(name)))
        assert sent.status_code == 201, sent.text
    view = sent.json()
    assert view['scene3d']['region'] == {'map_id': 'map/vallee', 'bbox': [0.5, 0.68, 0.6, 0.8]}
    assert region_codes(view) == set()
    region = client.get('/api/v1/universes/coast/maps/vallee').json()
    assert region['level'] == 'region' and region['scene3d']['report']['controls'] == []
    upload = ask(client, level='region').json()
    refused = send(client, upload['upload_url'], pack(files('clairiere'), lambda m, f: m['map'].update(id='map/r2')))
    assert refused.status_code == 422 and refused.json()['error']['code'] == 'map_package_invalid'
    # Remplacer la carte de région par un paquet qui porte un lien de région : refusé, carte gardée, refus noté.
    upload = ask(client, expected_revision=region['revision']).json()
    refused = send(client, upload['upload_url'], pack(files('clairiere'), lambda m, f: m['map'].update(id='map/vallee')))
    assert refused.status_code == 422 and refused.json()['error']['code'] == 'map_package_invalid'
    kept = client.get('/api/v1/universes/coast/maps/vallee').json()
    assert (kept['revision'], kept['level'], kept['version']) == (region['revision'], 'region', 1)
    assert kept['origin']['last_rejected']['problems'][0]['path'] == 'carte.json.region'


def test_a_player_gets_the_region_image_veiled_by_known_lands_and_never_its_files(setup, actors):
    """YVE-563 : une carte 3D à zones se voile comme une carte 2D (terres connues, MO-2) ; ses ambiances brutes jamais."""
    from rpg_codex.domain.maps import AreasUpdate
    access, _, owner = setup
    made = access.import_map_3d(owner, U, package('vallee', visibility='players'))
    access.set_map_areas(owner, U, 'map/vallee', AreasUpdate(expected_revision=made['revision'], areas=[
        {'id': 'ouest', 'c': [0, 0, 0.5, 0, 0.5, 1, 0, 1], 'known': True},
        {'id': 'est', 'c': [0.5, 0, 1, 0, 1, 1, 0.5, 1]}]))
    access.link_campaign(owner, U, 'campaign/a')
    full = access.map_image(owner, U, 'map/vallee')[0]
    veiled, mime, _ = access.map_image(player(actors), U, 'map/vallee', campaign_ref='campaign/a')
    assert veiled != full and mime.startswith('image/')
    with failure('not_found'):
        access.map_file(player(actors), U, 'map/vallee', 'ambiances/jour.webp', campaign_ref='campaign/a')
