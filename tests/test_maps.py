"""CDC « Créer un univers par chat », lot 6 : cartes (PNG, Foundry VTT, génération), lieux placés, droits et projection."""
import base64
import io
import json

import httpx
import pytest
from PIL import Image
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from rpg_codex.core.media import MediaMaps
from rpg_codex.domain.database import current_version, migrate
from rpg_codex.domain.maps import FoundryImport, MapImport, MapPatch, PlacesUpdate, foundry_scene
from rpg_codex.domain.models import MapPlace, UniverseMap
from rpg_codex.domain.repository import DomainError
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'


def png(width=400, height=200, color=(30, 90, 160), kind='PNG'):
    out = io.BytesIO()
    Image.new('RGB', (width, height), color).save(out, format=kind)
    return out.getvalue()


def b64(content):
    return base64.b64encode(content).decode()


def ok(result):
    assert not result.get('isError'), json.dumps(result.get('structuredContent'))
    return result['structuredContent']


def error(result):
    assert result.get('isError'), result
    return result['structuredContent']['error']


def locations(access, owner):
    access.create_entity(owner, visible('trouville', name={'en': 'Trouville', 'fr': 'Trouville'}))
    access.create_entity(owner, visible('lighthouse', name={'en': 'Old Lighthouse', 'fr': 'Vieux Phare'}, visibility='gm'))
    access.create_entity(owner, visible('npc-anna', type='npc', name={'en': 'Anna'}, data={}))


def scene(**changes):
    """Export « Export Data » d'une scène Foundry VTT v12 (2000 x 1000, grille 100, marge 0,25)."""
    value = {'name': 'Côte des Brumes', 'width': 2000, 'height': 1000, 'padding': 0.25,
             'background': {'src': 'worlds/brume/maps/coast.webp', 'offsetX': 0, 'offsetY': 0},
             'grid': {'type': 1, 'size': 100, 'distance': 5, 'units': 'ft'},
             'notes': [{'x': 500 + 1000, 'y': 300 + 500, 'text': 'Trouville', 'entryId': 'abc'},
                       {'x': 500 + 300, 'y': 300 + 900, 'text': 'vieux phare'},
                       {'x': 500 + 1500, 'y': 300 + 100, 'text': 'Crique oubliée'},
                       {'x': 10, 'y': 10, 'text': 'Hors scène'}],
             'tokens': [{'name': 'Goblin'}], 'walls': []}
    value.update(changes)
    return value


def test_png_import_places_locations_and_serves_the_reencoded_image(http):
    client, token, access, membership, owner = http
    locations(access, owner)
    created = ok(call(client, 'import_map', {'universe_id': U, 'map': {
        'id': 'map/coast', 'name': {'en': 'Coast', 'fr': 'Côte'}, 'image_base64': b64(png()), 'filename': 'coast.png',
        'places': [{'location_id': 'location/trouville', 'x': 0.5, 'y': 0.25}, {'location_id': 'location/lighthouse', 'x': 1, 'y': 0}]},
        'conversation_id': 'conv-maps'}))
    assert (created['source'], created['width'], created['height'], created['mime'], created['revision']) == ('png', 400, 200, 'image/png', 1)
    assert [(p['location_id'], p['x'], p['y']) for p in created['places']] == [
        ('location/lighthouse', 1.0, 0.0), ('location/trouville', 0.5, 0.25)]
    assert created['origin'] == {'filename': 'coast.png'} and created['image_url'] == '/api/v1/universes/coast/maps/coast/image'
    image = client.get(created['image_url'])
    assert image.status_code == 200 and image.headers['content-type'] == 'image/png'
    assert image.headers['x-content-type-options'] == 'nosniff' and 'no-store' in image.headers['cache-control']
    assert Image.open(io.BytesIO(image.content)).size == (400, 200)
    provenance = ok(call(client, 'get_provenance', {'universe_id': U, 'resource_id': 'map/coast'}))['provenance']
    assert provenance['created']['origin'] == 'ai' and provenance['created']['conversation_id'] == 'conv-maps'
    # REST et MCP rendent la même vue.
    assert client.get('/api/v1/universes/coast/maps/coast').json() == ok(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/coast'}))

    # Déplacer un lieu (glisser-déposer du Studio) : version par carte, refus si obsolète.
    moved = client.put('/api/v1/universes/coast/maps/coast/places', json={
        'expected_revision': 1, 'places': [{'location_id': 'location/trouville', 'x': 0.6, 'y': 0.3}]})
    assert moved.status_code == 200 and moved.json()['revision'] == 2
    assert {p['location_id']: (p['x'], p['y']) for p in moved.json()['places']}['location/lighthouse'] == (1.0, 0.0)
    stale = error(call(client, 'place_locations', {'universe_id': U, 'map_id': 'map/coast', 'update': {
        'expected_revision': 1, 'places': [{'location_id': 'location/trouville', 'x': 0.1, 'y': 0.1}]}}))
    assert stale['code'] == 'conflict' and stale['details'][0]['issue'] == 'stale_revision'
    removed = client.put('/api/v1/universes/coast/maps/coast/places', json={
        'expected_revision': 2, 'remove': ['location/lighthouse']}).json()
    assert [p['location_id'] for p in removed['places']] == ['location/trouville'] and removed['revision'] == 3
    # Erreurs exploitables : lieu inconnu, mauvais type, coordonnées hors de l'image, image illisible.
    for places, issue in (([{'location_id': 'location/nowhere', 'x': 0.1, 'y': 0.1}], 'unknown_location'),
                          ([{'location_id': 'npc/npc-anna', 'x': 0.1, 'y': 0.1}], 'unknown_location')):
        failed = error(call(client, 'place_locations', {'universe_id': U, 'map_id': 'map/coast',
                                                        'update': {'expected_revision': 3, 'places': places}}))
        assert failed['details'][0]['issue'] == issue
    assert error(call(client, 'place_locations', {'universe_id': U, 'map_id': 'map/coast', 'update': {
        'expected_revision': 3, 'places': [{'location_id': 'location/trouville', 'x': 1.2, 'y': 0}]}}))['code'] == 'validation_error'
    bad = error(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/bad', 'name': {'en': 'Bad'},
                                                                      'image_base64': b64(b'GIF89a' + b'\0' * 64)}}))
    assert bad['code'] == 'map_image_invalid' and bad['details'][0]['path'] == 'image_base64'
    assert error(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/coast', 'name': {'en': 'Again'},
                                                                       'image_base64': b64(png())}}))['code'] == 'conflict'
    # Supprimer un lieu placé le retire de la carte, dont la révision avance.
    access.delete_entity(owner, U, 'location/trouville', 1)
    after = access.get_map(owner, U, 'map/coast')
    assert after['places'] == [] and after['revision'] == 4


def test_world_map_is_unique_and_players_see_only_revealed_places(http, actors):
    client, token, access, membership, owner = http
    locations(access, owner)
    for slug in ('coast', 'region'):
        access.import_map(owner, U, MapImport(id='map/' + slug, name={'en': slug}, image_base64=b64(png()),
                                              places=[{'location_id': 'location/trouville', 'x': 0.5, 'y': 0.5},
                                                      {'location_id': 'location/lighthouse', 'x': 0.2, 'y': 0.2}]))
    access.update_map(owner, U, 'map/coast', MapPatch(expected_revision=1, world=True, visibility='players'))
    region = access.update_map(owner, U, 'map/region', MapPatch(expected_revision=1, world=True))
    assert region['world'] and not access.get_map(owner, U, 'map/coast')['world']
    access.update_map(owner, U, 'map/coast', MapPatch(expected_revision=3, world=True))
    reader = player(actors)
    access.reveal(owner, U, 'location/trouville', 'campaign/a', scope='all_fields')
    maps = access.list_maps(reader, U, campaign_ref='campaign/a', lang='fr')
    assert [m['id'] for m in maps['items']] == ['map/coast']  # la carte « gm » reste cachée
    seen = maps['items'][0]
    assert [p['location_id'] for p in seen['places']] == ['location/trouville'] and 'origin' not in seen
    assert seen['places'][0]['name']['text'] == 'Trouville'
    with failure('not_found'):
        access.get_map(reader, U, 'map/region', campaign_ref='campaign/a')
    with failure('not_found'):
        access.map_image(reader, U, 'map/region', campaign_ref='campaign/a')
    assert access.map_image(reader, U, 'map/coast', campaign_ref='campaign/a')[1] == 'image/png'
    # Un joueur, un membre non invité ou un MJ sans droit d'édition n'écrivent rien.
    with failure('forbidden'):
        access.set_map_places(reader, U, 'map/coast', PlacesUpdate(expected_revision=4), campaign_ref='campaign/a')
    stranger = actors('user/stranger', campaigns={})
    with failure('not_found'):
        access.import_map(stranger, U, MapImport(id='map/mine', name={'en': 'x'}, image_base64=b64(png())))
    with failure('not_found'):
        access.list_maps(stranger, U)
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    with failure('forbidden'):
        access.delete_map(gm, U, 'map/coast', 4, campaign_ref='campaign/a')
    # Un co-créateur (délégation d'édition) enrichit la carte.
    access.revoke_gm(owner, U, 'user/gm')
    access.grant_gm(owner, U, 'user/gm', can_edit=True)
    moved = access.set_map_places(gm, U, 'map/coast', PlacesUpdate(expected_revision=4, places=[
        {'location_id': 'location/lighthouse', 'x': 0.9, 'y': 0.9}]), campaign_ref='campaign/a')
    assert moved['revision'] == 5
    access.delete_map(gm, U, 'map/coast', 5, campaign_ref='campaign/a')
    with failure('not_found'):
        access.get_map(owner, U, 'map/coast')
    with failure('conflict'):  # un id n'est jamais réutilisé
        access.import_map(owner, U, MapImport(id='map/coast', name={'en': 'x'}, image_base64=b64(png())))


def test_foundry_scene_import_places_notes_and_keeps_the_others(http):
    client, token, access, membership, owner = http
    locations(access, owner)
    imported = ok(call(client, 'import_foundry_scene', {'universe_id': U, 'map': {
        'id': 'map/foundry', 'scene': scene(), 'image_base64': b64(png(400, 200, kind='WEBP'))}}))
    assert (imported['source'], imported['mime'], imported['name']['text']) == ('foundry', 'image/webp', 'Côte des Brumes')
    places = {p['location_id']: (p['x'], p['y']) for p in imported['places']}
    # Marge : ceil(2000 * 0,25 / 100) * 100 = 500 et ceil(1000 * 0,25 / 100) * 100 = 300.
    assert places == {'location/trouville': (0.5, 0.5), 'location/lighthouse': (0.15, 0.9)}
    origin = imported['origin']
    assert origin['tool'] == 'foundry-vtt' and origin['grid'] == {'size': 100, 'type': 1, 'distance': 5, 'units': 'ft'}
    assert origin['notes'] == 3 and origin['unplaced_notes'] == [{'label': 'Crique oubliée', 'x': 0.75, 'y': 0.1}]
    assert origin['background'] == 'worlds/brume/maps/coast.webp'
    # Une fois la crique créée et placée, la note n'est plus « à placer ».
    access.create_entity(owner, visible('cove', name={'en': 'Forgotten Cove', 'fr': 'Crique oubliée'}))
    placed = ok(call(client, 'place_locations', {'universe_id': U, 'map_id': 'map/foundry', 'update': {
        'expected_revision': 1, 'places': [{'location_id': 'location/cove', 'x': 0.75, 'y': 0.1}]}}))
    assert placed['origin']['unplaced_notes'] == []
    # Format v10/v11 (grid nombre, gridType) et placement explicite prioritaire sur la note.
    legacy = scene(grid=50, gridType=2, gridDistance=10, padding=0, background=None, img='maps/old.png',
                   notes=[{'x': 1000, 'y': 500, 'text': 'Trouville'}])
    old = access.import_foundry_scene(owner, U, FoundryImport(id='map/legacy', name={'en': 'Legacy'}, scene=legacy,
        image_base64=b64(png(200, 100)), places=[{'location_id': 'location/trouville', 'x': 0.1, 'y': 0.2}]))
    assert [(p['x'], p['y']) for p in old['places']] == [(0.1, 0.2)]
    assert old['origin']['grid']['type'] == 2 and old['origin']['background'] == 'maps/old.png'
    # Image d'une autre proportion, scène invalide : refus clair, rien n'est écrit.
    wrong = error(call(client, 'import_foundry_scene', {'universe_id': U, 'map': {
        'id': 'map/wrong', 'scene': scene(), 'image_base64': b64(png(300, 300))}}))
    assert wrong['code'] == 'map_image_invalid' and wrong['details'][0]['issue'] == 'aspect_ratio'
    for broken, path in ((scene(width=0), 'scene.width'), (scene(padding=0.9), 'scene.padding'),
                         (scene(notes=[{'x': 'a', 'y': 1}]), 'scene.notes.0.x')):
        failed = error(call(client, 'import_foundry_scene', {'universe_id': U, 'map': {
            'id': 'map/broken', 'scene': broken, 'image_base64': b64(png(400, 200))}}))
        assert failed['code'] == 'map_image_invalid' and failed['details'][0]['path'] == path
    assert error(call(client, 'get_map', {'universe_id': U, 'map_id': 'map/broken'}))['code'] == 'not_found'
    # REST : même import par le Studio.
    response = client.post('/api/v1/universes/coast/maps/foundry', json={
        'id': 'map/studio', 'scene': scene(), 'image_base64': b64(png(400, 200))})
    assert response.status_code == 201 and response.json()['source'] == 'foundry'


class FakeMedia:
    def __init__(self):
        self.calls, self.styles = [], []
        self.pending = False

    def generate_map(self, owner_sub, universe_id, prompt, *, width, height, lang='en', style_id='style/world-map'):
        self.calls.append((owner_sub, universe_id, prompt, width, height))
        self.styles.append(style_id)
        if self.pending:
            raise DomainError('map_generation_pending')
        return {'content': png(width, height), 'mime': 'image/png', 'asset_ref': 'media:asset/' + '1' * 8 + '-1111-1111-1111-' + '1' * 12,
                'job_ref': 'media:job/' + '2' * 8 + '-2222-2222-2222-' + '2' * 12, 'provider': 'openrouter', 'model': 'free'}


def test_generated_map_comes_from_media_for_the_member(http, actors):
    client, token, access, membership, owner = http
    locations(access, owner)
    access.media = FakeMedia()
    generated = ok(call(client, 'generate_map', {'universe_id': U, 'map': {
        'id': 'map/world', 'name': {'fr': 'Le monde'}, 'prompt': 'Archipel brumeux, trois îles', 'width': 512, 'height': 256,
        'world': True, 'places': [{'location_id': 'location/trouville', 'x': 0.3, 'y': 0.6}]}, 'conversation_id': 'conv-gen'}))
    assert access.media.calls == [('user/owner', U, 'Archipel brumeux, trois îles', 512, 256)]
    assert (generated['source'], generated['width'], generated['world']) == ('generated', 512, True)
    assert generated['origin']['asset_ref'].startswith('media:asset/') and generated['origin']['prompt'].startswith('Archipel')
    access.media.pending = True
    assert error(call(client, 'generate_map', {'universe_id': U, 'map': {
        'id': 'map/later', 'name': {'en': 'Later'}, 'prompt': 'x'}}))['code'] == 'map_generation_pending'
    assert error(call(client, 'generate_map', {'universe_id': U, 'map': {
        'id': 'map/world', 'name': {'en': 'Again'}, 'prompt': 'x'}}))['code'] == 'conflict'
    service = actors('service/gm-agents', campaigns={'campaign/a': 'gm'})
    access.grant_service(owner, U, 'service/gm-agents', 'campaign/a', ['read', 'write'])
    with failure('forbidden'):
        from rpg_codex.domain.maps import MapGenerate
        access.generate_map(service, U, MapGenerate(id='map/svc', name={'en': 'x'}, prompt='x'), campaign_ref='campaign/a')
    # Sans rpg-media configuré, la génération est indisponible ; l'import reste possible.
    from rpg_codex.core.media import UnavailableMedia
    access.media = UnavailableMedia()
    assert error(call(client, 'generate_map', {'universe_id': U, 'map': {
        'id': 'map/none', 'name': {'en': 'None'}, 'prompt': 'x'}}))['code'] == 'service_unavailable'


def test_media_client_polls_the_delegated_job_then_fetches_the_image():
    job, asset = '3f0d7c32-0d36-4a71-8f6a-6a1b6d2f8b10', '9b2f7e1c-4c4d-4f7e-9a38-05b6d6c2f111'
    seen, state = [], {'polls': 0}

    def handler(request):
        seen.append((request.method, request.url.path, request.headers['authorization'], json.loads(request.content)))
        if request.url.path == '/api/v1/universe-maps/jobs':
            return httpx.Response(202, json={'id': 'job/' + job, 'status': 'queued', 'asset_ids': []})
        if request.url.path.endswith('/status'):
            state['polls'] += 1
            done = state['polls'] > 1
            return httpx.Response(200, json={'id': 'job/' + job, 'status': 'done' if done else 'running',
                                             'asset_ids': ['asset/' + asset] if done else [], 'provider': 'p', 'model': 'm'})
        if request.url.path == f'/api/v1/universe-maps/jobs/{job}/assets/{asset}/file':
            return httpx.Response(200, content=png(64, 32), headers={'content-type': 'image/png'})
        return httpx.Response(404)
    client = MediaMaps('https://media.example', lambda: 'service-token', transport=httpx.MockTransport(handler), sleep=lambda _: None)
    result = client.generate_map('user/owner', U, 'Côte', width=512, height=256, lang='fr', style_id='style/region-map')
    assert result['asset_ref'] == 'media:asset/' + asset and result['mime'] == 'image/png'
    assert seen[0][3] == {'owner_sub': 'user/owner', 'universe_ref': 'codex:' + U, 'style_id': 'style/region-map',
                          'image': {'type': 'map', 'prompt': 'Côte', 'width': 512, 'height': 256, 'lang': 'fr'}}
    assert all(row[2] == 'Bearer service-token' for row in seen)
    # Délai dépassé : `map_generation_pending` ; identifiant rpg-media non canonique : refusé.
    clock = iter(range(0, 1000, 10))
    slow = MediaMaps('https://media.example', lambda: 't', sleep=lambda _: None, clock=lambda: next(clock), wait_seconds=25,
                     transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'id': 'job/' + job, 'status': 'queued'})))
    with failure('map_generation_pending'):
        slow.generate_map('user/owner', U, 'x', width=256, height=256)
    odd = MediaMaps('https://media.example', lambda: 't', sleep=lambda _: None, transport=httpx.MockTransport(
        lambda request: httpx.Response(202, json={'id': 'job/../../admin', 'status': 'done', 'asset_ids': []})))
    with failure('service_unavailable'):
        odd.generate_map('user/owner', U, 'x', width=256, height=256)
    with pytest.raises(ValueError):
        MediaMaps('http://media.example', lambda: 't')


def test_foundry_reader_bounds():
    assert foundry_scene({'width': 100, 'height': 100})['notes'] == []
    with pytest.raises(DomainError):
        foundry_scene({'width': 100, 'height': 100, 'notes': [{}] * 501})


def test_migration_13_adds_maps_and_the_declared_system(engine):
    assert migrate(engine, target_version=12) == 12
    with engine.begin() as connection:
        # Installation existante : sa table univers n'a pas encore la colonne.
        if connection.dialect.name == 'sqlite':
            connection.exec_driver_sql('ALTER TABLE codex_universe DROP COLUMN rules_system')
        else:
            connection.exec_driver_sql('ALTER TABLE codex_universe DROP COLUMN IF EXISTS rules_system')
        connection.exec_driver_sql("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                   "VALUES ('universe/old', 'user/owner', 'dnd5e-srd-5.2.1', '{\"en\": \"Old\"}', 1, '2026-01-01', '2026-01-01')")
    assert migrate(engine) == 24 and current_version(engine) == 24 and migrate(engine) == 24
    assert 'rules_system' in {column['name'] for column in inspect(engine).get_columns('codex_universe')}
    assert {'codex_map', 'codex_map_place'} <= set(inspect(engine).get_table_names())
    for table in ('codex_pending_change', 'codex_write_journal'):  # les cartes entrent dans l'avant / après et l'annulation
        assert any("'map'" in value['sqltext'] for value in inspect(engine).get_check_constraints(table))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT edition_id, rules_system FROM codex_universe WHERE id = 'universe/old'")).one() == ('dnd5e-srd-5.2.1', None)


def test_player_map_follows_the_campaign_version(http, actors):
    """Révélations et visibilité lues dans la version de la campagne, comme pour les entités."""
    client, token, access, membership, owner = http
    locations(access, owner)
    access.import_map(owner, U, MapImport(id='map/coast', name={'en': 'Coast'}, image_base64=b64(png()), visibility='players',
                                          places=[{'location_id': 'location/trouville', 'x': 0.5, 'y': 0.5},
                                                  {'location_id': 'location/lighthouse', 'x': 0.2, 'y': 0.2}]))
    access.reveal(owner, U, 'location/trouville', 'campaign/a', scope='all_fields')
    access.link_campaign(owner, U, 'campaign/a', version_from='base')
    # Dans la version : le phare devient visible et est révélé après coup, Trouville redevient réservée au MJ.
    from rpg_codex.domain.schemas import EntityPatch
    for slug, visibility in (('lighthouse', 'players'), ('trouville', 'gm')):
        revision = access.get_entity(owner, U, 'location/' + slug, campaign_ref='campaign/a')['revision']
        access.update_entity(owner, U, 'location/' + slug, EntityPatch(expected_revision=revision, visibility=visibility),
                             campaign_ref='campaign/a')
    access.reveal(owner, U, 'location/lighthouse', 'campaign/a', scope='all_fields')
    seen = access.get_map(player(actors), U, 'map/coast', campaign_ref='campaign/a', lang='fr')
    assert [p['location_id'] for p in seen['places']] == ['location/lighthouse']


def test_undo_reverts_map_writes_of_the_conversation(http):
    client, token, access, membership, owner = http
    locations(access, owner)
    conv = {'conversation_id': 'conv-undo'}
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/coast', 'name': {'en': 'Coast'}, 'image_base64': b64(png()),
        'places': [{'location_id': 'location/trouville', 'x': 0.5, 'y': 0.5}]}, **conv}))
    ok(call(client, 'place_locations', {'universe_id': U, 'map_id': 'map/coast', 'update': {'expected_revision': 1,
        'places': [{'location_id': 'location/trouville', 'x': 0.1, 'y': 0.9}, {'location_id': 'location/lighthouse', 'x': 0.3, 'y': 0.3}]}, **conv}))
    ok(call(client, 'update_map', {'universe_id': U, 'map_id': 'map/coast', 'patch': {'expected_revision': 2, 'world': True,
                                                                                       'name': {'en': 'Renamed'}}, **conv}))
    writes = ok(call(client, 'list_conversation_writes', {'universe_id': U, 'conversation_id': 'conv-undo'}))
    assert [w['writes'][0]['resource_kind'] for w in writes['items'][0]['groups']] == ['map', 'map', 'map']
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-undo', 'count': 2}}))
    back = access.get_map(owner, U, 'map/coast')
    assert back['name']['text'] == 'Coast' and not back['world']
    assert [(p['location_id'], p['x'], p['y']) for p in back['places']] == [('location/trouville', 0.5, 0.5)]
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-undo'}}))
    with failure('not_found'):
        access.get_map(owner, U, 'map/coast')
    # Une suppression annulée recrée la carte, son image et ses lieux.
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/region', 'name': {'en': 'Region'}, 'image_base64': b64(png()),
        'places': [{'location_id': 'location/lighthouse', 'x': 0.4, 'y': 0.6}]}}))
    ok(call(client, 'delete_map', {'universe_id': U, 'map_id': 'map/region', 'expected_revision': 1, **conv}))
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-undo'}}))
    restored = access.get_map(owner, U, 'map/region')
    assert [(p['location_id'], p['x'], p['y']) for p in restored['places']] == [('location/lighthouse', 0.4, 0.6)]
    assert client.get(restored['image_url']).status_code == 200


def test_ai_map_change_after_a_hand_placement_waits_for_the_creator(http):
    client, token, access, membership, owner = http
    locations(access, owner)
    ok(call(client, 'import_map', {'universe_id': U, 'map': {'id': 'map/coast', 'name': {'en': 'Coast'}, 'image_base64': b64(png()),
        'places': [{'location_id': 'location/trouville', 'x': 0.5, 'y': 0.5}]}, 'conversation_id': 'conv-hold'}))
    # Lieu déplacé à la main dans le Studio : la carte est « corrigée à la main ».
    moved = client.put('/api/v1/universes/coast/maps/coast/places', json={'expected_revision': 1, 'places': [
        {'location_id': 'location/trouville', 'x': 0.7, 'y': 0.2}]})
    assert moved.status_code == 200, moved.text
    held = ok(call(client, 'place_locations', {'universe_id': U, 'map_id': 'map/coast', 'update': {'expected_revision': 2,
        'places': [{'location_id': 'location/trouville', 'x': 0.1, 'y': 0.1}]}, 'conversation_id': 'conv-hold'}))
    assert held['pending_change']['status'] == 'pending' and held['revision'] == 2
    assert [(p['x'], p['y']) for p in access.get_map(owner, U, 'map/coast')['places']] == [(0.7, 0.2)]
    change = client.get('/api/v1/universes/coast/pending-changes').json()['items'][0]
    assert change['type'] == 'map' and change['before']['places'][0]['x'] == 0.7 and change['after']['places'][0]['x'] == 0.1
    slug = change['id'].split('/')[1]
    assert client.post(f'/api/v1/universes/coast/pending-changes/{slug}/decision', json={'decision': 'accept'}).status_code == 200
    assert [(p['x'], p['y']) for p in access.get_map(owner, U, 'map/coast')['places']] == [(0.1, 0.1)]
    # Suppression par l'IA d'une carte corrigée à la main : en attente aussi.
    client.patch('/api/v1/universes/coast/maps/coast', json={'expected_revision': 3, 'name': {'en': 'Mine'}})
    held = ok(call(client, 'delete_map', {'universe_id': U, 'map_id': 'map/coast', 'expected_revision': 4}))
    assert held['pending_change']['status'] == 'pending' and access.get_map(owner, U, 'map/coast')['revision'] == 4


def test_dashboard_reports_missing_maps_and_unmapped_locations(http):
    """UC-14 (« Trouville n'a ni PNJ, ni guilde, ni carte ») : sans carte, un manque pour l'univers ; avec une carte,
    un manque par lieu placé sur aucune carte. Le même dans le chat (MCP) et dans le Studio (REST)."""
    client, token, access, membership, owner = http
    locations(access, owner)
    codes = lambda board, entity_id: [g['code'] for g in board['gaps'] if g['entity_id'] == entity_id]
    board = client.get('/api/v1/universes/coast/dashboard').json()
    assert 'universe.no_map' in codes(board, U) and codes(board, 'location/trouville').count('location.no_map') == 0
    assert board['rules']['gaps']['codes']['location.no_map']['fr'] == '<élément> n’est placé sur aucune carte.'
    ok(call(client, 'import_map', {'universe_id': U, 'map': {
        'id': 'map/coast', 'name': {'en': 'Coast', 'fr': 'Côte'}, 'image_base64': b64(png()),
        'places': [{'location_id': 'location/trouville', 'x': 0.5, 'y': 0.5}]}}))
    board = client.get('/api/v1/universes/coast/dashboard').json()
    assert 'universe.no_map' not in codes(board, U)
    assert 'location.no_map' not in codes(board, 'location/trouville')
    assert 'location.no_map' in codes(board, 'location/lighthouse')
    assert ok(call(client, 'get_universe_dashboard', {'universe_id': U}))['fingerprint'] == board['fingerprint']
