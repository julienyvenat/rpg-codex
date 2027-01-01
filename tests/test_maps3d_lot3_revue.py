"""Essais de casse de la revue PR #88 (YVE-530)."""
from rpg_codex.domain.maps import MapImport
from rpg_codex.domain.maps3d import Map3DImport
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401
from tests.test_maps import b64, ok, png
from tests.test_maps3d import package, stored
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401

U = 'universe/coast'
C = 'campaign/a'


def test_fallback_2d_created_during_the_game_then_replaced_by_3d_stays_2d(setup, actors):
    """Partie en cours (épinglée), la préparation crée la 2D de secours, puis le 3D arrive : la table doit garder la 2D."""
    access, _, owner = setup
    gm = actors('user/gm', campaigns={C: 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    access.link_campaign(owner, U, C)  # début de séance
    flat = access.import_map(owner, U, MapImport(id='map/salle', name={'en': 'Fallback'}, image_base64=b64(png())))
    assert access.get_map(gm, U, 'map/salle', campaign_ref=C)['way'] == '2d'  # 2D neuve : visible tout de suite
    access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=flat['revision'])))
    # Attendu (DC-16 + DC-17) : la 2D reste jusqu'à la séance suivante.
    assert access.get_map(gm, U, 'map/salle', campaign_ref=C)['way'] == '2d'


def test_undo_of_a_deleted_3d_map_after_a_session_start_keeps_its_files(http):
    client, token, access, membership, owner = http
    ok(call(client, 'import_map_3d', {'universe_id': U, 'conversation_id': 'conv-del', 'map': package()}))
    assert {v for v, _ in stored(access)} == {1}
    ok(call(client, 'delete_map', {'universe_id': U, 'map_id': 'map/salle', 'expected_revision': 1,
                                   'conversation_id': 'conv-del2'}))
    assert {v for v, _ in stored(access)} == {1}  # gardés pour l'annulation
    access.link_campaign(owner, U, C)  # une partie commence ailleurs : épinglage + purge
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-del2'}}))
    back = access.get_map(owner, U, 'map/salle')
    assert back['way'] == '3d'
    assert stored(access), 'carte 3D rétablie sans ses fichiers'


def test_visibility_change_by_a_package_takes_effect_mid_game(setup, actors):
    access, _, owner = setup
    first = access.import_map_3d(owner, U, Map3DImport(**package()))  # visibilité gm
    access.link_campaign(owner, U, C)
    reader = player(actors)
    assert access.list_maps(reader, U, campaign_ref=C)['items'] == []
    access.import_map_3d(owner, U, Map3DImport(**package(expected_revision=first['revision'], visibility='players')))
    shown = access.list_maps(reader, U, campaign_ref=C)['items']
    assert shown == [], [(m['id'], m['version']) for m in shown]



def test_a_zone_linked_to_a_new_hidden_3d_map_does_not_expose_its_id_to_players(setup, actors):
    from rpg_codex.domain.maps import AreasUpdate
    access, _, owner = setup
    access.import_map(owner, U, MapImport(id='map/royaume', name={'en': 'Realm'}, image_base64=b64(png()), level='region',
                                          visibility='players'))
    access.link_campaign(owner, U, C)  # début de séance : seule `map/royaume` est épinglée
    access.import_map_3d(owner, U, Map3DImport(**package(visibility='players')))  # reçue pendant la partie
    access.set_map_areas(owner, U, 'map/royaume', AreasUpdate(expected_revision=1, areas=[
        {'id': 'salle', 'c': [0.1, 0.1, 0.3, 0.1, 0.3, 0.4], 'map_id': 'map/salle', 'known': True}]))
    view = access.get_map(player(actors), U, 'map/royaume', campaign_ref=C)
    assert [area for area in view['areas']] and all('map_id' not in area for area in view['areas']), view['areas']
