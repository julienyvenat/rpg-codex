"""CDC « Carte du monde et voyages », lot 0 : mappemonde et cartes de régions reliées (MO-1, MO-3), terres inconnues
(MO-2), lieux connus au départ, secrets (MO-12) et entendus (MO-13), génération selon le niveau (MO-5) ; tests par rôle,
REST et MCP."""
import io
import json

import pytest
from PIL import Image, ImageStat
from sqlalchemy import Column, MetaData, Table, inspect, text

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.models import MapPlace, UniverseMap
from rpg_codex.domain.maps import AreasUpdate, KnowledgeSet, MapGenerate, MapImport, MapPatch, PlacesUpdate
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps import FakeMedia, b64, error, ok, png
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'
WEST = [0, 0, 0.5, 0, 0.5, 1, 0, 1]  # le royaume, connu de tous
EAST = [0.5, 0, 1, 0, 1, 1, 0.5, 1]  # le nord, sous les nuages


def painted(width=400, height=200):
    """Image détaillée (damier) : un voile qui détruit le détail se mesure à l'écart type des pixels."""
    image = Image.new('RGB', (width, height))
    image.putdata([(250, 240, 220) if (x // 4 + y // 4) % 2 else (20, 30, 60) for y in range(height) for x in range(width)])
    out = io.BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()


def world(access, owner):
    for slug, name, visibility in (('royaume', 'Royaume', 'players'), ('nord', 'Terres du Nord', 'players'),
                                   ('village', 'Village', 'players'), ('port', 'Port', 'players'),
                                   ('ruine', 'Ruine oubliée', 'players'), ('repaire', 'Repaire caché', 'gm')):
        access.create_entity(owner, visible(slug, name={'en': name, 'fr': name}, visibility=visibility))
    access.import_map(owner, U, MapImport(id='map/monde', name={'fr': 'Le monde'}, image_base64=b64(painted()),
                                          world=True, visibility='players'))
    access.import_map(owner, U, MapImport(id='map/royaume', name={'fr': 'Le royaume'}, image_base64=b64(png()),
                                          level='region', visibility='players', places=[
        {'location_id': 'location/village', 'x': 0.2, 'y': 0.3, 'known': True},
        {'location_id': 'location/port', 'x': 0.7, 'y': 0.6},
        {'location_id': 'location/ruine', 'x': 0.43, 'y': 0.17},
        {'location_id': 'location/repaire', 'x': 0.9, 'y': 0.9}]))
    access.import_map(owner, U, MapImport(id='map/nord', name={'fr': 'Le nord'}, image_base64=b64(png()), level='region',
                                          visibility='players'))
    return access.set_map_areas(owner, U, 'map/monde', AreasUpdate(expected_revision=1, areas=[
        {'id': 'royaume', 'c': WEST, 'location_id': 'location/royaume', 'map_id': 'map/royaume', 'known': True},
        {'id': 'nord', 'c': EAST, 'name': {'en': 'The North', 'fr': 'Le Nord'}, 'location_id': 'location/nord',
         'map_id': 'map/nord'}]))


def spread(content, box):
    image = Image.open(io.BytesIO(content)).convert('L')
    return ImageStat.Stat(image.crop(tuple(int(value * size) for value, size in zip(box, image.size * 2)))).stddev[0]


def test_world_map_links_regions_and_players_see_only_known_lands(http, actors):
    client, token, access, membership, owner = http
    view = world(access, owner)
    assert (view['level'], view['world'], view['parent']) == ('world', True, None)
    assert [(area['id'], area['map_id'], area['known']) for area in view['areas']] == [
        ('royaume', 'map/royaume', True), ('nord', 'map/nord', False)]
    region = access.get_map(owner, U, 'map/royaume')
    assert region['level'] == 'region' and region['parent'] == {'map_id': 'map/monde', 'area_id': 'royaume'}
    reader = player(actors)
    maps = access.list_maps(reader, U, campaign_ref='campaign/a', lang='fr')
    assert [card['id'] for card in maps['items']] == ['map/monde', 'map/royaume']  # le nord : terre inconnue
    seen = maps['items'][0]
    assert seen['areas'] == [{'id': 'royaume', 'c': WEST, 'name': {'text': 'Royaume', 'content_lang': 'fr'},
                              'state': 'known', 'map_id': 'map/royaume'}]
    assert 'Nord' not in json.dumps(maps) and 'map/nord' not in json.dumps(maps)
    with failure('not_found'):
        access.get_map(reader, U, 'map/nord', campaign_ref='campaign/a')
    with failure('not_found'):
        access.map_image(reader, U, 'map/nord', campaign_ref='campaign/a')
    # L'image du joueur est voilée hors des terres connues : le détail du nord n'est jamais envoyé.
    original = access.map_image(owner, U, 'map/monde')[0]
    veiled, mime, digest = access.map_image(reader, U, 'map/monde', campaign_ref='campaign/a')
    assert mime == 'image/png' and digest != access.get_map(owner, U, 'map/monde')['sha256']
    assert spread(original, (0.55, 0.05, 0.95, 0.95)) > 50 and spread(veiled, (0.55, 0.05, 0.95, 0.95)) < 5
    assert spread(veiled, (0.05, 0.05, 0.45, 0.95)) > 50  # le royaume garde son détail
    # Le groupe entend parler du nord : la zone apparaît, nommée, sans ouvrir sa carte ni lever le voile.
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    access.set_place_knowledge(gm, U, 'location/nord', KnowledgeSet(state='heard'), campaign_ref='campaign/a')
    north = access.get_map(reader, U, 'map/monde', campaign_ref='campaign/a', lang='fr')['areas'][1]
    # Terre entendue : nom et emplacement approximatif, jamais son contour exact.
    assert north == {'id': 'nord', 'x': 0.75, 'y': 0.55, 'approximate': True,
                     'name': {'text': 'Le Nord', 'content_lang': 'fr'}, 'state': 'heard'}
    assert spread(access.map_image(reader, U, 'map/monde', campaign_ref='campaign/a')[0], (0.55, 0.05, 0.95, 0.95)) < 5
    # Une autre campagne n'en sait rien.
    other = actors('user/other', campaigns={'campaign/b': 'player'})
    assert [area['id'] for area in access.get_map(other, U, 'map/monde', campaign_ref='campaign/b')['areas']] == ['royaume']
    # Le groupe y est allé : la terre se découvre et sa carte s'ouvre.
    access.set_place_knowledge(gm, U, 'location/nord', KnowledgeSet(state='visited'), campaign_ref='campaign/a')
    assert access.get_map(reader, U, 'map/monde', campaign_ref='campaign/a')['areas'][1]['map_id'] == 'map/nord'
    assert access.get_map(reader, U, 'map/nord', campaign_ref='campaign/a')['parent'] == {'map_id': 'map/monde', 'area_id': 'nord'}
    assert spread(access.map_image(reader, U, 'map/monde', campaign_ref='campaign/a')[0], (0.55, 0.05, 0.95, 0.95)) > 50
    # Le MJ voit tout, avec l'état de chaque zone pour sa campagne.
    full = access.get_map(gm, U, 'map/monde', campaign_ref='campaign/a')
    assert [(area['id'], area['state']) for area in full['areas']] == [('royaume', 'known'), ('nord', 'visited')]


def test_a_player_never_gets_the_image_of_a_2d_combat_map(http, actors):
    """Carte 2D de combat (niveau « place ») : son image montre les pièces non explorées et celle derrière la porte
    secrète. Seule la table, qui tient le brouillard, la sert au joueur ; le codex ne la donne qu'au MJ et à la table,
    même ouverte depuis une terre connue ou couverte d'une zone connue (YVE-564)."""
    from rpg_codex.domain.maps import WallsUpdate
    client, token, access, membership, owner = http
    world(access, owner)
    access.create_entity(owner, visible('crypte', name={'en': 'Crypt', 'fr': 'Crypte'}, visibility='players'))
    access.import_map(owner, U, MapImport(id='map/crypte', name={'fr': 'La crypte'}, image_base64=b64(painted()),
                                          level='place', visibility='players'))
    access.set_map_walls(owner, U, 'map/crypte', WallsUpdate(expected_revision=1, walls=[
        {'id': 'd-1', 'kind': 'door', 'c': [0.5, 0, 0.5, 1], 'secret': True}]))
    access.set_map_areas(owner, U, 'map/crypte', AreasUpdate(expected_revision=2, areas=[
        {'id': 'tout', 'c': [0, 0, 1, 0, 1, 1, 0, 1], 'known': True}]))
    access.set_map_areas(owner, U, 'map/royaume', AreasUpdate(expected_revision=1, areas=[
        {'id': 'crypte', 'c': WEST, 'location_id': 'location/crypte', 'map_id': 'map/crypte', 'known': True}]))
    reader = player(actors)
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    service = actors('service/table', campaigns={'campaign/a': 'gm'})
    access.grant_service(owner, U, 'service/table', 'campaign/a', ['read'])
    # Le joueur voit la carte (nom, lieux, zones), jamais ses murs ni son image.
    seen = access.get_map(reader, U, 'map/crypte', campaign_ref='campaign/a')
    assert seen['level'] == 'place' and seen['parent'] == {'map_id': 'map/royaume', 'area_id': 'crypte'}
    assert 'walls' not in seen and 'secret' not in json.dumps(seen)
    for size in (None, 512):
        with failure('not_found'):
            access.map_image(reader, U, 'map/crypte', campaign_ref='campaign/a', size=size)
        with failure('not_found'):
            access.map_image(gm, U, 'map/crypte', campaign_ref='campaign/a', projection='players', size=size)
    # Le MJ et la table (jeton de service délégué) gardent l'image complète.
    full = access.map_image(owner, U, 'map/crypte')[0]
    assert access.map_image(gm, U, 'map/crypte', campaign_ref='campaign/a')[0] == full
    assert access.map_image(service, U, 'map/crypte', campaign_ref='campaign/a')[0] == full
    # Sans zone ni carte parente, même réponse ; les cartes du monde et de région restent servies (MO-2).
    access.set_map_areas(owner, U, 'map/crypte', AreasUpdate(expected_revision=3, areas=[]))
    access.set_map_areas(owner, U, 'map/royaume', AreasUpdate(expected_revision=2, areas=[]))
    assert access.get_map(reader, U, 'map/crypte', campaign_ref='campaign/a')['parent'] is None
    # Joueur, en REST (image, réduite ou non, et vue exacte des joueurs demandée par le MJ) et en MCP.
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    for size in ({}, {'size': 512}, {'size': 2048}):
        answer = client.get('/api/v1/universes/coast/maps/crypte/image', params={'campaign_ref': 'campaign/a', **size})
        assert answer.status_code == 404, size
    assert client.get('/api/v1/universes/coast/maps/royaume/image', params={'campaign_ref': 'campaign/a'}).status_code == 200
    assert client.get('/api/v1/universes/coast/maps/monde/image', params={'campaign_ref': 'campaign/a'}).status_code == 200
    mcp = ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/crypte', 'campaign_ref': 'campaign/a'}))
    assert 'walls' not in mcp and 'secret' not in json.dumps(mcp)
    client.headers['Authorization'] = 'Bearer ' + token('user/gm', campaigns={'campaign/a': 'gm'})
    answer = client.get('/api/v1/universes/coast/maps/crypte/image',
                        params={'campaign_ref': 'campaign/a', 'projection': 'players'})
    assert answer.status_code == 404
    answer = client.get('/api/v1/universes/coast/maps/crypte/image', params={'campaign_ref': 'campaign/a'})
    assert answer.status_code == 200 and answer.content == full


def test_secret_places_are_never_sent_and_heard_places_are_approximate(http, actors):
    client, token, access, membership, owner = http
    world(access, owner)
    reader = player(actors)
    seen = access.get_map(reader, U, 'map/royaume', campaign_ref='campaign/a', lang='fr')
    assert seen['places'] == [{'location_id': 'location/village', 'x': 0.2, 'y': 0.3, 'state': 'known',
                               'name': {'text': 'Village', 'content_lang': 'fr'}}]
    for secret in ('ruine', 'Ruine', 'repaire', 'Repaire', 'port', '0.43', '0.17'):
        assert secret not in json.dumps(seen)
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    access.reveal(owner, U, 'location/port', 'campaign/a', scope='all_fields')
    access.set_place_knowledge(gm, U, 'location/ruine', KnowledgeSet(state='heard'), campaign_ref='campaign/a')
    places = {place['location_id']: place for place in
              access.get_map(reader, U, 'map/royaume', campaign_ref='campaign/a', lang='fr')['places']}
    assert set(places) == {'location/village', 'location/port', 'location/ruine'}
    assert (places['location/port']['x'], places['location/port']['state']) == (0.7, 'known')
    assert places['location/ruine'] == {'location_id': 'location/ruine', 'x': 0.45, 'y': 0.15, 'approximate': True,
                                        'state': 'heard', 'name': {'text': 'Ruine oubliée', 'content_lang': 'fr'}}
    # Visité : position exacte. Le repaire (visibilité « gm ») reste absent.
    access.set_place_knowledge(gm, U, 'location/ruine', KnowledgeSet(state='visited'), campaign_ref='campaign/a')
    ruin = next(place for place in access.get_map(reader, U, 'map/royaume', campaign_ref='campaign/a')['places']
                if place['location_id'] == 'location/ruine')
    assert (ruin['x'], ruin['y'], ruin['state'], 'approximate' in ruin) == (0.43, 0.17, 'visited', False)
    assert 'repaire' not in json.dumps(access.list_maps(reader, U, campaign_ref='campaign/a'))
    # Oublier l'état : la ruine redevient secrète.
    access.set_place_knowledge(gm, U, 'location/ruine', KnowledgeSet(state='none'), campaign_ref='campaign/a')
    assert 'ruine' not in json.dumps(access.get_map(reader, U, 'map/royaume', campaign_ref='campaign/a'))
    # Le MJ voit tous les lieux, le drapeau « connu au départ » et l'état pour sa campagne.
    full = {place['location_id']: place for place in access.get_map(gm, U, 'map/royaume', campaign_ref='campaign/a')['places']}
    assert {key: (value['known'], value['state']) for key, value in full.items()} == {
        'location/village': (True, 'known'), 'location/port': (False, 'known'), 'location/ruine': (False, 'secret'),
        'location/repaire': (False, 'secret')}
    # Un joueur ne note rien ; un autre lieu qu'un « location/… » n'existe pas.
    with failure('forbidden'):
        access.set_place_knowledge(reader, U, 'location/ruine', KnowledgeSet(state='heard'), campaign_ref='campaign/a')
    with failure('not_found'):
        access.set_place_knowledge(gm, U, 'location/absent', KnowledgeSet(state='heard'), campaign_ref='campaign/a')
    # Un service délégué en lecture seule ne dévoile rien ; avec « reveal », il note comme le MJ.
    machine = actors('service/gm-agents', campaigns={'campaign/a': 'gm'})
    access.grant_service(owner, U, 'service/gm-agents', 'campaign/a', ['read'])
    with failure('forbidden'):
        access.set_place_knowledge(machine, U, 'location/ruine', KnowledgeSet(state='visited'), campaign_ref='campaign/a')
    access.revoke_service(owner, U, 'service/gm-agents', 'campaign/a')
    access.grant_service(owner, U, 'service/gm-agents', 'campaign/a', ['read', 'reveal'])
    assert access.set_place_knowledge(machine, U, 'location/ruine', KnowledgeSet(state='heard'),
                                      campaign_ref='campaign/a')['state'] == 'heard'


def test_rest_and_mcp_serve_the_same_projection_by_role(http, actors):
    client, token, access, membership, owner = http
    world(access, owner)
    access.reveal(owner, U, 'location/port', 'campaign/a', scope='all_fields')
    # Le MJ (ici le créateur) demande la vue exacte des joueurs, pour la télé.
    projected = client.get('/api/v1/universes/coast/maps/royaume?campaign_ref=campaign/a&projection=players')
    assert projected.status_code == 200, projected.text
    gm_view = client.get('/api/v1/universes/coast/maps/royaume?campaign_ref=campaign/a').json()
    assert len(gm_view['places']) == 4 and 'walls' in gm_view
    assert client.get('/api/v1/universes/coast/maps/royaume?projection=players').status_code == 422  # campagne requise
    mcp_player_view = ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/royaume', 'campaign_ref': 'campaign/a',
                                                  'view': 'player'}))
    assert mcp_player_view == projected.json()
    image = client.get('/api/v1/universes/coast/maps/monde/image?campaign_ref=campaign/a&projection=players&size=512')
    assert image.status_code == 200 and spread(image.content, (0.55, 0.05, 0.95, 0.95)) < 5
    assert Image.open(io.BytesIO(image.content)).size == (400, 200)  # déjà sous 512 px : taille gardée
    # Joueur : REST et MCP donnent la même projection, sans aucun lieu secret ni terre inconnue.
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    rest = client.get('/api/v1/universes/coast/maps?campaign_ref=campaign/a').json()
    assert [card['id'] for card in rest['items']] == ['map/monde', 'map/royaume']
    assert rest['items'][1] == projected.json()
    mcp = ok(call(client, 'list_maps', {'universe_id': U, 'campaign_ref': 'campaign/a'}))
    assert mcp == rest
    for secret in ('ruine', 'repaire', 'map/nord', 'Nord'):
        assert secret not in json.dumps(rest)
    assert client.get('/api/v1/universes/coast/maps/nord?campaign_ref=campaign/a').status_code == 404
    assert client.get('/api/v1/universes/coast/maps/nord/image?campaign_ref=campaign/a').status_code == 404
    veiled = client.get('/api/v1/universes/coast/maps/monde/image?campaign_ref=campaign/a')
    assert veiled.status_code == 200 and spread(veiled.content, (0.55, 0.05, 0.95, 0.95)) < 5
    # Un joueur n'écrit ni zones ni connaissance.
    assert client.put('/api/v1/universes/coast/maps/monde/areas?campaign_ref=campaign/a',
                      json={'expected_revision': 2, 'areas': []}).status_code == 403
    assert client.put('/api/v1/universes/coast/place-knowledge/ruine?campaign_ref=campaign/a',
                      json={'state': 'heard'}).status_code == 403
    assert error(call(client, 'set_place_knowledge', {'universe_id': U, 'location_id': 'location/ruine',
                                                      'campaign_ref': 'campaign/a', 'state': 'heard'}))['code'] == 'forbidden'
    # Le MJ de la campagne note un lieu entendu, par REST ou MCP.
    client.headers['Authorization'] = 'Bearer ' + token('user/owner', campaigns={'campaign/a': 'gm'})
    noted = client.put('/api/v1/universes/coast/place-knowledge/ruine?campaign_ref=campaign/a', json={'state': 'heard'})
    assert noted.status_code == 200 and noted.json()['state'] == 'heard'
    assert ok(call(client, 'set_place_knowledge', {'universe_id': U, 'location_id': 'location/port',
                                                   'campaign_ref': 'campaign/a', 'state': 'visited'}))['state'] == 'visited'
    # Un lieu réservé au MJ (visibilité « gm ») ne s'entend pas : comme pour une révélation, la visibilité plafonne.
    assert error(call(client, 'set_place_knowledge', {'universe_id': U, 'location_id': 'location/repaire',
                                                      'campaign_ref': 'campaign/a', 'state': 'heard'}))['code'] == 'validation_error'
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    heard = {place['location_id']: place for place in
             client.get('/api/v1/universes/coast/maps/royaume?campaign_ref=campaign/a').json()['places']}
    assert heard['location/ruine']['approximate'] is True and heard['location/port']['state'] == 'visited'
    assert 'location/repaire' not in heard


def test_images_are_bounded_for_phones(http):
    client, token, access, membership, owner = http
    access.import_map(owner, U, MapImport(id='map/big', name={'en': 'Big'}, image_base64=b64(png(3000, 1500))))
    small = client.get('/api/v1/universes/coast/maps/big/image?size=1024')
    assert small.status_code == 200 and Image.open(io.BytesIO(small.content)).size == (1024, 512)
    assert small.headers['etag'] != client.get('/api/v1/universes/coast/maps/big/image').headers['etag']
    assert client.get('/api/v1/universes/coast/maps/big/image?size=700').status_code == 422


@pytest.mark.parametrize('areas, code, path', [
    ([{'id': 'a', 'c': WEST, 'map_id': 'map/monde'}], 'not_found', 'areas.0.map_id'),  # elle-même
    ([{'id': 'a', 'c': WEST, 'map_id': 'map/absente'}], 'not_found', 'areas.0.map_id'),
    ([{'id': 'a', 'c': WEST, 'map_id': 'map/royaume'}, {'id': 'b', 'c': EAST, 'map_id': 'map/royaume'}], 'conflict',
     'areas.1.map_id'),
    ([{'id': 'a', 'c': WEST}, {'id': 'a', 'c': EAST}], 'validation_error', 'areas.1.id'),
    ([{'id': 'a', 'c': [0, 0, 0.5, 0.5, 1, 1]}], 'validation_error', 'areas.0.c'),
    ([{'id': 'a', 'c': WEST, 'location_id': 'location/absent'}], 'not_found', 'areas.0.location_id'),
])
def test_invalid_areas_are_refused_with_a_usable_error(http, areas, code, path):
    client, token, access, membership, owner = http
    world(access, owner)
    failed = error(call(client, 'set_map_areas', {'universe_id': U, 'map_id': 'map/monde',
                                                  'update': {'expected_revision': 2, 'areas': areas}}))
    assert failed['code'] == code and failed['details'][0]['path'] == path
    assert len(access.get_map(owner, U, 'map/monde')['areas']) == 2


def test_levels_keep_world_region_place_order(http):
    client, token, access, membership, owner = http
    world(access, owner)
    access.import_map(owner, U, MapImport(id='map/village', name={'en': 'Village'}, image_base64=b64(png())))
    assert access.get_map(owner, U, 'map/village')['level'] == 'place'
    # Une région ouvre un plan de lieu, jamais une autre région ni la carte du monde.
    access.set_map_areas(owner, U, 'map/royaume', AreasUpdate(expected_revision=1, areas=[
        {'id': 'village', 'c': [0.1, 0.1, 0.3, 0.1, 0.3, 0.4], 'location_id': 'location/village', 'map_id': 'map/village',
         'known': True}]))
    with failure('validation_error'):
        access.set_map_areas(owner, U, 'map/nord', AreasUpdate(expected_revision=1, areas=[
            {'id': 'x', 'c': WEST, 'map_id': 'map/royaume'}]))
    with failure('validation_error'):  # le plan du village ne peut pas devenir une région ouverte par une région
        access.update_map(owner, U, 'map/village', MapPatch(expected_revision=1, level='region'))
    with failure('validation_error'):
        access.update_map(owner, U, 'map/royaume', MapPatch(expected_revision=2, level='world', world=False))
    # Une carte ouverte par une zone ne se supprime pas sans retirer le lien.
    failed = error(call(client, 'delete_map', {'universe_id': U, 'map_id': 'map/royaume', 'expected_revision': 2}))
    assert failed['code'] == 'conflict' and failed['details'][0]['issue'] == 'map_linked'
    # Une seule carte du monde : l'ancienne, dont les zones ouvrent des cartes, n'est pas remplacée sans le dire.
    access.import_map(owner, U, MapImport(id='map/autre', name={'en': 'Other'}, image_base64=b64(png())))
    with failure('conflict'):
        access.update_map(owner, U, 'map/autre', MapPatch(expected_revision=1, world=True))
    with failure('validation_error'):  # le nord est ouvert par une zone du monde : il ne devient pas le monde
        access.update_map(owner, U, 'map/nord', MapPatch(expected_revision=1, world=True))
    access.set_map_areas(owner, U, 'map/monde', AreasUpdate(expected_revision=2, areas=[]))
    promoted = access.update_map(owner, U, 'map/nord', MapPatch(expected_revision=1, level='world'))
    assert (promoted['level'], promoted['world']) == ('world', True)
    former = access.get_map(owner, U, 'map/monde')
    assert (former['level'], former['world']) == ('region', False)
    # Supprimer un lieu retire ses placements, le nom de ses zones et ce que les campagnes en savaient.
    access.delete_entity(owner, U, 'location/village', access.get_entity(owner, U, 'location/village')['revision'])
    region = access.get_map(owner, U, 'map/royaume')
    assert region['areas'][0]['location_id'] is None and 'location/village' not in [p['location_id'] for p in region['places']]


def test_known_places_survive_moves_and_generation_uses_the_level_style(http):
    client, token, access, membership, owner = http
    world(access, owner)
    moved = access.set_map_places(owner, U, 'map/royaume', PlacesUpdate(expected_revision=1, places=[
        {'location_id': 'location/village', 'x': 0.25, 'y': 0.35}, {'location_id': 'location/port', 'x': 0.7, 'y': 0.6,
                                                                     'known': True}]))
    known = {place['location_id']: place['known'] for place in moved['places']}
    assert known['location/village'] and known['location/port'] and not known['location/ruine']
    access.media = FakeMedia()
    for slug, level, style in (('carte-monde', None, 'style/place-map'), ('vallee', 'region', 'style/region-map'),
                               ('auberge', 'place', 'style/place-map')):
        generated = access.generate_map(owner, U, MapGenerate(id='map/' + slug, name={'en': slug}, prompt='x', level=level))
        assert access.media.styles[-1] == style and generated['level'] == (level or 'place')
    access.set_map_areas(owner, U, 'map/monde', AreasUpdate(expected_revision=2, areas=[]))
    access.generate_map(owner, U, MapGenerate(id='map/planisphere', name={'en': 'x'}, prompt='x', world=True))
    assert access.media.styles[-1] == 'style/world-map'
    with failure('validation_error'):
        access.generate_map(owner, U, MapGenerate(id='map/bad', name={'en': 'x'}, prompt='x', world=True, level='region'))


def test_ai_area_writes_wait_for_the_creator_and_are_undone_with_the_conversation(http):
    client, token, access, membership, owner = http
    world(access, owner)
    # Carte faite à la main : l'écriture de l'IA attend le créateur (avant / après), puis s'applique.
    held = ok(call(client, 'set_map_areas', {'universe_id': U, 'map_id': 'map/monde', 'conversation_id': 'conv-areas',
                                             'update': {'expected_revision': 2, 'areas': [{'id': 'tout', 'c': WEST,
                                                                                           'known': True}]}}))
    assert held['pending_change']['status'] == 'pending'
    change = client.get('/api/v1/universes/coast/pending-changes').json()['items'][0]
    assert [area['id'] for area in change['before']['areas']] == ['royaume', 'nord'] and change['after']['areas'][0]['id'] == 'tout'
    slug = change['id'].split('/')[1]
    assert client.post(f'/api/v1/universes/coast/pending-changes/{slug}/decision', json={'decision': 'accept'}).status_code == 200
    assert [area['id'] for area in access.get_map(owner, U, 'map/monde')['areas']] == ['tout']
    # Carte de l'IA : écrite directement, annulée avec la conversation.
    ok(call(client, 'import_map', {'universe_id': U, 'conversation_id': 'conv-ia', 'map': {
        'id': 'map/ile', 'name': {'en': 'Isle'}, 'image_base64': b64(png()), 'level': 'region'}}))
    ok(call(client, 'set_map_areas', {'universe_id': U, 'map_id': 'map/ile', 'conversation_id': 'conv-ia',
                                      'update': {'expected_revision': 1, 'areas': [{'id': 'baie', 'c': EAST}]}}))
    assert access.get_map(owner, U, 'map/ile')['areas'][0]['id'] == 'baie'
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-ia'}}))
    assert access.get_map(owner, U, 'map/ile')['areas'] == []


def test_migration_23_gives_existing_maps_a_level(engine):
    assert migrate(engine, target_version=22) == 22
    with engine.begin() as connection:
        # Installation existante : ses tables n'ont pas encore les colonnes (une base neuve les a dès la migration 13).
        connection.exec_driver_sql('DROP TABLE codex_map_place')
        connection.exec_driver_sql('DROP TABLE codex_map')
        for model, added in ((UniverseMap, ('level', 'areas')), (MapPlace, ('known',))):
            Table(model.__tablename__, MetaData(), *[Column(column.name, column.type, primary_key=column.primary_key)
                                                     for column in model.__table__.columns if column.name not in added]
                  ).create(connection)
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                   "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{\"en\": \"Old\"}', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_entity (id, universe_id, type, name, visibility, data, field_visibility, "
                                   "tags, sources, revision, created_at, updated_at) VALUES ('location/inn', 'universe/old', "
                                   "'location', '{\"en\": \"Inn\"}', 'gm', '{}', '{}', '[]', '[]', 1, '2026-01-01', '2026-01-01')")
        for slug, is_world in (('old-world', 'true'), ('old-crypt', 'false')):
            connection.exec_driver_sql(
                "INSERT INTO codex_map (id, universe_id, name, source, visibility, world, mime, width, height, sha256, image, "
                "origin, revision, created_at, updated_at, walls, lights, difficult_terrain, elevation_zones, wall_height) "
                f"VALUES ('map/{slug}', 'universe/old', '{{\"en\": \"Old\"}}', 'png', 'gm', {is_world}, 'image/png', 10, 10, "
                "'x', X'00', '{}', 1, '2026-01-01', '2026-01-01', '[]', '[]', '[]', '[]', 3)")
        connection.exec_driver_sql("INSERT INTO codex_map_place VALUES ('universe/old', 'map/old-crypt', 'location/inn', 0.5, 0.5)")
    assert migrate(engine, target_version=23) == 23 and current_version(engine) == 23 and migrate(engine) == 36
    assert 'codex_place_knowledge' in inspect(engine).get_table_names()
    with engine.connect() as connection:
        levels = dict(connection.execute(text("SELECT id, level FROM codex_map WHERE universe_id = 'universe/old'")).all())
        assert levels == {'map/old-world': 'world', 'map/old-crypt': 'place'}
        areas = connection.execute(text("SELECT areas FROM codex_map WHERE id = 'map/old-world'")).scalar()
        assert (json.loads(areas) if isinstance(areas, str) else areas) == []
        assert connection.execute(text("SELECT known FROM codex_map_place WHERE map_id = 'map/old-crypt'")).scalar() in (0, False)
