"""CDC « Décors et cartes de combat en 3D », lot 1, critère 2 (YVE-557) : envoi du paquet 3D sans base64 par l'IA.

L'IA du créateur demande une adresse d'envoi à usage unique (REST ou MCP) ; le zip brut y est envoyé directement (curl),
sans jeton du membre, et passe par les mêmes vérifications que ``POST /universes/{slug}/maps/3d``. Le résultat (carte,
rapport ou refus ``map_package_invalid``) se relit ensuite par l'identifiant de l'envoi.
"""
import json
import logging
import re

import pytest

from rpg_codex.core import actor as actor_module
from rpg_codex.core import observability
from rpg_codex.domain import maps3d
from rpg_codex.domain.maps3d import Map3DOptions
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps3d import kit_files, pack
from tests.test_maps import ok
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/coast'
ADDRESS = re.compile(r'https?://[^/]+/api/v1/map-uploads/([A-Za-z0-9_-]{43})\Z')


def ask(client, slug='coast', **options):
    return client.post(f'/api/v1/universes/{slug}/maps/3d/uploads', json=options)


def send(client, url, content):
    """Envoi comme curl : le zip brut à l'adresse, sans en-tête d'authentification."""
    path = url.split('://', 1)[1].split('/', 1)[1]
    return client.put('/' + path, content=content, headers={'Authorization': '', 'Content-Type': 'application/zip'})


def status(client, upload_id, slug='coast'):
    return client.get(f'/api/v1/universes/{slug}/maps/3d/uploads/{upload_id}')


def test_the_creator_gets_a_one_time_address_and_the_raw_zip_creates_the_map(http):
    client, token, access, membership, owner = http
    asked = ask(client, visibility='players')
    assert asked.status_code == 201, asked.text
    upload = asked.json()
    assert ADDRESS.match(upload['upload_url']), upload['upload_url']
    assert upload['method'] == 'PUT' and upload['content_type'] == 'application/zip'
    assert upload['max_bytes'] == maps3d.MAX_PACKAGE_BYTES and upload['expires_at']
    assert status(client, upload['upload_id']).json()['state'] == 'waiting'
    sent = send(client, upload['upload_url'], pack(kit_files()))
    assert sent.status_code == 201, sent.text
    view = sent.json()
    assert view['id'] == 'map/salle' and view['way'] == '3d' and view['visibility'] == 'players' and view['author'] == owner.sub
    assert view['scene3d']['report']['controls'] == []
    # Même carte que par POST …/maps/3d : lue en REST, et le résultat se relit par l'identifiant de l'envoi.
    assert client.get('/api/v1/universes/coast/maps/salle').json()['revision'] == view['revision']
    done = status(client, upload['upload_id']).json()
    assert done['state'] == 'done' and done['map']['id'] == 'map/salle' and done['map']['version'] == 1


def test_an_address_works_only_once(http):
    client, token, access, membership, owner = http
    upload = ask(client).json()
    assert send(client, upload['upload_url'], pack(kit_files())).status_code == 201
    again = send(client, upload['upload_url'], pack(kit_files()))
    assert again.status_code == 404 and again.json()['error']['code'] == 'not_found'
    assert client.get('/api/v1/universes/coast/maps/salle').json()['version'] == 1
    # Un refus consomme aussi l'adresse : un nouvel essai demande une nouvelle adresse.
    refused = ask(client).json()
    assert send(client, refused['upload_url'], b'not a zip').status_code == 422
    assert send(client, refused['upload_url'], pack(kit_files())).status_code == 404


def test_an_expired_address_is_refused(http, monkeypatch):
    client, token, access, membership, owner = http
    upload = ask(client).json()
    now = maps3d.clock()
    monkeypatch.setattr(maps3d, 'clock', lambda: now + maps3d.UPLOAD_SECONDS + 1)
    sent = send(client, upload['upload_url'], pack(kit_files()))
    assert sent.status_code == 404 and sent.json()['error']['code'] == 'not_found'
    assert status(client, upload['upload_id']).json()['state'] == 'expired'
    assert client.get('/api/v1/universes/coast/maps/salle').status_code == 404


def test_the_package_still_lands_after_the_member_token_expired(http, monkeypatch):
    """Le jeton du membre (5 min au plus depuis la passerelle) peut expirer avant l'envoi : l'adresse, elle, reste valable
    jusqu'à son expiration ; les droits du membre sont revérifiés à l'envoi."""
    client, token, access, membership, owner = http
    upload = ask(client).json()
    later = actor_module.time() + 400
    monkeypatch.setattr(actor_module, 'time', lambda: later)
    assert send(client, upload['upload_url'], pack(kit_files())).status_code == 201


def test_an_address_is_bound_to_its_universe_and_member(http, monkeypatch):
    client, token, access, membership, owner = http
    upload = ask(client).json()
    assert send(client, upload['upload_url'], pack(kit_files())).status_code == 201
    assert client.get('/api/v1/universes/island/maps/salle').status_code == 404
    # Le résultat ne se lit que dans son univers, et par le membre qui a demandé l'adresse.
    assert status(client, upload['upload_id'], 'island').status_code == 404
    membership.co_creators = frozenset({('user/ally', U)})
    client.headers['Authorization'] = 'Bearer ' + token('user/ally', campaigns={}, universes={U: 'co_creator'})
    assert status(client, upload['upload_id']).status_code == 404
    # Un jeton de la passerelle limité à un univers n'obtient pas d'adresse pour un autre.
    client.headers['Authorization'] = 'Bearer ' + token(campaigns={}, universe=U)
    assert ask(client, 'island').status_code == 404
    assert ask(client).status_code == 201


@pytest.mark.parametrize('role, expected', [('creator', 201), ('co_creator', 201), ('contributor', 403), ('player', 404)])
def test_only_the_creator_and_co_creators_get_an_address(http, role, expected):
    client, token, access, membership, owner = http
    if role == 'co_creator':
        membership.co_creators = frozenset({('user/ally', U)})
    if role == 'contributor':
        membership.contributors = frozenset({('user/ally', U)})
    if role in ('co_creator', 'contributor'):
        client.headers['Authorization'] = 'Bearer ' + token('user/ally', campaigns={}, universes={U: role})
    if role == 'player':
        client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    asked = ask(client)
    assert asked.status_code == expected, asked.text
    if expected == 201:
        sent = send(client, asked.json()['upload_url'], pack(kit_files()))
        assert sent.status_code == 201 and sent.json()['author'] == ('user/ally' if role == 'co_creator' else owner.sub)


def test_a_co_creator_removed_before_the_upload_cannot_send(http):
    client, token, access, membership, owner = http
    membership.co_creators = frozenset({('user/ally', U)})
    client.headers['Authorization'] = 'Bearer ' + token('user/ally', campaigns={}, universes={U: 'co_creator'})
    upload = ask(client).json()
    membership.co_creators = frozenset()
    sent = send(client, upload['upload_url'], pack(kit_files()))
    assert sent.status_code in (403, 404) and client.get('/api/v1/universes/coast/maps/salle').status_code == 404
    assert status(client, upload['upload_id']).status_code == 404  # plus le droit de relire non plus


def test_the_upload_runs_the_same_checks_and_reports_the_refusal(http):
    client, token, access, membership, owner = http
    created = send(client, ask(client).json()['upload_url'], pack(kit_files())).json()

    def broken(data, files):
        del files['scene.blend']
    upload = ask(client, expected_revision=created['revision']).json()
    refused = send(client, upload['upload_url'], pack(kit_files(), broken))
    assert refused.status_code == 422
    assert refused.json()['error']['code'] == 'map_package_invalid'
    # Comme toute erreur REST du codex, la réponse à l'envoi n'a pas de détails : chaque manque se relit avec l'envoi.
    result = status(client, upload['upload_id']).json()
    assert result['state'] == 'refused' and result['error']['code'] == 'map_package_invalid'
    assert result['error']['details'] == [{'path': 'scene.blend', 'issue': 'missing_file',
                                           'message': 'This file is listed in carte.json but missing from the archive.'}]
    # La carte d'avant reste.
    assert client.get('/api/v1/universes/coast/maps/salle').json()['version'] == 1
    # Options de la demande appliquées à l'envoi : sans expected_revision, une carte existante est un conflit.
    conflict = send(client, ask(client).json()['upload_url'], pack(kit_files()))
    assert conflict.status_code == 409


def test_a_too_large_upload_is_refused(http, monkeypatch):
    client, token, access, membership, owner = http
    monkeypatch.setattr(maps3d, 'MAX_PACKAGE_BYTES', 1000)
    upload = ask(client).json()
    sent = send(client, upload['upload_url'], pack(kit_files()))
    assert sent.status_code == 413 and sent.json()['error']['code'] == 'map_too_large'
    assert status(client, upload['upload_id']).json()['state'] == 'refused'


def test_a_slow_upload_is_cut_and_refused(http, monkeypatch):
    """Un envoi qui ne finit pas dans le délai libère l'adresse (refus relisible) au lieu de la garder en réception."""
    client, token, access, membership, owner = http
    monkeypatch.setattr(maps3d, 'RECEIVE_SECONDS', 0)
    upload = ask(client).json()
    sent = send(client, upload['upload_url'], pack(kit_files()))
    assert sent.status_code == 400 and sent.json()['error']['code'] == 'bad_request'
    assert status(client, upload['upload_id']).json()['state'] == 'refused'
    assert client.get('/api/v1/universes/coast/maps/salle').status_code == 404


def test_one_member_cannot_hold_every_address(http, monkeypatch):
    """Tout envoi encore gardé compte pour son membre (en attente, servi ou refusé, relisible une heure)."""
    client, token, access, membership, owner = http
    monkeypatch.setattr(maps3d, 'MAX_UPLOADS_PER_MEMBER', 2)
    first = ask(client).json()
    assert send(client, first['upload_url'], b'x').status_code == 422  # refusée, mais relisible : elle compte
    assert ask(client).status_code == 201
    refused = ask(client)
    assert refused.status_code == 429 and refused.json()['error']['code'] == 'rate_limited'
    now = maps3d.clock()
    monkeypatch.setattr(maps3d, 'clock', lambda: now + maps3d.UPLOAD_SECONDS + maps3d.UPLOAD_KEPT_SECONDS + 1)
    assert ask(client).status_code == 201  # oubliés une fois leur résultat périmé


def member_upload(sub, n):
    return maps3d.Upload(id=f'{n:024x}', universe_id=U, campaign_ref=None, actor=type('A', (), {'sub': sub})(),
                         options=Map3DOptions(), lang='en', author=('human', None), expires=maps3d.clock() + 60)


def test_a_member_flooding_refused_uploads_does_not_deprive_the_others(monkeypatch):
    """Revue YVE-557 : demandes et envois refusés en boucle jusqu'au plafond global ; un autre membre obtient toujours
    une adresse, les plus vieux résultats cédant la place."""
    monkeypatch.setattr(maps3d, 'MAX_UPLOADS', 6)
    monkeypatch.setattr(maps3d, 'MAX_UPLOADS_PER_MEMBER', 2)
    uploads, n = maps3d.Uploads(), 0
    for member in ('user/a', 'user/b', 'user/c'):
        for _ in range(2):
            n += 1
            upload = member_upload(member, n)
            uploads.claim(uploads.add(upload))
            uploads.end(upload, 'refused', {})
    assert uploads.add(member_upload('user/d', 99))
    assert uploads.get(f'{1:024x}') is None and uploads.get(f'{2:024x}') is not None
    with pytest.raises(maps3d.DomainError):  # le membre qui a rempli garde son plafond
        uploads.add(member_upload('user/c', 100))


def test_waiting_addresses_fill_the_service_only_until_they_expire(monkeypatch):
    monkeypatch.setattr(maps3d, 'MAX_UPLOADS', 2)
    uploads = maps3d.Uploads()
    uploads.add(member_upload('user/a', 1))
    uploads.add(member_upload('user/b', 2))
    with pytest.raises(maps3d.DomainError, match='rate_limited'):
        uploads.add(member_upload('user/c', 3))
    now = maps3d.clock()
    monkeypatch.setattr(maps3d, 'clock', lambda: now + maps3d.UPLOAD_SECONDS + 1)  # expirées : elles cèdent la place
    assert uploads.add(member_upload('user/c', 4)) and uploads.get(f'{1:024x}') is None


def test_nothing_is_evicted_when_it_would_not_make_room(monkeypatch):
    monkeypatch.setattr(maps3d, 'MAX_UPLOADS', 3)
    uploads = maps3d.Uploads()
    done = member_upload('user/a', 1)
    uploads.claim(uploads.add(done))
    uploads.end(done, 'done', {})
    uploads.add(member_upload('user/b', 2))
    uploads.add(member_upload('user/c', 3))
    uploads.add(member_upload('user/d', 4))  # le résultat terminé cède sa place
    assert uploads.get(f'{1:024x}') is None
    with pytest.raises(maps3d.DomainError, match='rate_limited'):
        uploads.add(member_upload('user/e', 5))
    assert all(uploads.get(f'{n:024x}') for n in (2, 3, 4))


def test_an_announced_too_large_upload_is_refused_without_reading(http, monkeypatch):
    client, token, access, membership, owner = http
    monkeypatch.setattr(maps3d, 'MAX_PACKAGE_BYTES', 1000)
    upload = ask(client).json()
    read = []
    monkeypatch.setattr('starlette.requests.Request.stream', lambda self: read.append(1) or iter_nothing())
    sent = send(client, upload['upload_url'], pack(kit_files()))
    assert sent.status_code == 413 and read == [] and status(client, upload['upload_id']).json()['state'] == 'refused'


async def iter_nothing():
    return
    yield


def test_an_upload_left_receiving_is_forgotten_in_the_end(monkeypatch):
    uploads = maps3d.Uploads()
    upload = maps3d.Upload(id='a' * 24, universe_id=U, campaign_ref=None, actor=type('A', (), {'sub': 'user/x'})(),
                           options=Map3DOptions(), lang='en', author=('human', None), expires=maps3d.clock() + 60)
    uploads.claim(uploads.add(upload))
    assert uploads.get(upload.id).state == 'receiving'
    later = upload.expires + maps3d.RECEIVE_SECONDS + maps3d.UPLOAD_KEPT_SECONDS + 1
    monkeypatch.setattr(maps3d, 'clock', lambda: later)
    uploads._purge(later)
    assert uploads.get(upload.id) is None


def test_a_too_large_chunked_upload_is_refused_while_reading(http, monkeypatch):
    client, token, access, membership, owner = http
    monkeypatch.setattr(maps3d, 'MAX_PACKAGE_BYTES', 1000)
    upload = ask(client).json()
    path = upload['upload_url'].split('://', 1)[1].split('/', 1)[1]
    body = pack(kit_files())
    sent = client.put('/' + path, content=iter([body[:500], body[500:]]),
                      headers={'Authorization': '', 'Content-Type': 'application/zip'})
    assert sent.status_code == 413 and sent.json()['error']['code'] == 'map_too_large'
    assert status(client, upload['upload_id']).json()['state'] == 'refused'


def test_the_address_carries_no_member_token_and_the_secret_is_never_logged(http, caplog, monkeypatch):
    client, token, access, membership, owner = http
    bearer = token()
    client.headers['Authorization'] = 'Bearer ' + bearer
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(logging.getLogger('httpx2'), 'disabled', True)  # client de test : c'est curl, chez le créateur, pas le codex
    upload = ask(client).json()
    secret = ADDRESS.match(upload['upload_url']).group(1)
    for part in bearer.split('.'):
        assert part not in json.dumps(upload)
    send(client, upload['upload_url'], pack(kit_files()))
    send(client, upload['upload_url'], pack(kit_files()))  # deuxième essai, refusé
    status(client, upload['upload_id'])
    assert secret not in caplog.text
    assert secret not in observability.RING.read(0, 5000)
    assert secret not in json.dumps(status(client, upload['upload_id']).json())
    # Le secret n'est gardé que haché par le codex.
    assert secret not in repr(vars(access._map_uploads))


def test_the_ai_asks_for_the_address_and_reads_the_result_by_mcp(http):
    client, token, access, membership, owner = http
    upload = ok(call(client, 'request_map_3d_upload', {'universe_id': U, 'options': {'visibility': 'gm'},
                                                        'conversation_id': 'conv-1'}))
    assert ADDRESS.match(upload['upload_url']) and upload['state'] == 'waiting'
    assert send(client, upload['upload_url'], pack(kit_files())).status_code == 201
    done = ok(call(client, 'get_map_3d_upload', {'universe_id': U, 'upload_id': upload['upload_id']}))
    assert done['state'] == 'done' and done['map']['id'] == 'map/salle'
    # Écriture de l'IA : provenance « ai » avec la conversation, comme par import_map_3d.
    provenance = ok(call(client, 'get_provenance', {'universe_id': U, 'resource_id': 'map/salle'}))['provenance']
    assert provenance['created']['origin'] == 'ai' and provenance['created']['conversation_id'] == 'conv-1'


def test_the_domain_refuses_a_player_and_an_unknown_upload(setup, actors):
    access, membership, owner = setup
    with failure('forbidden'):
        access.request_map_3d_upload(player(actors), U, Map3DOptions(), campaign_ref='campaign/a')
    with failure('not_found'):
        access.get_map_3d_upload(owner, U, 'unknown')
    with failure('not_found'):
        access.claim_map_3d_upload('x' * 43)
