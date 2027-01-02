import asyncio
import json
import os
import socket
import sys
from threading import Thread
import time

import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
import httpx2
import uvicorn

from rpg_codex.api.app import create_app
from rpg_codex.core.sso import digest
from rpg_codex.domain.schemas import EntityPatch
from tests.test_access import actors, engine, setup, visible
from tests.test_rest import http
from tests.test_scenarios import hierarchy, story_entity

HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


def rpc(client, method, params=None, headers=None):
    result = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}},
                         headers=HEADERS | (headers or {}))
    assert result.status_code == 200, result.text
    return result.json()['result']


def call(client, name, arguments):
    return rpc(client, 'tools/call', {'name': name, 'arguments': arguments})


def test_http_tools_projection_errors_scopes_and_no_cookie_fallback(http):
    client, token, access, membership, owner = http
    access.create_entity(owner, visible('port', visibility='players', body={'en': 'Public harbor'}))
    access.create_entity(owner, visible('secret', body={'en': 'LORE_SECRET'}))
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    result = call(client, 'get_location', {'universe_id': 'universe/coast', 'location_id': 'location/port', 'lang': 'fr'})
    assert not result.get('isError')
    assert result['structuredContent']['location'] == client.get('/api/v1/universes/coast/entities/location/port?lang=fr').json()
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player', 'campaign/b': 'player'})
    arguments = {'universe_id': 'universe/coast', 'location_id': 'location/port', 'campaign_ref': 'campaign/a'}
    projected = call(client, 'get_location', arguments)['structuredContent']['location']
    assert projected == client.get('/api/v1/universes/coast/entities/location/port?campaign_ref=campaign/a').json()
    assert 'revision' not in projected and 'visibility' not in projected
    error = call(client, 'get_location', {**arguments, 'campaign_ref': 'campaign/b'})
    assert error['isError'] and error['structuredContent']['error']['code'] == 'not_found'
    for name, args in [('get_location', {**arguments, 'location_id': False}),
                       ('get_location', {**arguments, 'extra': 'LORE_SECRET'}),
                       ('LORE_SECRET', arguments),
                       ('list_scenes', {'universe_id': 'universe/coast', 'scenario_id': 'scenario/light', 'limit': 'LORE_SECRET'})]:
        error = call(client, name, args)
        assert error['isError'] and 'LORE_SECRET' not in json.dumps(error)
        assert error['structuredContent']['error']['details'] == []
    cookie = 'fixture-cookie'
    with client.app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), token(), time.time()+300))
    client.cookies.set(client.app.state.sso.settings.cookie, cookie)
    del client.headers['Authorization']
    assert call(client, 'service_info', {})['structuredContent']['service'] == 'rpg-codex'
    error = call(client, 'get_location', arguments)
    assert error['isError'] and error['structuredContent']['error']['code'] == 'unauthorized'
    for header in ('', 'Bearer invalid', 'Basic invalid'):
        assert client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers=HEADERS | {'Authorization': header}).status_code == 401


def test_http_mcp_game_tree_mutations_metadata_and_services(http):
    client, token, access, membership, owner = http
    hierarchy(access, owner)
    access.create_entity(owner, story_entity('scene', 'tower', {'act_id': 'act/arrival', 'position': 1}))
    scenes = call(client, 'list_scenes', {'universe_id': 'universe/coast', 'scenario_id': 'scenario/light'})['structuredContent']
    assert [row['id'] for row in scenes['items']] == ['scene/dock', 'scene/tower']
    scene = call(client, 'get_scene', {'universe_id': 'universe/coast', 'scene_id': 'scene/dock'})['structuredContent']
    assert scene['encounters']['total'] == scene['clues']['total'] == 0
    assert scene['scene'] == client.get('/api/v1/universes/coast/entities/scene/dock').json()
    created = call(client, 'create_entity', {'universe_id': 'universe/coast', 'entity': visible('new').model_dump()})
    assert not created.get('isError') and created['structuredContent']['revision'] == 1
    changed = call(client, 'update_entity', {'universe_id': 'universe/coast', 'entity_id': 'location/new', 'patch': {'expected_revision': 1, 'visibility': 'players'}})
    assert changed['structuredContent']['revision'] == 2
    assert call(client, 'update_entity', {'universe_id': 'universe/coast', 'entity_id': 'location/new', 'patch': {'expected_revision': 1, 'visibility': 'gm'}})['structuredContent']['error']['code'] == 'conflict'
    reveal = call(client, 'reveal', {'universe_id': 'universe/coast', 'resource_id': 'location/new', 'campaign_ref': 'campaign/a', 'scope': 'presence'})
    assert not reveal.get('isError')
    tools = rpc(client, 'tools/list')['tools']
    assert {row['name'] for row in tools} == {'service_info', 'search_lore', 'get_location', 'get_npc', 'get_ability', 'get_scene', 'list_scenes', 'reveal', 'create_entity', 'update_entity',
                                                   # Règles maison (moteur de règles, lot 8)
                                                   'list_house_rules', 'get_house_rules_context', 'propose_house_rule', 'decide_house_rule',
                                                   # Tables aléatoires (CDC « Tables aléatoires », lot 0)
                                                   'list_random_tables', 'get_random_table', 'get_random_table_rules_context', 'list_universe_music', 'request_universe_music', 'list_songs_to_write', 'store_song_lyrics',
                                                   'create_random_table', 'update_random_table', 'delete_random_table',
                                                   # Proposition des tables par l'IA (lot 1)
                                                   'request_random_table_proposal', 'store_proposed_random_tables',
                                                   # Écriture par l'IA du créateur (CDC « Créer un univers par chat », lot 0)
                                                   'get_authoring_schema', 'list_my_universes', 'create_universe', 'get_universe', 'update_universe',
                                                   'list_entities', 'get_entity', 'delete_entity', 'create_relation',
                                                   'update_relation', 'delete_relation', 'reorder_children', 'get_provenance',
                                                   # Préparation du scénario (CDC « Préparation du scénario en amont », lot 0)
                                                   'get_preparation_queue', 'get_preparation_material', 'store_prepared_elements',
                                                   'list_prepared_elements', 'get_preparation_progress', 'add_improvised_element',
                                                   'mark_improvised', 'record_usage', 'get_scenario_usage', 'get_upcoming',
                                                   # Univers par chat : tableau de bord, liste de tâches, avant / après, annulation (lots 3 à 5)
                                                   'get_universe_dashboard', 'get_universe_tasks', 'launch_universe_tasks',
                                                   'get_task_queue', 'get_task_material', 'report_universe_task',
                                                   'list_pending_changes', 'list_conversation_writes', 'undo_conversation_writes',
                                                   # Cartes et système de règles (même CDC, lots 6 et 8)
                                                   'list_rule_editions', 'attach_rules_system', 'list_maps', 'get_map',
                                                   'generate_map', 'import_map', 'import_foundry_scene', 'place_locations',
                                                   'update_map', 'delete_map',
                                                   # Murs, portes et lumières des cartes (CDC Murs, lot 0)
                                                   'set_map_walls', 'import_universal_vtt',
                                                   # Carte du monde et voyages, lot 0 : zones des cartes, lieux entendus ou visités
                                                   'set_map_areas', 'set_place_knowledge',
                                                   # Cartes de combat en 3D, lot 1 : paquet du kit Blender
                                                   'import_map_3d', 'request_map_3d_upload', 'get_map_3d_upload', 'store_fallback_map',
                                                   # Identité des PNJ (CDC Identité des PNJ, lots 2 et 4)
                                                   'get_npc_identity', 'list_npc_identities', 'propose_npc_identity',
                                                   'update_npc_identity', 'set_npc_lines',
                                                   # Effets visuels de combat (CDC Effets visuels de combat, lots 1 et 4)
                                                   'resolve_visual_effects', 'list_visual_effects', 'set_visual_effect',
                                                   'reset_visual_effect', 'set_visual_effects_style',
                                                   # Direction artistique par univers, lot 0
                                                   'get_art_direction', 'set_art_direction', 'propose_art_direction',
                                                   # Monde partagé (CDC Partage d'univers, lot 3)
                                                   'get_world_news', 'mark_world_news_seen', 'propose_world_events'}
    assert all(row.get('outputSchema') and row['inputSchema']['additionalProperties'] is False for row in tools)
    assert next(row for row in tools if row['name'] == 'get_scene')['annotations']['readOnlyHint']
    assert next(row for row in tools if row['name'] == 'update_entity')['annotations']['destructiveHint']
    assert '_restoring_history' not in json.dumps(tools)
    access.grant_service(owner, 'universe/coast', 'service/gm-agents', 'campaign/a', ['read'])
    client.headers['Authorization'] = 'Bearer ' + token('service/gm-agents')
    assert not call(client, 'get_scene', {'universe_id': 'universe/coast', 'scene_id': 'scene/dock', 'campaign_ref': 'campaign/a'}).get('isError')
    assert call(client, 'get_scene', {'universe_id': 'universe/coast', 'scene_id': 'scene/dock', 'campaign_ref': 'campaign/b'})['structuredContent']['error']['code'] == 'not_found'
    assert call(client, 'update_entity', {'universe_id': 'universe/coast', 'entity_id': 'scene/dock', 'campaign_ref': 'campaign/a', 'patch': {'expected_revision': 1, 'name': {'en': 'Denied'}}})['structuredContent']['error']['code'] == 'not_found'


def test_sdk_http_actual_tcp_transport(http):
    client, token, access, membership, owner = http
    app = create_app(client.app.state.identity.settings, access_service=access)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', log_level='error', access_log=False))
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    port = sock.getsockname()[1]
    thread = Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        assert server.started
        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token()}) as http_client:
                async with streamable_http_client(f'http://127.0.0.1:{port}/mcp', http_client=http_client) as transport:
                    async with ClientSession(*transport) as session:
                        await session.initialize()
                        listed = await session.list_tools()
                        assert len(listed.tools) == 92  # dont store_fallback_map (carte 2D de secours, cartes 3D lot 3), import_map_3d et 2 d’envoi du paquet (cartes 3D, lot 1), 3 du monde partagé (partage d’univers, lot 3), 2 de la bibliothèque musicale (musique générée, lot 2) et 2 des chansons (lot 5), 2 de la carte du monde (zones, lieux entendus ou visités, lot 0), 6 de tables aléatoires (lot 0) et 2 de leur proposition par l’IA (lot 1), get_upcoming (accès rapide aux tables, lot 5), 2 de murs des cartes (CDC Murs, lot 0), 4 outils de règles maison (lot 8), 12 d’écriture du créateur (univers par chat, lot 0), 9 de préparation du scénario, 9 du tableau de bord, des tâches et de l’avant / après (univers par chat, lots 3 à 5), list_my_universes (lot 1), 10 cartes/système de règles (lots 6 et 8), 5 d’identité des PNJ, resolve_visual_effects (effets visuels, lot 1), 4 outils du Studio des effets (lot 4) et 3 de la direction artistique (lots 0 et 2)
                        result = await session.call_tool('service_info', {})
                        assert not result.is_error and result.structured_content['service'] == 'rpg-codex'
        asyncio.run(run())
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


def test_sdk_stdio_token_reread_private_expiry_and_stdout_protocol(http, tmp_path):
    client, token, access, membership, owner = http
    access.create_entity(owner, visible('port'))
    private = tmp_path / 'rpg-token'
    private.write_text(token())
    private.chmod(0o600)
    settings = client.app.state.identity.settings
    database = access.repository.engine.url.render_as_string(hide_password=False)
    params = StdioServerParameters(command=sys.executable, args=['-m', 'rpg_codex.cli', 'mcp'],
        env={**os.environ, 'CODEX_DEVELOPMENT': 'true', 'CODEX_JWT_ISSUER': settings.issuer,
             'CODEX_JWKS_FILE': str(settings.jwks_file), 'CODEX_DATABASE_URL': database,
             'CODEX_DATA_DIR': str(tmp_path / 'stdio'), 'RPG_TOKEN_FILE': str(private)})
    async def run():
        with (tmp_path / 'stdio-stderr.txt').open('w') as error_log:
            async with stdio_client(params, errlog=error_log) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    arguments = {'universe_id': 'universe/coast', 'location_id': 'location/port'}
                    good = await session.call_tool('get_location', arguments)
                    assert not good.is_error, good
                    private.write_text(token('user/player', campaigns={'campaign/a': 'player'}))
                    denied = await session.call_tool('get_location', arguments)
                    assert denied.is_error and denied.structured_content['error']['code'] == 'not_found'
                    private.chmod(0o644)
                    assert (await session.call_tool('get_location', arguments)).structured_content['error']['code'] == 'unauthorized'
                    private.chmod(0o600)
                    private.write_text(token(lifetime=-1))
                    assert (await session.call_tool('get_location', arguments)).structured_content['error']['code'] == 'unauthorized'
                    private.write_text('invalid-token')
                    assert (await session.call_tool('get_location', arguments)).is_error
                    assert (await session.call_tool('service_info', {})).structured_content['service'] == 'rpg-codex'
    asyncio.run(run())


def test_search_npc_provenance_and_hidden_parent_tree_match_rest(http):
    from rpg_codex.domain.search import IndexWorker
    from tests.test_rules_links import npc
    client, token, access, membership, owner = http
    access.create_entity(owner, npc(overrides={'hit_points': 30}))
    resolved = call(client, 'get_npc', {'universe_id': 'universe/coast', 'npc_id': 'npc/wolf-guide', 'lang': 'fr'})
    assert resolved['structuredContent'] == client.get('/api/v1/universes/coast/entities/npc/wolf-guide?lang=fr&resolve_rules=true').json()
    assert resolved['structuredContent']['resolved_rules']['sources'][0]['attribution'] == 'Original legal text fr'
    hierarchy(access, owner)
    for resource in ('scenario/light', 'scene/dock'):
        access.update_entity(owner, 'universe/coast', resource, EntityPatch(expected_revision=1, visibility='players'))
        access.reveal(owner, 'universe/coast', resource, 'campaign/a', scope='all_fields')
    access.create_entity(owner, visible('port', visibility='players', body={'en': 'Public harbor'}))
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    access.create_entity(owner, visible('private', body={'en': 'PRIVATE_HARBOR_MARKER harbor'}))
    IndexWorker(access.repository).run(limit=100)
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    args = {'universe_id': 'universe/coast', 'q': 'harbor', 'campaign_ref': 'campaign/a'}
    searched = call(client, 'search_lore', args)
    assert searched['structuredContent'] == client.get('/api/v1/universes/coast/search?q=harbor&campaign_ref=campaign/a').json()
    assert 'PRIVATE_HARBOR_MARKER' not in json.dumps(searched)
    scenes = call(client, 'list_scenes', {'universe_id': 'universe/coast', 'scenario_id': 'scenario/light', 'campaign_ref': 'campaign/a'})
    assert scenes['structuredContent']['total'] == 0  # Act remains secret.
    access.update_entity(owner, 'universe/coast', 'act/arrival', EntityPatch(expected_revision=1, visibility='players'))
    access.reveal(owner, 'universe/coast', 'act/arrival', 'campaign/a', scope='all_fields')
    scenes = call(client, 'list_scenes', {'universe_id': 'universe/coast', 'scenario_id': 'scenario/light', 'campaign_ref': 'campaign/a'})
    assert scenes['structuredContent']['total'] == 1
    assert scenes['structuredContent']['items'] == client.get('/api/v1/universes/coast/acts/arrival/scenes?campaign_ref=campaign/a').json()['items']
    # Secret stat-block remains unavailable without consulting an offline provider.
    access.update_entity(owner, 'universe/coast', 'npc/wolf-guide', EntityPatch(expected_revision=1,
                         visibility='players', field_visibility={'name': 'players'}))
    access.reveal(owner, 'universe/coast', 'npc/wolf-guide', 'campaign/a', scope='all_fields')
    access.rules.unavailable = True
    access.rules.calls.clear()
    narrative = call(client, 'get_npc', {'universe_id': 'universe/coast', 'npc_id': 'npc/wolf-guide', 'campaign_ref': 'campaign/a'})
    assert not narrative.get('isError') and access.rules.calls == []
    assert 'resolved_rules' not in narrative['structuredContent'] and 'sources' not in narrative['structuredContent']


def test_concurrent_http_calls_keep_actor_and_request_context_separate(http):
    from concurrent.futures import ThreadPoolExecutor
    client, token, access, membership, owner = http
    access.create_entity(owner, visible('port', visibility='players', body={'en': 'PUBLIC', 'fr': None}))
    access.reveal(owner, 'universe/coast', 'location/port', 'campaign/a', scope='all_fields')
    owner_token = token()
    player_token = token('user/player', campaigns={'campaign/a': 'player'})
    def request(is_owner):
        args = {'universe_id': 'universe/coast', 'location_id': 'location/port'}
        if not is_owner:
            args['campaign_ref'] = 'campaign/a'
        result = rpc(client, 'tools/call', {'name': 'get_location', 'arguments': args},
                     headers={'Authorization': 'Bearer ' + (owner_token if is_owner else player_token)})
        assert ('revision' in result['structuredContent']['location']) == is_owner
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(request, [True, False, True, False, False, True]))


def test_stdio_refreshes_rotated_jwks_with_bounded_cache(http, tmp_path):
    from cryptography.hazmat.primitives.asymmetric import rsa
    import jwt
    from rpg_codex.core.auth import IdentityVerifier
    from rpg_codex.mcp.server import create_mcp
    client, token, access, membership, owner = http
    access.create_entity(owner, visible('port'))
    credential = tmp_path / 'rotation-token'
    credential.write_text(token())
    credential.chmod(0o600)
    clock = [100.0]
    verifier = IdentityVerifier(client.app.state.identity.settings, clock=lambda: clock[0])
    server = create_mcp(verifier.settings, identity=verifier, access_provider=lambda: access, token_file=credential)
    async def run():
        args = {'universe_id': 'universe/coast', 'location_id': 'location/port'}
        assert not (await server.call_tool('get_location', args)).is_error
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        public.update(kid='rotated-key', alg='RS256', use='sig')
        verifier.settings.jwks_file.write_text(json.dumps({'keys': [public]}))
        claims = jwt.decode(token(), options={'verify_signature': False})
        credential.write_text(jwt.encode(claims, key, algorithm='RS256', headers={'kid': 'rotated-key', 'typ': 'at+jwt'}))
        assert (await server.call_tool('get_location', args)).is_error  # Unknown key never trusted during refresh cooldown.
        clock[0] += 31
        assert not (await server.call_tool('get_location', args)).is_error
        credential.unlink()
        credential.symlink_to(verifier.settings.jwks_file)
        assert (await server.call_tool('get_location', args)).structured_content['error']['code'] == 'unauthorized'
    asyncio.run(run())
