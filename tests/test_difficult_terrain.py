"""CDC « Mesure des distances », lot 4 : terrain difficile dessiné sur les cartes (MD-15), enregistré avec les murs,
réservé au créateur, au MJ et aux services ; méthode des diagonales réglée en règle maison par univers (MD-1)."""
import json

import pytest
from sqlalchemy import inspect, text

from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.maps import MapImport, WallsUpdate
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_house_rules import decision, rule, world  # noqa: F401 (fixture)
from tests.test_maps import b64, error, ok, png
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_walls import LIGHTS, WALLS, card

U = 'universe/coast'
MUD = {'id': 'boue', 'c': [0.1, 0.1, 0.4, 0.1, 0.4, 0.3, 0.1, 0.3]}
SCREE = {'id': 'eboulis', 'c': [0.6, 0.6, 0.9, 0.6, 0.75, 0.9]}


def test_difficult_terrain_is_saved_with_the_map(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/crypt', 'name': {'en': 'Crypt'}, 'image_base64': b64(png())}}))
    view = ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'update': {
        'expected_revision': 1, 'walls': WALLS, 'difficult_terrain': [MUD]}}))
    assert view['revision'] == 2 and view['difficult_terrain'] == [{'id': 'boue', 'c': [0.1, 0.1, 0.4, 0.1, 0.4, 0.3, 0.1, 0.3]}]
    # Le Studio n'envoie que le terrain : murs et lumières restent.
    drawn = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 2, 'difficult_terrain': [MUD, SCREE]})
    assert drawn.status_code == 200, drawn.text
    assert [zone['id'] for zone in drawn.json()['difficult_terrain']] == ['boue', 'eboulis'] and len(drawn.json()['walls']) == 4
    assert client.get('/api/v1/universes/coast/maps/crypt').json()['difficult_terrain'] == drawn.json()['difficult_terrain']
    cleared = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': 3, 'walls': []}).json()
    assert cleared['walls'] == [] and len(cleared['difficult_terrain']) == 2
    # Une carte sans terrain dessiné en a une liste vide.
    access.import_map(owner, U, MapImport(id='map/plain', name={'en': 'Plain'}, image_base64=b64(png())))
    assert access.get_map(owner, U, 'map/plain')['difficult_terrain'] == []


@pytest.mark.parametrize('zones, path', [
    ([{'id': 'boue', 'c': [0, 0, 1, 0]}], 'difficult_terrain.0.c'),  # deux points ne font pas un contour
    ([{'id': 'boue', 'c': [0, 0, 1, 0, 1]}], 'difficult_terrain.0.c'),  # coordonnée orpheline
    ([{'id': 'boue', 'c': [0, 0, 0.5, 0.5, 1, 1]}], 'difficult_terrain.0.c'),  # points alignés : aucune surface
    ([{'id': 'boue', 'c': [0, 0, 1.5, 0, 1, 1]}], 'difficult_terrain.0.c.2'),  # hors de l'image
    ([MUD, {**SCREE, 'id': 'boue'}], 'difficult_terrain.1.id'),
])
def test_invalid_difficult_terrain_is_refused_with_a_usable_error(http, zones, path):
    client, token, access, membership, owner = http
    card(access, owner)
    failed = error(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'update': {
        'expected_revision': 1, 'difficult_terrain': zones}}))
    assert failed['code'] == 'validation_error' and failed['details'][0]['path'] in (path, 'update.' + path)
    assert access.get_map(owner, U, 'map/crypt')['difficult_terrain'] == []


def test_difficult_terrain_never_reaches_a_player(http, actors):
    """Tests par rôle : le MJ et le service de table lisent le terrain ; un joueur ne le reçoit jamais du codex (la table
    lui montrera celui des cases que voit son personnage)."""
    client, token, access, membership, owner = http
    card(access, owner)
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=WALLS, lights=LIGHTS,
                                                             difficult_terrain=[MUD]))
    access.grant_service(owner, U, 'service/table', 'campaign/a', ['read'])
    service = actors('service/table', campaigns={'campaign/a': 'gm'})
    assert access.get_map(service, U, 'map/crypt', campaign_ref='campaign/a')['difficult_terrain'] == [MUD]
    reader = player(actors)
    for view in (access.get_map(reader, U, 'map/crypt', campaign_ref='campaign/a'),
                 access.list_maps(reader, U, campaign_ref='campaign/a')['items'][0]):
        assert 'difficult_terrain' not in view and 'boue' not in json.dumps(view)
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    mcp = ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/crypt', 'campaign_ref': 'campaign/a'}))
    assert 'difficult_terrain' not in mcp
    with failure('forbidden'):
        access.set_map_walls(reader, U, 'map/crypt', WallsUpdate(expected_revision=2, difficult_terrain=[]),
                             campaign_ref='campaign/a')


def test_undo_and_pending_cover_difficult_terrain(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/crypt', 'name': {'en': 'Crypt'},
                                                             'image_base64': b64(png())}, 'conversation_id': 'conv-mud'}))
    ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'conversation_id': 'conv-mud',
                                      'update': {'expected_revision': 1, 'difficult_terrain': [MUD]}}))
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-mud', 'count': 1}}))
    assert access.get_map(owner, U, 'map/crypt')['difficult_terrain'] == []
    # Terrain dessiné à la main : la modification de l'IA attend le créateur (avant / après).
    assert client.put('/api/v1/universes/coast/maps/crypt/walls',
                      json={'expected_revision': 3, 'difficult_terrain': [MUD]}).status_code == 200
    held = ok(call(client, 'set_map_walls', {'universe_id': U, 'map_id': 'map/crypt', 'conversation_id': 'conv-mud',
                                             'update': {'expected_revision': 4, 'difficult_terrain': []}}))
    assert held['pending_change']['status'] == 'pending'
    change = client.get('/api/v1/universes/coast/pending-changes').json()['items'][0]
    assert change['before']['difficult_terrain'] == [MUD] and change['after']['difficult_terrain'] == []
    slug = change['id'].split('/')[1]
    assert client.post(f'/api/v1/universes/coast/pending-changes/{slug}/decision', json={'decision': 'accept'}).status_code == 200
    assert access.get_map(owner, U, 'map/crypt')['difficult_terrain'] == []


def test_migration_19_adds_difficult_terrain_to_existing_maps(engine):
    assert migrate(engine, target_version=18) == 18
    with engine.begin() as connection:
        # Installation existante : sa table des cartes n'a pas encore la colonne (une base neuve l'a dès la migration 13).
        connection.exec_driver_sql('ALTER TABLE codex_map DROP COLUMN difficult_terrain')
        connection.exec_driver_sql('ALTER TABLE codex_map DROP COLUMN elevation_zones')  # migration 20, plus récente
        connection.exec_driver_sql('ALTER TABLE codex_map DROP COLUMN wall_height')
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                   "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{\"en\": \"Old\"}', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_entity (id, universe_id, type, name, visibility, data, field_visibility, "
                                   "tags, sources, revision, created_at, updated_at) VALUES ('location/inn', 'universe/old', "
                                   "'location', '{\"en\": \"Inn\"}', 'gm', '{}', '{}', '[]', '[]', 1, '2026-01-01', '2026-01-01')")
        connection.exec_driver_sql("INSERT INTO codex_map (id, universe_id, name, source, visibility, world, mime, width, height, "
                                   "sha256, image, origin, revision, created_at, updated_at, walls, lights) VALUES ('map/old', "
                                   "'universe/old', '{\"en\": \"Old\"}', 'png', 'gm', false, 'image/png', 10, 10, 'x', X'00', "
                                   "'{}', 1, '2026-01-01', '2026-01-01', '[]', '[]')")
        connection.exec_driver_sql("INSERT INTO codex_map_place (universe_id, map_id, location_id, x, y) VALUES ('universe/old', 'map/old', 'location/inn', 0.5, 0.5)")
    assert migrate(engine, target_version=19) == 19 and current_version(engine) == 19 and migrate(engine, target_version=19) == 19
    assert 'difficult_terrain' in {column['name'] for column in inspect(engine).get_columns('codex_map')}
    with engine.connect() as connection:
        value = connection.execute(text("SELECT difficult_terrain FROM codex_map WHERE id = 'map/old'")).scalar()
        assert (json.loads(value) if isinstance(value, str) else value) == []
        assert connection.execute(text("SELECT x FROM codex_map_place WHERE map_id = 'map/old'")).scalar() == 0.5


@pytest.mark.parametrize('target, value', [('parameter/distances-diagonal-method', 'alternate'),
                                           ('parameter/distances-difficult-terrain-multiplier', 3)])
def test_distances_house_rules_per_universe(world, target, value):
    """Méthode des diagonales et coût du terrain difficile réglés par univers (MD-1, MD-16) : cible `parameter/<slug>`,
    transmise telle quelle à rpg-rules, qui contrôle la valeur (paquet 1.8.0)."""
    access, owner = world
    access.propose_house_rule(owner, 'universe/grim', rule('house-rule/distances', target=target, recipe={'value': value}))
    access.decide_house_rule(owner, 'universe/grim', 'house-rule/distances', decision('validate', 1))
    [sent] = access.house_rules_context(owner, 'universe/grim')['house_rules']
    assert (sent['target'], sent['mode'], sent['recipe']) == (target, 'replace', {'value': value})
