"""CDC « Décors et cartes de combat en 3D », lot 3 (DC-14, DC-15, DC-17) : cartes à construire dans la liste de tâches,
manques relevés à la réception dans le bilan, prise d'effet d'une carte reçue à la séance suivante (option B : la version
est épinglée à chaque ``POST /universes/{slug}/campaigns``, rappelé par le hub à chaque préparation de partie)."""
import pytest

from rpg_codex.domain.maps import MapImport
from rpg_codex.domain.maps3d import Map3DImport
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401 (fixtures)
from tests.test_maps import b64, ok, png
from tests.test_maps3d import add, codes, off_grid_door, package, remove
from tests.test_mcp import call
from tests.test_preparation import world
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'
CAMPAIGN = 'campaign/a'


def items(access, owner, **filters):
    return {(item['target_id']): item for item in access.universe_tasks(owner, U, **filters)['items']
            if item['kind'] == 'map_3d'}


def board(access, owner):
    return access.universe_dashboard(owner, U)


def gaps(access, owner, code_prefix='map.'):
    return [gap for gap in board(access, owner)['gaps'] if gap['code'].startswith(code_prefix)]


# ---- 1. Liste de tâches (DC-15) ----

def test_maps_to_build_are_in_the_task_list_until_a_3d_map_arrives(setup):
    access, _, owner = setup
    world(access, owner)  # scène `scene/dock` au lieu `location/port`, placé sur aucune carte
    assert items(access, owner)['location/port'] | {} and items(access, owner)['location/port']['state'] == 'todo'
    access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Hall', 'fr': 'Salle'}, image_base64=b64(png())))
    listed = items(access, owner)
    assert listed['map/salle']['state'] == 'todo' and listed['map/salle']['result']['way'] == '2d'  # la 2D reste à construire
    # Le paquet 3D remplace la carte 2D : prête.
    access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=1)))
    assert items(access, owner)['map/salle']['state'] == 'ready'
    assert items(access, owner)['map/salle']['result'] == {'way': '3d', 'version': 2, 'level': 'place'}
    assert set(items(access, owner, kind='map_3d', state='todo')) == {'location/port'}
    totals = access.universe_tasks(owner, U)['totals']['map_3d']
    assert totals['todo'] == 1 and totals['ready'] == 1


def test_launching_the_list_queues_nothing_for_maps(setup):
    access, _, owner = setup
    access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Hall'}, image_base64=b64(png())))
    launched = access.launch_universe_tasks(owner, U)['launched']
    assert not [item for item in launched if item['kind'] == 'map_3d']


def test_the_gateway_serves_the_map_tasks_to_the_creator(http):
    client, token, access, membership, owner = http
    access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Hall', 'fr': 'Salle'}, image_base64=b64(png())))
    served = ok(call(client, 'get_universe_tasks', {'universe_id': U, 'kind': 'map_3d'}))
    assert [(item['target_id'], item['state']) for item in served['items']] == [('map/salle', 'todo')]
    rest = client.get('/api/v1/universes/coast/tasks', params={'kind': 'map_3d'}).json()
    assert rest['items'] == served['items']


# ---- 2. Bilan (DC-14) ----

def test_controls_of_a_received_map_are_gaps_of_the_universe_without_blocking(setup):
    access, _, owner = setup
    view = access.import_map_3d(owner, U, Map3DImport(**package(off_grid_door)))
    assert ('porte_non_alignee', 'door:porte') in codes(view)  # reçue, pas refusée
    found = {gap['code']: gap for gap in gaps(access, owner)}
    gap = found['map.porte_non_alignee']
    assert (gap['severity'], gap['entity_id'], gap['entity_type']) == ('suggestion', 'map/salle', 'map')
    assert gap['message']['fr'].endswith(' : une porte n’est pas alignée sur la grille.') and gap['message']['fr'].startswith('Carte « ')
    assert view['name']['text'] in gap['message']['fr'] + gap['message']['en']
    assert gap['message']['en'].startswith('Map “') and gap['message']['en'].endswith('”: a door is not aligned on the grid.')
    assert board(access, owner)['rules']['gaps']['codes']['map.porte_non_alignee']['fr']
    # Corrigée et renvoyée : le manque disparaît.
    access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=view['revision'])))
    assert not [gap for gap in gaps(access, owner) if gap['code'] == 'map.porte_non_alignee']


def test_a_refused_package_is_an_important_gap_and_the_map_task_is_in_error(setup):
    access, _, owner = setup
    view = access.import_map_3d(owner, U, Map3DImport(**package()))
    with failure('map_package_invalid'):
        access.import_map_3d(owner, U, Map3DImport(**package(remove('scene.blend'), expected_revision=view['revision'])))
    rejected = [gap for gap in gaps(access, owner) if gap['code'] == 'map.package_rejected']
    assert [(gap['severity'], gap['entity_id']) for gap in rejected] == [('important', 'map/salle')]
    assert items(access, owner)['map/salle']['state'] == 'error'
    assert items(access, owner)['map/salle']['error_code'] == 'map_package_invalid'
    # Un paquet accepté ensuite remet la carte à « prête ».
    access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=view['revision'])))
    assert items(access, owner)['map/salle']['state'] == 'ready' and not gaps(access, owner, 'map.package')


# ---- 4. Prise d'effet à la séance suivante (DC-17) ----

def seen(access, actor, campaign=CAMPAIGN):
    return {item['id']: item for item in access.list_maps(actor, U, campaign_ref=campaign)['items']}


def test_a_map_received_during_a_game_only_appears_at_the_next_session(setup, actors):
    access, _, owner = setup
    gm = actors('user/gm', campaigns={CAMPAIGN: 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    first = access.import_map_3d(owner, U, Map3DImport(**package(visibility='players')))
    access.link_campaign(owner, U, CAMPAIGN)  # préparation de la partie : version 1 épinglée
    image_v1 = access.map_image(gm, U, 'map/salle', campaign_ref=CAMPAIGN)
    # Pendant la partie : une version 2 et une carte neuve arrivent.
    second = access.import_map_3d(owner, U, Map3DImport(**package(
        lambda data, files: files.__setitem__('ambiances/jour.webp', files['ambiances/nuit.webp']) or None,
        expected_revision=first['revision'], visibility='players')))
    assert second['version'] == 2
    access.import_map_3d(owner, U, Map3DImport(**package(lambda data, files: data['map'].update(id='map/crypte'))))
    shown = seen(access, gm)
    assert set(shown) == {'map/salle'} and shown['map/salle']['version'] == 1 and shown['map/salle']['sha256'] == first['sha256']
    assert access.get_map(gm, U, 'map/salle', campaign_ref=CAMPAIGN)['version'] == 1
    assert access.map_image(gm, U, 'map/salle', campaign_ref=CAMPAIGN) == image_v1
    with failure('not_found'):
        access.get_map(gm, U, 'map/crypte', campaign_ref=CAMPAIGN)
    with failure('not_found'):
        access.map_image(gm, U, 'map/crypte', campaign_ref=CAMPAIGN)
    with failure('not_found'):
        access.map_file(gm, U, 'map/crypte', 'ambiances/jour.webp', campaign_ref=CAMPAIGN)
    # Les fichiers de la version épinglée restent servis.
    assert access.map_file(gm, U, 'map/salle', 'scene.blend', campaign_ref=CAMPAIGN)[0]
    # Le créateur, sans campagne, voit toujours la dernière version ; une autre campagne jamais épinglée aussi.
    assert {item['id']: item['version'] for item in access.list_maps(owner, U)['items']} == {'map/salle': 2, 'map/crypte': 1}
    # Séance suivante : le hub rappelle la préparation, les nouveautés prennent effet.
    access.link_campaign(owner, U, CAMPAIGN)
    shown = seen(access, gm)
    assert set(shown) == {'map/salle', 'map/crypte'} and shown['map/salle']['version'] == 2
    assert access.map_image(gm, U, 'map/salle', campaign_ref=CAMPAIGN) != image_v1


def test_a_two_d_map_replaced_by_a_3d_map_keeps_its_2d_image_for_the_running_game(setup, actors):
    access, _, owner = setup
    gm = actors('user/gm', campaigns={CAMPAIGN: 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    flat = access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Fallback'}, image_base64=b64(png())))
    access.link_campaign(owner, U, CAMPAIGN)
    access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=flat['revision'])))
    played = access.get_map(gm, U, 'map/salle', campaign_ref=CAMPAIGN)
    assert (played['way'], played['version'], played['name']['text'], played['scene3d']) == ('2d', 1, 'Fallback', None)
    assert access.map_image(gm, U, 'map/salle', campaign_ref=CAMPAIGN)[2] == flat['sha256']
    access.link_campaign(owner, U, CAMPAIGN)
    assert access.get_map(gm, U, 'map/salle', campaign_ref=CAMPAIGN)['way'] == '3d'


def test_a_pinned_version_is_kept_for_as_long_as_a_campaign_plays_it(setup, actors):
    access, _, owner = setup
    gm = actors('user/gm', campaigns={CAMPAIGN: 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    view = access.import_map_3d(owner, U, Map3DImport(**package()))
    access.link_campaign(owner, U, CAMPAIGN)
    for _ in range(3):  # trois versions de plus : les fichiers de la version 1 ne sont pas purgés
        view = access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=view['revision'])))
    assert view['version'] == 4
    assert access.get_map(gm, U, 'map/salle', campaign_ref=CAMPAIGN)['version'] == 1
    assert access.map_file(gm, U, 'map/salle', 'scene.blend', campaign_ref=CAMPAIGN)[0]
    access.link_campaign(owner, U, CAMPAIGN)  # plus rien n'épingle la version 1 : purgée
    from sqlmodel import Session, select
    from rpg_codex.domain.models import MapFile, MapSnapshot
    with Session(access.repository.engine) as session:
        assert {row.version for row in session.exec(select(MapFile))} == {3, 4}
        assert session.exec(select(MapSnapshot)).all() == []


def test_unlinking_forgets_the_pins_and_a_new_map_stays_hidden_from_players(setup, actors):
    access, _, owner = setup
    gm = actors('user/gm', campaigns={'campaign/b': 'gm'})
    reader = player(actors, 'b')
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    access.link_campaign(owner, U, 'campaign/b')
    view = access.import_map_3d(owner, U, Map3DImport(**package(visibility='players')))  # reçue après l'épinglage
    assert not seen(access, gm, 'campaign/b') and not seen(access, reader, 'campaign/b')
    with failure('not_found'):
        access.get_map(reader, U, 'map/salle', campaign_ref='campaign/b')
    access.unlink_campaign(owner, U, 'campaign/b')
    access.link_campaign(owner, U, 'campaign/b')
    assert set(seen(access, gm, 'campaign/b')) == {'map/salle'} and view['version'] == 1
    assert set(seen(access, reader, 'campaign/b')) == {'map/salle'}
