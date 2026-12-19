"""CDC « Hauteur et altitude », lot 2 : zones d'altitude (HA-5) et hauteur des murs (HA-7) dessinées avec les murs,
réservées au créateur, au MJ et aux services ; carte sans zone inchangée."""
import json

import pytest
from sqlalchemy import inspect, text

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.maps import MapImport, WallsUpdate
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps import b64, error, ok, png
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_walls import LIGHTS, WALLS, card

U = 'universe/coast'
STAGE = {'id': 'estrade', 'c': [0.1, 0.1, 0.4, 0.1, 0.4, 0.3, 0.1, 0.3], 'height': 2}
CLIFF = {'id': 'falaise', 'c': [0.6, 0.6, 0.9, 0.6, 0.75, 0.9], 'height': 12.5}
PALISADE = {'id': 'palissade', 'kind': 'wall', 'c': [0.2, 0.5, 0.8, 0.5], 'height': 1}


def test_elevation_zones_and_heights_are_saved_with_the_map(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/crypt', 'name': {'en': 'Crypt'}, 'image_base64': b64(png())}}))
    view = ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'update': {
        'expected_revision': 1, 'walls': [*WALLS, PALISADE], 'elevation_zones': [STAGE], 'wall_height': 4}}))
    assert view['revision'] == 2 and view['wall_height'] == 4 and view['elevation_zones'] == [{**STAGE, 'height': 2.0, 'c': [0.1, 0.1, 0.4, 0.1, 0.4, 0.3, 0.1, 0.3]}]
    walls = {wall['id']: wall for wall in view['walls']}
    assert walls['palissade']['height'] == 1 and walls['w-1']['height'] is None
    # Le Studio n'envoie que les zones : murs, lumières et hauteur par défaut restent.
    drawn = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 2, 'elevation_zones': [STAGE, CLIFF]})
    assert drawn.status_code == 200, drawn.text
    assert [zone['id'] for zone in drawn.json()['elevation_zones']] == ['estrade', 'falaise']
    assert len(drawn.json()['walls']) == 5 and drawn.json()['wall_height'] == 4
    assert client.get('/api/v1/universes/coast/maps/crypt').json()['elevation_zones'] == drawn.json()['elevation_zones']
    cleared = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 3, 'walls': []}).json()
    assert cleared['walls'] == [] and len(cleared['elevation_zones']) == 2
    only_height = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 4, 'wall_height': 2.5}).json()
    assert only_height['wall_height'] == 2.5 and len(only_height['elevation_zones']) == 2


def test_a_map_without_elevation_is_unchanged(http):
    client, token, access, membership, owner = http
    access.import_map(owner, U, MapImport(id='map/plain', name={'en': 'Plain'}, image_base64=b64(png())))
    view = access.get_map(owner, U, 'map/plain')
    assert view['elevation_zones'] == [] and view['wall_height'] == 3
    ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/plain', 'update': {'expected_revision': 1, 'walls': WALLS}}))
    after = access.get_map(owner, U, 'map/plain')
    assert after['elevation_zones'] == [] and after['wall_height'] == 3 and all(wall['height'] is None for wall in after['walls'])


@pytest.mark.parametrize('update, path', [
    ({'elevation_zones': [{**STAGE, 'height': 0}]}, 'elevation_zones.0.height'),
    ({'elevation_zones': [{**STAGE, 'height': -2}]}, 'elevation_zones.0.height'),
    ({'elevation_zones': [{**STAGE, 'height': 1000.5}]}, 'elevation_zones.0.height'),
    ({'elevation_zones': [{'id': 'estrade', 'c': [0, 0, 1, 0, 1, 1]}]}, 'elevation_zones.0.height'),  # hauteur obligatoire
    ({'elevation_zones': [{**STAGE, 'c': [0, 0, 1, 0]}]}, 'elevation_zones.0.c'),  # deux points ne font pas un contour
    ({'elevation_zones': [{**STAGE, 'c': [0, 0, 1, 0, 1]}]}, 'elevation_zones.0.c'),  # coordonnée orpheline
    ({'elevation_zones': [{**STAGE, 'c': [0, 0, 0.5, 0.5, 1, 1]}]}, 'elevation_zones.0.c'),  # points alignés : aucune surface
    ({'elevation_zones': [{**STAGE, 'c': [0, 0, 1.5, 0, 1, 1]}]}, 'elevation_zones.0.c.2'),  # hors de l'image
    ({'elevation_zones': [STAGE, {**CLIFF, 'id': 'estrade'}]}, 'elevation_zones.1.id'),
    ({'walls': [{**PALISADE, 'height': 0}]}, 'walls.0.height'),
    ({'walls': [WALLS[0], {**PALISADE, 'height': 1001}]}, 'walls.1.height'),
    ({'walls': [{**PALISADE, 'height': 'haut'}]}, 'walls.0.height'),
    ({'wall_height': 0}, 'wall_height'),
    ({'wall_height': 1001}, 'wall_height'),
])
def test_invalid_elevation_is_refused_with_a_usable_error(http, update, path):
    client, token, access, membership, owner = http
    card(access, owner)
    failed = error(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'update': {'expected_revision': 1, **update}}))
    assert failed['code'] == 'validation_error' and failed['details'][0]['path'] in (path, 'update.' + path)
    view = access.get_map(owner, U, 'map/crypt')
    assert view['elevation_zones'] == [] and view['wall_height'] == 3 and view['walls'] == []


def test_elevation_is_limited_to_500_zones(http):
    client, token, access, membership, owner = http
    card(access, owner)
    zones = [{**STAGE, 'id': f'z-{index}'} for index in range(501)]
    refused = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 1, 'elevation_zones': zones})
    assert refused.status_code == 422
    accepted = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 1, 'elevation_zones': zones[:500]})
    assert accepted.status_code == 200 and len(accepted.json()['elevation_zones']) == 500


def test_elevation_never_reaches_a_player(http, actors):
    """Tests par rôle : le MJ et le service de table lisent zones et hauteurs ; un joueur ne les reçoit jamais."""
    client, token, access, membership, owner = http
    card(access, owner)
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=[*WALLS, PALISADE], lights=LIGHTS,
                                                             elevation_zones=[STAGE], wall_height=4))
    access.grant_service(owner, U, 'service/table', 'campaign/a', ['read'])
    service = actors('service/table', campaigns={'campaign/a': 'gm'})
    seen = access.get_map(service, U, 'map/crypt', campaign_ref='campaign/a')
    assert [zone['id'] for zone in seen['elevation_zones']] == ['estrade'] and seen['wall_height'] == 4
    reader = player(actors)
    for view in (access.get_map(reader, U, 'map/crypt', campaign_ref='campaign/a'),
                 access.list_maps(reader, U, campaign_ref='campaign/a')['items'][0]):
        assert 'elevation_zones' not in view and 'wall_height' not in view and 'walls' not in view
        assert 'estrade' not in json.dumps(view) and 'palissade' not in json.dumps(view)
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    mcp = ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/crypt', 'campaign_ref': 'campaign/a'}))
    assert 'elevation_zones' not in mcp and 'wall_height' not in mcp
    with failure('forbidden'):
        access.set_map_walls(reader, U, 'map/crypt', WallsUpdate(expected_revision=2, elevation_zones=[]), campaign_ref='campaign/a')


def test_undo_and_pending_cover_elevation(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/crypt', 'name': {'en': 'Crypt'},
                                                             'image_base64': b64(png())}, 'conversation_id': 'conv-alt'}))
    ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'conversation_id': 'conv-alt',
                                      'update': {'expected_revision': 1, 'elevation_zones': [STAGE], 'wall_height': 5}}))
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-alt', 'count': 1}}))
    view = access.get_map(owner, U, 'map/crypt')
    assert view['elevation_zones'] == [] and view['wall_height'] == 3
    # Altitudes dessinées à la main : la modification de l'IA attend le créateur (avant / après).
    assert client.put('/api/v1/universes/coast/maps/crypt/walls',
                      json={'expected_revision': 3, 'elevation_zones': [STAGE], 'wall_height': 5}).status_code == 200
    held = ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'conversation_id': 'conv-alt',
                                             'update': {'expected_revision': 4, 'elevation_zones': [], 'wall_height': 3}}))
    assert held['pending_change']['status'] == 'pending'
    change = client.get('/api/v1/universes/coast/pending-changes').json()['items'][0]
    assert [zone['id'] for zone in change['before']['elevation_zones']] == ['estrade'] and change['after']['elevation_zones'] == []
    assert change['before']['wall_height'] == 5 and change['after']['wall_height'] == 3
    slug = change['id'].split('/')[1]
    assert client.post(f'/api/v1/universes/coast/pending-changes/{slug}/decision', json={'decision': 'accept'}).status_code == 200
    view = access.get_map(owner, U, 'map/crypt')
    assert view['elevation_zones'] == [] and view['wall_height'] == 3


def test_migration_20_adds_elevation_to_existing_maps(engine):
    assert migrate(engine, target_version=19) == 19
    with engine.begin() as connection:
        # Installation existante : sa table des cartes n'a pas encore les colonnes (une base neuve les a dès la migration 13).
        connection.exec_driver_sql('ALTER TABLE codex_map DROP COLUMN elevation_zones')
        connection.exec_driver_sql('ALTER TABLE codex_map DROP COLUMN wall_height')
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                   "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{\"en\": \"Old\"}', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_entity (id, universe_id, type, name, visibility, data, field_visibility, "
                                   "tags, sources, revision, created_at, updated_at) VALUES ('location/inn', 'universe/old', "
                                   "'location', '{\"en\": \"Inn\"}', 'gm', '{}', '{}', '[]', '[]', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_map (id, universe_id, name, source, visibility, world, mime, width, height, "
                                   "sha256, image, origin, revision, created_at, updated_at, walls, lights, difficult_terrain) "
                                   "VALUES ('map/old', 'universe/old', '{\"en\": \"Old\"}', 'png', 'gm', false, 'image/png', 10, 10, "
                                   "'x', X'00', '{}', 1, '2026-01-01', '2026-01-01', '[]', '[]', '[]')")
        connection.exec_driver_sql("INSERT INTO codex_map_place (universe_id, map_id, location_id, x, y) VALUES ('universe/old', 'map/old', 'location/inn', 0.5, 0.5)")
    assert migrate(engine, target_version=20) == 20 and current_version(engine) == 20 and migrate(engine, target_version=20) == 20
    assert {'elevation_zones', 'wall_height'} <= {column['name'] for column in inspect(engine).get_columns('codex_map')}
    with engine.connect() as connection:
        zones = connection.execute(text("SELECT elevation_zones FROM codex_map WHERE id = 'map/old'")).scalar()
        assert (json.loads(zones) if isinstance(zones, str) else zones) == []
        assert connection.execute(text("SELECT wall_height FROM codex_map WHERE id = 'map/old'")).scalar() == 3
        assert connection.execute(text("SELECT x FROM codex_map_place WHERE map_id = 'map/old'")).scalar() == 0.5
