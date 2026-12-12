"""CDC « Murs, portes, vision et éclairage », lot 2 (MV-2) : murs et portes proposés par l'IA (PC de calcul de
rpg-media), jamais enregistrés sans validation du créateur ; repli propre si le PC est éteint ou occupé."""
import base64
import json

import httpx

from rpg_codex.core.media import MediaMaps, UnavailableMedia
from rpg_codex.domain.maps import WallsUpdate
from tests.test_access import Membership, actors, engine, failure, player, setup, visible  # noqa: F401 (fixtures)
from tests.test_maps import png
from tests.test_rest import http  # noqa: F401 (fixture)
from tests.test_walls import U, WALLS, card

PROPOSAL = {
    "walls": [{"id": "ai-w1", "kind": "wall", "c": [0.1, 0.1, 0.9, 0.1]},
              {"id": "ai-w2", "kind": "wall", "c": [0.1, 0.1, 0.1, 0.9]},
              {"id": "ai-d1", "kind": "door", "c": [0.4, 0.5, 0.5, 0.5], "door": "closed"}],
    "candidates": 120, "detected": {"walls": 2, "doors": 1}, "width": 64, "height": 64,
    "provider": "local-walls", "model": "m-lsd-large-512"}


class FakeMedia:
    def __init__(self, answer=None, error=None):
        self.calls, self.answer, self.error = [], answer or PROPOSAL, error

    def detect_walls(self, owner_sub, universe_id, image):
        self.calls.append((owner_sub, universe_id, image))
        if self.error:
            from rpg_codex.domain.repository import DomainError
            raise DomainError(self.error)
        return self.answer


def test_detection_proposes_walls_and_doors_without_saving_anything(http):
    client, token, access, membership, owner = http
    created = card(access, owner)
    access.media = FakeMedia()
    response = client.post('/api/v1/universes/coast/maps/crypt/walls/detect')
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert proposal['map_id'] == 'map/crypt' and proposal['detected'] == {'walls': 2, 'doors': 1}
    assert [wall['kind'] for wall in proposal['walls']] == ['wall', 'wall', 'door']
    assert proposal['walls'][2]['door'] == 'closed' and proposal['provider'] == 'local-walls'
    # La détection reçoit l'image de la carte, pour le membre qui la demande.
    owner_sub, universe_id, image = access.media.calls[0]
    assert (owner_sub, universe_id) == ('user/owner', U) and image.startswith(b'\x89PNG')
    # Rien n'est enregistré : même révision, aucun mur.
    stored = client.get('/api/v1/universes/coast/maps/crypt').json()
    assert stored['revision'] == created['revision'] and stored['walls'] == []
    # Le créateur corrige (supprime un mur, déplace la porte, en fait une fenêtre) puis valide : modèle du lot 0.
    corrected = [proposal['walls'][0], {**proposal['walls'][2], 'c': [0.45, 0.5, 0.55, 0.5]},
                 {**proposal['walls'][1], 'kind': 'window'}]
    saved = client.put('/api/v1/universes/coast/maps/crypt/walls', json={'expected_revision': stored['revision'],
                                                                         'walls': corrected})
    assert saved.status_code == 200, saved.text
    walls = {wall['id']: wall for wall in saved.json()['walls']}
    assert walls['ai-d1']['c'] == [0.45, 0.5, 0.55, 0.5] and walls['ai-d1']['door'] == 'closed'
    assert walls['ai-w2']['kind'] == 'window' and saved.json()['revision'] == stored['revision'] + 1


def test_detection_is_for_the_map_writers_only(http, actors):
    client, token, access, membership, owner = http
    card(access, owner)
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=WALLS))
    access.media = FakeMedia()
    gm = actors('user/gm', campaigns={'campaign/a': 'gm'})
    access.grant_gm(owner, U, 'user/gm', can_edit=False)
    service = actors('service/table', campaigns={'campaign/a': 'gm'})
    access.grant_service(owner, U, 'service/table', 'campaign/a', ['read', 'write'])
    for who, campaign, code in ((player(actors), 'campaign/a', 'forbidden'), (gm, 'campaign/a', 'forbidden'),
                                (service, 'campaign/a', 'forbidden'),
                                (actors('user/stranger', campaigns={}), None, 'not_found')):
        with failure(code):
            access.detect_map_walls(who, U, 'map/crypt', campaign_ref=campaign)
    with failure('not_found'):
        access.detect_map_walls(owner, U, 'map/absent')
    assert access.media.calls == []
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    denied = client.post('/api/v1/universes/coast/maps/crypt/walls/detect', params={'campaign_ref': 'campaign/a'})
    assert denied.status_code == 403 and 'w-1' not in denied.text


def test_detection_fails_cleanly_and_keeps_the_drawing(http):
    """Repli propre : PC éteint ou occupé, rpg-media absent ou réponse invalide ; les murs enregistrés ne bougent pas."""
    client, token, access, membership, owner = http
    card(access, owner)
    access.set_map_walls(owner, U, 'map/crypt', WallsUpdate(expected_revision=1, walls=WALLS))
    for media, code in ((FakeMedia(error='wall_detection_unavailable'), 'wall_detection_unavailable'),
                        (FakeMedia(error='wall_detection_busy'), 'wall_detection_busy'),
                        (UnavailableMedia(), 'service_unavailable'),
                        (FakeMedia(answer={**PROPOSAL, 'walls': [{'id': 'x', 'c': [0, 0, 0, 0]}]}), 'service_unavailable'),
                        (FakeMedia(answer={**PROPOSAL, 'walls': [PROPOSAL['walls'][0]] * 2}), 'service_unavailable'),
                        (FakeMedia(answer={'walls': []}), 'service_unavailable')):
        access.media = media
        response = client.post('/api/v1/universes/coast/maps/crypt/walls/detect')
        assert response.status_code == 503 and response.json()['error']['code'] == code, (code, response.text)
    stored = client.get('/api/v1/universes/coast/maps/crypt').json()
    assert stored['revision'] == 2 and len(stored['walls']) == len(WALLS)


def test_media_client_sends_the_map_and_reads_the_reasons():
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers['authorization'], json.loads(request.content)))
        return httpx.Response(200, json=PROPOSAL)
    client = MediaMaps('https://media.example', lambda: 'service-token', transport=httpx.MockTransport(handler))
    assert client.detect_walls('user/owner', U, png(64, 64)) == PROPOSAL
    path, auth, body = seen[0]
    assert path == '/api/v1/universe-maps/walls' and auth == 'Bearer service-token'
    assert body['owner_sub'] == 'user/owner' and body['universe_ref'] == 'codex:' + U
    assert base64.b64decode(body['image_base64']) == png(64, 64)

    def refused(reason, status=503):
        return MediaMaps('https://media.example', lambda: 't', transport=httpx.MockTransport(lambda request: httpx.Response(
            status, json={'error': {'code': 'service_unavailable', 'message': 'x', 'details': [{'code': reason}]}})))
    for reason, code in (('provider_unavailable', 'wall_detection_unavailable'), ('provider_busy', 'wall_detection_busy'),
                         ('provider_outdated', 'wall_detection_unavailable'), ('provider_failed', 'service_unavailable'),
                         ('hub_unavailable', 'service_unavailable')):
        with failure(code):
            refused(reason).detect_walls('user/owner', U, png())
    with failure('validation_error'):
        refused('map_image_invalid', 422).detect_walls('user/owner', U, png())
    # La génération de cartes garde son comportement : un 503 reste « service indisponible ».
    with failure('service_unavailable'):
        refused('provider_unavailable').generate_map('user/owner', U, 'x', width=256, height=256)
