"""CDC « Décors et cartes de combat en 3D », lot 3 (DC-16) : carte 2D de secours enregistrée par la préparation (scope
``codex:prepare``), remplacée plus tard par le paquet 3D de même id."""
import pytest
from sqlmodel import Session, select

from rpg_codex.core.media import asset_uuid
from rpg_codex.domain.maps import MapImport
from rpg_codex.domain.models import UniverseMap
from rpg_codex.domain.repository import DomainError
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401 (fixtures)
from tests.test_maps import b64, ok, png
from tests.test_maps3d import package
from tests.test_mcp import call
from tests.test_preparation import preparer, world
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'
REF = 'media:asset/' + '3' * 8 + '-3333-3333-3333-' + '3' * 12
OTHER = 'media:asset/' + '4' * 8 + '-4444-4444-4444-' + '4' * 12


class FakeFiles:
    """Lecture des fichiers de rpg-media (PreparedMedia.file) : l'asset d'un autre univers est refusé."""
    def __init__(self):
        self.assets = {REF: ('universe/coast', png(), 'image/png'), OTHER: ('universe/island', png(), 'image/png')}
        self.calls = []

    def file(self, ref, universe_id):
        self.calls.append((ref, universe_id))
        asset_uuid(ref)
        owner, content, mime = self.assets.get(ref, (None, None, None))
        if owner != universe_id:
            raise DomainError('not_found')
        return content, mime


@pytest.fixture
def prepared(setup, actors):
    access, _, owner = setup
    world(access, owner)  # scène `scene/dock` au lieu `location/port`, placé sur aucune carte
    access.music_media = FakeFiles()
    return access, owner, preparer(actors)


def stored(access):
    with Session(access.repository.engine) as session:
        return {card.id: card for card in session.exec(select(UniverseMap))}


def test_the_preparation_stores_a_2d_fallback_map_for_a_location_without_map(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    access, owner, agent = prepared
    made = access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF))
    assert made['status'] == 'stored' and made['map']['id'] == 'map/port'
    view = access.get_map(owner, U, 'map/port')
    assert (view['way'], view['level'], view['visibility'], view['source']) == ('2d', 'place', 'gm', 'generated')
    assert view['origin']['fallback'] is True and view['origin']['asset_ref'] == REF
    assert [(p['location_id'], p['x'], p['y']) for p in view['places']] == [('location/port', 0.5, 0.5)]
    assert stored(access)['map/port'].author is None
    assert access.media.__class__.__name__ == 'UnavailableMedia'  # la lecture passe par le client de médias préparés
    tasks = {i['target_id']: i for i in access.universe_tasks(owner, U)['items'] if i['kind'] == 'map_3d'}
    assert tasks['map/port']['state'] == 'todo' and 'location/port' not in tasks  # le lieu est désormais placé


def test_only_the_preparation_scope_stores_a_fallback_map(prepared, actors):
    from rpg_codex.domain.maps3d import FallbackMap
    access, owner, _ = prepared
    value = FallbackMap(asset_ref=REF)
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    for who in (owner, gm, player(actors), actors('service/table', scopes=['codex:read', 'codex:write'], campaigns={}),
                actors('service/media', scopes=['codex:read'], campaigns={})):
        with failure('forbidden'):
            access.store_fallback_map(who, U, 'location/port', value)
    assert 'map/port' not in stored(access)


def test_replaying_or_covering_an_existing_map_changes_nothing(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    access, owner, agent = prepared
    value = FallbackMap(asset_ref=REF)
    assert access.store_fallback_map(agent, U, 'location/port', value)['status'] == 'stored'
    before = access.get_map(owner, U, 'map/port')
    again = access.store_fallback_map(agent, U, 'location/port', value)
    assert again == {'status': 'skipped', 'reason': 'location_has_map'}  # le lieu est déjà placé : rejouer est sans effet
    assert access.get_map(owner, U, 'map/port') == before


def test_a_location_already_on_a_map_and_a_taken_id_are_skipped_without_write(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    access, owner, agent = prepared
    access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Hall'}, image_base64=b64(png()),
                                          places=[{'location_id': 'location/port', 'x': 0.2, 'y': 0.2}]))
    assert access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF)) == {
        'status': 'skipped', 'reason': 'location_has_map'}
    assert set(stored(access)) == {'map/salle'} and access.music_media.calls == []  # même pas de lecture de l'image
    access.delete_map(owner, U, 'map/salle', access.get_map(owner, U, 'map/salle')['revision'])
    access.import_map(owner, U, MapImport(id='map/port', name={'en': 'Port'}, image_base64=b64(png())))  # id pris, lieu libre
    assert access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF)) == {
        'status': 'skipped', 'reason': 'map_exists'}
    assert set(stored(access)) == {'map/port'} and stored(access)['map/port'].source == 'png'


def test_an_image_of_another_universe_or_an_unknown_location_is_refused(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    access, _, agent = prepared
    with failure('not_found'):
        access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=OTHER))
    with failure('not_found'):
        access.store_fallback_map(agent, U, 'location/nowhere', FallbackMap(asset_ref=REF))
    with failure('not_found'):
        access.store_fallback_map(agent, U, 'npc/mara', FallbackMap(asset_ref=REF))
    assert stored(access) == {}


def test_a_3d_package_of_the_same_id_replaces_the_fallback_and_the_task_is_ready(prepared):
    from rpg_codex.domain.maps3d import FallbackMap, Map3DImport
    access, owner, agent = prepared
    fallback = access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF))['map']
    data = package(expected_revision=fallback['revision'])
    data['package_base64'] = _with_id(data['package_base64'], 'map/port')
    replaced = access.import_map_3d(owner, U, Map3DImport(**data))
    assert (replaced['id'], replaced['way'], replaced['version']) == ('map/port', '3d', 2)
    assert [p['location_id'] for p in replaced['places']] == ['location/port']  # le lieu placé est gardé
    tasks = {i['target_id']: i for i in access.universe_tasks(owner, U)['items'] if i['kind'] == 'map_3d'}
    assert tasks['map/port']['state'] == 'ready'


def _with_id(encoded, map_id):
    import base64, io, json, zipfile
    from tests.test_maps3d import pack
    files = {}
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as archive:
        for name in archive.namelist():
            files[name] = archive.read(name)
    return base64.b64encode(pack(files, lambda manifest, _: manifest['map'].update(id=map_id))).decode()


def test_rest_and_mcp_store_the_fallback_map_for_the_preparation_only(http, actors):
    client, token, access, _, owner = http
    from tests.test_access import visible
    access.create_entity(owner, visible('crypt'))
    access.music_media = FakeFiles()
    url = '/api/v1/universes/coast/fallback-maps/crypt'
    client.headers['Authorization'] = 'Bearer ' + token('user/owner')
    assert client.put(url, json={'asset_ref': REF}).status_code == 403
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents', scopes=['codex:prepare'], campaigns={})
    done = client.put(url, json={'asset_ref': REF, 'name': {'en': 'Crypt'}})
    assert done.status_code == 200 and done.json()['status'] == 'stored' and done.json()['map']['name']['text'] == 'Crypt'
    assert client.put(url, json={'asset_ref': REF}).json() == {'status': 'skipped', 'reason': 'location_has_map'}
    access.create_entity(owner, visible('cellar'))
    mcp = ok(call(client, 'store_fallback_map', {'universe_id': U, 'location_id': 'location/cellar', 'map': {'asset_ref': REF}}))
    assert mcp['status'] == 'stored' and mcp['map']['id'] == 'map/cellar'
    assert client.put(url, json={'asset_ref': 'media:asset/nope'}).status_code == 422
    client.headers['Authorization'] = 'Bearer ' + token('user/owner')
    view = client.get('/api/v1/universes/coast/maps/cellar').json()
    assert view['origin']['fallback'] is True


def test_the_material_tells_whether_the_scene_location_is_already_on_a_map(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    access, owner, agent = prepared
    assert access.preparation_material(agent, U, 'scene/dock')['location_map'] is None
    access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF))
    assert access.preparation_material(agent, U, 'scene/dock')['location_map'] == 'map/port'


def test_a_location_only_on_the_world_map_still_gets_a_fallback_and_a_task(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    access, owner, agent = prepared
    access.import_map(owner, U, MapImport(id='map/world', name={'en': 'World'}, image_base64=b64(png()), world=True,
                                          places=[{'location_id': 'location/port', 'x': 0.2, 'y': 0.2}]))
    assert access.preparation_material(agent, U, 'scene/dock')['location_map'] is None  # carte du monde : pas une carte de combat
    tasks = access.universe_tasks(owner, U, kind='map_3d')['items']
    assert any(t['target_id'] == 'location/port' and t['target_type'] == 'location' for t in tasks)
    assert access.store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF))['status'] == 'stored'
    assert access.preparation_material(agent, U, 'scene/dock')['location_map'] == 'map/port'


def test_the_fallback_map_is_signed_as_written_by_the_ai(prepared):
    from rpg_codex.domain.maps3d import FallbackMap
    from rpg_codex.domain.models import Provenance
    access, owner, agent = prepared
    access.as_author('ai').store_fallback_map(agent, U, 'location/port', FallbackMap(asset_ref=REF))
    with Session(access.repository.engine) as session:
        row = session.get(Provenance, {'universe_id': U, 'resource_id': 'map/port'})
    assert row is not None and row.created_origin == 'ai'


def test_a_map_named_fallback_still_sets_its_places(http):
    client, token, access, _, owner = http
    access.import_map(owner, U, MapImport(id='map/fallback', name={'en': 'Fallback'}, image_base64=b64(png())))
    client.headers['Authorization'] = 'Bearer ' + token('user/owner')
    revision = access.get_map(owner, U, 'map/fallback')['revision']
    done = client.put('/api/v1/universes/coast/maps/fallback/places', json={'places': [], 'expected_revision': revision})
    assert done.status_code != 422, done.text
