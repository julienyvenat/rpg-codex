"""CDC « Murs, portes, vision et éclairage », lot 0 : murs, portes, fenêtres et lumières des cartes, import Foundry VTT et
Universal VTT (MV-1, MV-4), données MJ seul (secrets, difficultés) et tests par rôle sur les réponses REST et MCP."""
import json

import pytest
from sqlalchemy import inspect, text

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.maps import MapImport, UvttImport, WallsUpdate, foundry_walls, uvtt_walls
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps import b64, error, ok, png, scene
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'
WALLS = [
    {'id': 'w-1', 'kind': 'wall', 'c': [0, 0, 0.5, 0]},
    {'id': 'w-2', 'kind': 'window', 'c': [0.5, 0, 1, 0]},
    {'id': 'd-1', 'kind': 'door', 'c': [0, 0.5, 0, 1], 'door': 'locked', 'dc': 15},
    {'id': 'd-2', 'kind': 'door', 'c': [1, 0.5, 1, 1], 'secret': True, 'dc': 12},
]
LIGHTS = [{'id': 'l-1', 'x': 0.25, 'y': 0.75, 'bright': 20, 'dim': 40, 'color': '#ffaa33'}]


def card(access, owner, visibility='players'):
    return access.import_map(owner, U, MapImport(id='map/crypt', name={'en': 'Crypt', 'fr': 'Crypte'},
                                                 image_base64=b64(png()), visibility=visibility))


def test_walls_doors_windows_and_lights_are_saved_with_the_map(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/crypt', 'name': {'en': 'Crypt'}, 'image_base64': b64(png())}}))
    # L'IA du créateur (MCP) pose les murs ; REST rend la même vue.
    view = ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'update': {
        'expected_revision': 1, 'walls': WALLS, 'lights': LIGHTS}}))
    assert view['revision'] == 2
    walls = {wall['id']: wall for wall in view['walls']}
    # Un mur et une fenêtre se distinguent (MV-4) ; une porte a un état, fermée par défaut.
    assert (walls['w-1']['kind'], walls['w-2']['kind']) == ('wall', 'window')
    assert walls['w-1']['c'] == [0.0, 0.0, 0.5, 0.0] and walls['w-1']['door'] is None
    assert (walls['d-1']['door'], walls['d-1']['dc'], walls['d-1']['secret']) == ('locked', 15, False)
    assert (walls['d-2']['door'], walls['d-2']['secret'], walls['d-2']['discovered']) == ('closed', True, False)
    assert view['lights'] == [{'id': 'l-1', 'x': 0.25, 'y': 0.75, 'bright': 20.0, 'dim': 40.0, 'color': '#ffaa33', 'on': True}]
    assert client.get('/api/v1/universes/coast/maps/crypt').json() == ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/crypt'}))
    # Le Studio (REST) enregistre son dessin : seuls les champs fournis changent ; version par carte.
    lit = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 2, 'lights': [{**LIGHTS[0], 'on': False}]})
    assert lit.status_code == 200, lit.text
    lit = lit.json()
    assert lit['revision'] == 3 and len(lit['walls']) == 4 and lit['lights'][0]['on'] is False
    stale = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 2, 'walls': []})
    assert stale.status_code == 409
    cleared = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 3, 'walls': []}).json()
    assert cleared['walls'] == [] and len(cleared['lights']) == 1


@pytest.mark.parametrize('walls, lights, path', [
    ([{'id': 'w-1', 'c': [0, 0, 0, 0]}], [], 'walls.0.c'),  # segment de longueur nulle
    ([{'id': 'w-1', 'c': [0, 0, 1.5, 0]}], [], 'walls.0.c.2'),  # hors de l'image
    ([{'id': 'w-1', 'c': [0, 0, 1, 0]}, {'id': 'w-1', 'c': [0, 1, 1, 1]}], [], 'walls.1.id'),
    ([{'id': 'w-1', 'kind': 'wall', 'door': 'open', 'c': [0, 0, 1, 0]}], [], 'walls.0.door'),  # état réservé aux portes
    ([], [{'id': 'l-1', 'x': 0.5, 'y': 0.5, 'bright': 30, 'dim': 10}], 'lights.0.dim'),
    ([], [{'id': 'l-1', 'x': 0.5, 'y': 0.5, 'bright': 10, 'dim': 20, 'color': 'red'}], 'lights.0.color'),
    (None, None, 'walls'),  # ni murs ni lumières : rien à écrire
])
def test_invalid_walls_and_lights_are_refused_with_a_usable_error(http, walls, lights, path):
    client, token, access, membership, owner = http
    card(access, owner)
    failed = error(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'update': {
        'expected_revision': 1, **({'walls': walls, 'lights': lights} if walls is not None else {})}}))
    assert failed['code'] == 'validation_error' and failed['details'][0]['path'] in (path, 'update.' + path)
    assert access.get_map(owner, U, 'map/crypt')['walls'] == []


def test_secrets_and_difficulties_never_reach_a_player(http, actors):
    """Tests par rôle : créateur, MJ autorisé et service de table voient tout ; un joueur ne reçoit ni mur, ni porte, ni
    lumière (la table lui enverra seulement ce que voit son personnage, lot 3) ; un étranger ne voit rien."""
    client, token, access, membership, owner = http
    card(access, owner)
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=WALLS, lights=LIGHTS))
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    full = access.get_map(gm, U, 'map/crypt', campaign_ref='campaign/a')
    assert {wall['id'] for wall in full['walls']} == {'w-1', 'w-2', 'd-1', 'd-2'} and full['lights']
    service = actors('service/table', campaigns={'campaign/a': 'gm'})
    access.grant_service(owner, U, 'service/table', 'campaign/a', ['read'])
    assert len(access.get_map(service, U, 'map/crypt', campaign_ref='campaign/a')['walls']) == 4
    reader = player(actors)
    for view in (access.get_map(reader, U, 'map/crypt', campaign_ref='campaign/a'),
                 access.list_maps(reader, U, campaign_ref='campaign/a')['items'][0]):
        assert 'walls' not in view and 'lights' not in view and 'origin' not in view
        dumped = json.dumps(view)
        assert 'secret' not in dumped and '"dc"' not in dumped and 'd-2' not in dumped
    # Un joueur, un MJ sans droit d'édition ou un étranger n'écrivent pas les murs.
    for who, campaign, code in ((reader, 'campaign/a', 'forbidden'), (gm, 'campaign/a', 'forbidden'),
                                (actors('user/stranger', campaigns={}), None, 'not_found')):
        with failure(code):
            access.set_map_walls(who, U, 'map/crypt', WallsUpdate(expected_revision=2, walls=[]), campaign_ref=campaign)


def test_player_rest_and_mcp_answers_carry_no_wall(http, actors):
    client, token, access, membership, owner = http
    card(access, owner)
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=WALLS, lights=LIGHTS))
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    rest = client.get('/api/v1/universes/coast/maps/crypt', params={'campaign_ref': 'campaign/a'})
    assert rest.status_code == 200 and 'walls' not in rest.json() and 'lights' not in rest.json()
    listed = client.get('/api/v1/universes/coast/maps', params={'campaign_ref': 'campaign/a'}).json()
    assert 'secret' not in json.dumps(listed) and 'walls' not in listed['items'][0]
    mcp = ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/crypt', 'campaign_ref': 'campaign/a'}))
    assert 'walls' not in mcp and 'lights' not in mcp
    denied = client.put('/api/v1/universes/coast/maps/crypt/walls', params={'campaign_ref': 'campaign/a'},
                        json={'expected_revision': 2, 'walls': []})
    assert denied.status_code == 403


def foundry_scene_with_walls():
    """Scène v12 2000 x 1000, grille 100 (5 ft), marge 0,25 : décalage 500, 300."""
    def wall(x0, y0, x1, y1, **values):
        return {'c': [x0 + 500, y0 + 300, x1 + 500, y1 + 300], 'move': 20, 'sight': 20, 'light': 20, 'sound': 20,
                'dir': 0, 'door': 0, 'ds': 0, **values}
    return scene(notes=[], walls=[
        wall(0, 0, 1000, 0),                                   # mur
        wall(1000, 0, 2000, 0, sight=0, light=0),             # fenêtre (bloque le passage, pas la vue)
        wall(0, 0, 0, 500, door=1, ds=0),                     # porte fermée
        wall(0, 500, 0, 1000, door=1, ds=1),                  # porte ouverte
        wall(2000, 0, 2000, 500, door=1, ds=2),               # porte verrouillée
        wall(2000, 500, 2000, 1000, door=2),                  # porte secrète
        wall(500, 500, 600, 500, move=0, sight=20),           # bloque la vue seulement : ignoré (v1)
        wall(600, 500, 700, 500, sight=10),                   # mur de terrain : ignoré (v1)
        wall(700, 500, 800, 500, dir=1),                      # mur à sens unique : ignoré (v1)
        wall(800, 500, 800, 500),                             # longueur nulle
        wall(-400, -200, -300, -200),                         # hors de la scène
        {'c': [1, 2]},                                         # illisible
    ], lights=[
        {'x': 2000, 'y': 1100, 'config': {'bright': 20, 'dim': 40, 'color': '#ff9933'}},
        {'x': 1500, 'y': 700, 'config': {'bright': 10, 'dim': 5}, 'hidden': True},
        {'x': 600, 'y': 400, 'config': {'bright': 10, 'dim': 20, 'negative': True}},  # ténèbres : ignorée
        {'x': 10, 'y': 10, 'config': {'bright': 10, 'dim': 20}},                       # hors de la scène
    ])


def test_foundry_import_brings_walls_doors_and_lights_and_reports_the_ignored(http):
    client, token, access, membership, owner = http
    imported = ok(call(client, 'import_foundry_scene', {'universe_id': U, 'map': {
        'id': 'map/dungeon', 'scene': foundry_scene_with_walls(), 'image_base64': b64(png(400, 200))}}))
    walls = imported['walls']
    assert [(w['kind'], w['door'], w['secret']) for w in walls] == [
        ('wall', None, False), ('window', None, False), ('door', 'closed', False), ('door', 'open', False),
        ('door', 'locked', False), ('door', 'closed', True)]
    assert walls[0]['c'] == [0.0, 0.0, 0.5, 0.0] and walls[5]['c'] == [1.0, 0.5, 1.0, 1.0]
    assert len({w['id'] for w in walls}) == 6
    lights = imported['lights']
    # Rayons en pieds (grille 5 ft) ; une lumière cachée dans Foundry est éteinte ; pénombre au moins la lumière vive.
    assert [(l['x'], l['y'], l['bright'], l['dim'], l['color'], l['on']) for l in lights] == [
        (0.75, 0.8, 20.0, 40.0, '#ff9933', True), (0.5, 0.4, 10.0, 10.0, None, False)]
    report = imported['origin']['import_report']
    assert (report['walls'], report['doors'], report['windows'], report['lights']) == (1, 4, 1, 2)
    assert [(row['element'], row['index'], row['reason']) for row in report['ignored']] == [
        ('wall', 6, 'sight_only'), ('wall', 7, 'terrain'), ('wall', 8, 'one_way'), ('wall', 9, 'degenerate'),
        ('wall', 10, 'outside'), ('wall', 11, 'unreadable'), ('light', 2, 'darkness'), ('light', 3, 'outside')]
    # Le rapport est réservé au créateur et au MJ, comme le reste de l'origine.
    assert report == access.get_map(owner, U, 'map/dungeon')['origin']['import_report']


def test_foundry_units_in_metres_and_legacy_lights():
    metres = foundry_walls(scene(grid={'type': 1, 'size': 100, 'distance': 1.5, 'units': 'm'}, walls=[], lights=[
        {'x': 1500, 'y': 800, 'config': {'bright': 6, 'dim': 12}}]))
    assert [(l['bright'], l['dim']) for l in metres['lights']] == [(20.0, 40.0)]
    legacy = foundry_walls(scene(grid=100, gridDistance=5, walls=[{'c': [500, 300, 600, 300], 'move': 1, 'sense': 1}],
                                 lights=[{'x': 600, 'y': 400, 'bright': 15, 'dim': 30, 'tintColor': '#00ff00'}]))
    assert [w['kind'] for w in legacy['walls']] == ['wall']
    assert [(l['bright'], l['dim'], l['color']) for l in legacy['lights']] == [(15.0, 30.0, '#00ff00')]


def uvtt(**changes):
    """Fichier Universal VTT (.dd2vtt de Dungeondraft) : carte de 20 x 10 cases à 50 px, image intégrée."""
    value = {'format': 0.3, 'resolution': {'map_origin': {'x': 0, 'y': 0}, 'map_size': {'x': 20, 'y': 10}, 'pixels_per_grid': 50},
             'line_of_sight': [[{'x': 0, 'y': 0}, {'x': 10, 'y': 0}, {'x': 10, 'y': 5}]],
             'objects_line_of_sight': [[{'x': 15, 'y': 2}, {'x': 15, 'y': 4}]],
             'portals': [{'position': {'x': 10, 'y': 7}, 'bounds': [{'x': 10, 'y': 6}, {'x': 10, 'y': 8}], 'rotation': 0,
                          'closed': True, 'freestanding': False},
                         {'position': {'x': 5, 'y': 10}, 'bounds': [{'x': 4, 'y': 10}, {'x': 6, 'y': 10}], 'closed': False},
                         {'position': {'x': 1, 'y': 1}, 'bounds': [{'x': 1, 'y': 1}]}],
             'lights': [{'position': {'x': 5, 'y': 2.5}, 'range': 8, 'intensity': 1, 'color': 'ffeccd8b', 'shadows': True},
                        {'position': {'x': 30, 'y': 2}, 'range': 4, 'color': 'ffffffff'}],
             'environment': {'baked_lighting': True}, 'image': b64(png(1000, 500))}
    value.update(changes)
    return value


def test_universal_vtt_import_brings_image_walls_doors_and_lights(http):
    client, token, access, membership, owner = http
    imported = client.post('/api/v1/universes/coast/maps/uvtt', json={
        'id': 'map/keep', 'name': {'en': 'Keep', 'fr': 'Donjon'}, 'uvtt': uvtt()})
    assert imported.status_code == 201, imported.text
    view = imported.json()
    assert (view['source'], view['width'], view['height'], view['mime']) == ('uvtt', 1000, 500, 'image/png')
    walls = view['walls']
    assert [(w['kind'], w['c'], w['door']) for w in walls] == [
        ('wall', [0.0, 0.0, 0.5, 0.0], None), ('wall', [0.5, 0.0, 0.5, 0.5], None), ('wall', [0.75, 0.2, 0.75, 0.4], None),
        ('door', [0.5, 0.6, 0.5, 0.8], 'closed'), ('door', [0.2, 1.0, 0.3, 1.0], 'open')]
    # Portée en cases (5 ft) : pénombre sur toute la portée, lumière vive sur la moitié ; couleur ARGB ramenée à #rrggbb.
    assert view['lights'] == [{'id': 'l-1', 'x': 0.25, 'y': 0.25, 'bright': 20.0, 'dim': 40.0, 'color': '#eccd8b', 'on': True}]
    origin = view['origin']
    assert origin['tool'] == 'universal-vtt' and origin['grid'] == {'pixels_per_grid': 50, 'cells': [20, 10]}
    assert [(row['element'], row['index'], row['reason']) for row in origin['import_report']['ignored']] == [
        ('portal', 2, 'unreadable'), ('light', 1, 'outside')]
    assert client.get(view['image_url']).status_code == 200
    # Même import par MCP (IA du créateur), avec une image fournie à part quand le fichier n'en contient pas.
    mcp = ok(call(client, 'import_universal_vtt', {'universe_id': U, 'map': {
        'id': 'map/keep-2', 'name': {'en': 'Keep 2'}, 'uvtt': uvtt(image=None), 'image_base64': b64(png(400, 200))}}))
    assert mcp['source'] == 'uvtt' and len(mcp['walls']) == 5


@pytest.mark.parametrize('changes, path', [
    ({'resolution': {'map_size': {'x': 0, 'y': 10}}}, 'uvtt.resolution.map_size.x'),
    ({'image': None}, 'image_base64'),
    ({'line_of_sight': 'nope'}, 'uvtt.line_of_sight'),
])
def test_universal_vtt_errors_are_usable(http, changes, path):
    client, token, access, membership, owner = http
    failed = error(call(client, 'import_universal_vtt', {'universe_id': U, 'map': {
        'id': 'map/broken', 'name': {'en': 'Broken'}, 'uvtt': uvtt(**changes)}}))
    assert failed['code'] in ('map_image_invalid', 'validation_error') and failed['details'][0]['path'] == path
    assert error(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/broken'}))['code'] == 'not_found'


def test_uvtt_reader_keeps_at_most_the_wall_limit():
    from rpg_codex.domain import maps
    many = [[{'x': index % 20, 'y': 0}, {'x': index % 20, 'y': 1}] for index in range(maps.MAX_WALLS + 3)]
    read = uvtt_walls(uvtt(line_of_sight=many, objects_line_of_sight=[], portals=[], lights=[]))
    assert len(read['walls']) == maps.MAX_WALLS
    assert read['report']['ignored'][-1]['reason'] == 'limit' and read['report']['ignored_total'] == 3


def test_undo_and_pending_cover_walls(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/crypt', 'name': {'en': 'Crypt'},
                                                             'image_base64': b64(png())}, 'conversation_id': 'conv-walls'}))
    ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'conversation_id': 'conv-walls',
                                      'update': {'expected_revision': 1, 'walls': WALLS[:2]}}))
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-walls', 'count': 1}}))
    assert access.get_map(owner, U, 'map/crypt')['walls'] == []
    # Murs dessinés à la main dans le Studio : la modification de l'IA attend le créateur (avant / après).
    drawn = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 3, 'walls': WALLS[:1]})
    assert drawn.status_code == 200, drawn.text
    held = ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'conversation_id': 'conv-walls',
                                             'update': {'expected_revision': 4, 'walls': []}}))
    assert held['pending_change']['status'] == 'pending' and len(access.get_map(owner, U, 'map/crypt')['walls']) == 1
    change = client.get('/api/v1/universes/coast/pending-changes').json()['items'][0]
    assert len(change['before']['walls']) == 1 and change['after']['walls'] == []
    slug = change['id'].split('/')[1]
    assert client.post(f'/api/v1/universes/coast/pending-changes/{slug}/decision', json={'decision': 'accept'}).status_code == 200
    assert access.get_map(owner, U, 'map/crypt')['walls'] == []


def test_migration_15_adds_walls_and_lights_to_existing_maps(engine):
    assert migrate(engine, target_version=14) == 14
    with engine.begin() as connection:
        # Installation existante : sa table des cartes n'a pas encore les colonnes (une base neuve les a dès la migration 13).
        for column in ('walls', 'lights', 'difficult_terrain', 'elevation_zones', 'wall_height'):  # migrations 19 et 20
            connection.exec_driver_sql(f'ALTER TABLE codex_map DROP COLUMN {column}')
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                   "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{\"en\": \"Old\"}', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_entity (id, universe_id, type, name, visibility, data, field_visibility, "
                                   "tags, sources, revision, created_at, updated_at) VALUES ('location/inn', 'universe/old', "
                                   "'location', '{\"en\": \"Inn\"}', 'gm', '{}', '{}', '[]', '[]', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_map (id, universe_id, name, source, visibility, world, mime, width, height, "
                                   "sha256, image, origin, revision, created_at, updated_at) VALUES ('map/old', 'universe/old', "
                                   "'{\"en\": \"Old\"}', 'png', 'gm', false, 'image/png', 10, 10, 'x', X'00', '{}', 1, "
                                   "'2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_map_place (universe_id, map_id, location_id, x, y) VALUES ('universe/old', 'map/old', 'location/inn', 0.5, 0.5)")
    assert migrate(engine, target_version=15) == 15 and current_version(engine) == 15 and migrate(engine, target_version=15) == 15
    assert {'walls', 'lights'} <= {column['name'] for column in inspect(engine).get_columns('codex_map')}
    assert any("'uvtt'" in value['sqltext'] for value in inspect(engine).get_check_constraints('codex_map'))
    with engine.connect() as connection:
        row = connection.execute(text("SELECT walls, lights FROM codex_map WHERE id = 'map/old'")).one()
        assert [json.loads(value) if isinstance(value, str) else value for value in row] == [[], []]
        assert connection.execute(text("SELECT x FROM codex_map_place WHERE map_id = 'map/old'")).scalar() == 0.5
