"""Chromium : cartes du Studio (import PNG, placement, glisser-déposer, clavier) et univers en texte seul (lots 6 et 8).

Facultatif : ignoré sans Playwright ni Chromium. Le Studio est servi en boucle locale par l'application réelle ; la session
du navigateur est inscrite côté serveur (comme tests/test_mcp.py), aucun jeton n'est exposé au navigateur."""
import io
import json
import socket
import threading
import time
from uuid import uuid4

import pytest

sync_api = pytest.importorskip('playwright.sync_api')

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image

from rpg_codex.api.app import create_app
from rpg_codex.config import Settings
from rpg_codex.core.sso import SSOSettings, digest
from rpg_codex.domain.schemas import UniverseCreate
from tests.test_access import actors, engine, setup, visible  # noqa: F401 (fixtures)

U = 'universe/coast'


@pytest.fixture
def studio(setup, tmp_path):
    access, membership, owner = setup
    membership.choices = lambda actor, lang='fr': {'items': [{'ref': 'campaign/a', 'label': 'Campagne A', 'role': 'gm'}]}
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid='browser-key', alg='RS256', use='sig')
    jwks = tmp_path / 'browser-jwks.json'
    jwks.write_text(json.dumps({'keys': [public]}))
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen(64)
    origin = 'http://127.0.0.1:%d' % sock.getsockname()[1]
    settings = Settings(data_dir=tmp_path, development=True, issuer='urn:rpg:dev:local', jwks_file=jwks)
    app = create_app(settings, access_service=access,
                     sso_settings=SSOSettings('codex', tmp_path, True, origin, 'http://127.0.0.1:9'))
    now = int(time.time())
    token = jwt.encode(dict(iss='urn:rpg:dev:local', aud='rpg-codex', sub='user/owner', iat=now, nbf=now, exp=now + 600,
                            jti=str(uuid4()), token_use='user', scope=['codex:read', 'codex:write', 'codex:reveal'],
                            roles=['user'], campaigns={'campaign/a': 'gm', 'campaign/b': 'gm'}),
                       key, algorithm='RS256', headers={'kid': 'browser-key', 'typ': 'at+jwt'})
    cookie = 'browser-' + uuid4().hex
    with app.state.sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), token, now + 600))
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    try:
        with sync_api.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except Exception as error:  # pragma: no cover - environnement sans Chromium
                pytest.skip('Chromium unavailable: ' + type(error).__name__)
            context = browser.new_context(viewport={'width': 1400, 'height': 1000})
            context.add_cookies([{'name': app.state.sso.settings.cookie, 'value': cookie, 'url': origin}])
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            yield page, origin, access, owner, errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        sock.close()


def png_file(tmp_path, width=800, height=400):
    path = tmp_path / 'coast.png'
    Image.new('RGB', (width, height), (40, 110, 170)).save(path)
    return path


def open_studio(page, origin, slug='coast'):
    page.goto(origin + '/studio')
    page.locator('#universe').select_option(slug)
    page.get_by_role('button', name='Univers', exact=True).wait_for()


def test_import_png_place_drag_and_nudge_a_location(studio, tmp_path):
    page, origin, access, owner, errors = studio
    access.create_entity(owner, visible('trouville', name={'en': 'Trouville', 'fr': 'Trouville'}))
    open_studio(page, origin)
    page.get_by_role('button', name='Cartes', exact=True).click()
    page.get_by_text('Aucune carte pour le moment.').wait_for()
    page.get_by_label('Nom de la carte').first.fill('Côte')
    page.get_by_label('Image (PNG, JPEG ou WebP, 16 Mio maximum)').set_input_files(str(png_file(tmp_path)))
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/maps/import?lang=en')) as created:
        page.get_by_role('button', name='Importer', exact=True).click()
    assert created.value.status == 201
    card = created.value.json()
    page.get_by_alt_text('Carte Côte').wait_for()
    assert page.get_by_alt_text('Carte Côte').evaluate('img => img.naturalWidth') == 800
    page.get_by_label('Lieu à placer').select_option('location/trouville')
    with page.expect_response(lambda r: r.request.method == 'PUT' and '/places' in r.url) as placed:
        page.get_by_role('button', name='Placer au centre', exact=True).click()
    assert placed.value.status == 200
    pin = page.get_by_role('button', name='Trouville : glisser, ou flèches du clavier, pour déplacer')
    pin.wait_for()
    page.locator('.map-stage').scroll_into_view_if_needed()  # le bouton « Placer au centre » est sous la carte
    stage = page.locator('.map-stage').bounding_box()
    box = pin.bounding_box()
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] - 2)
    page.mouse.down()
    target = (stage['x'] + stage['width'] * 0.25, stage['y'] + stage['height'] * 0.75)
    page.mouse.move(*target, steps=8)
    with page.expect_response(lambda r: r.request.method == 'PUT' and '/places' in r.url) as dragged:
        page.mouse.up()
    assert dragged.value.status == 200
    place = access.get_map(owner, U, card['id'])['places'][0]
    assert abs(place['x'] - 0.25) < 0.02 and abs(place['y'] - 0.75) < 0.02
    # Accessible au clavier : une flèche déplace d'un pour cent.
    page.get_by_role('button', name='Trouville : glisser, ou flèches du clavier, pour déplacer').focus()
    with page.expect_response(lambda r: r.request.method == 'PUT' and '/places' in r.url):
        page.keyboard.press('ArrowRight')
    moved = access.get_map(owner, U, card['id'])
    assert abs(moved['places'][0]['x'] - (place['x'] + 0.01)) < 1e-6 and moved['revision'] == 4
    page.get_by_label('Niveau de la carte').select_option('world')
    with page.expect_response(lambda r: r.request.method == 'PATCH' and '/maps/' in r.url):
        page.get_by_role('button', name='Changer le niveau', exact=True).click()
    page.get_by_text('Carte du monde de la table', exact=False).wait_for()
    assert access.get_map(owner, U, card['id'])['world'] is True
    assert errors == []


def test_draw_a_known_area_that_opens_a_region_map(studio, tmp_path):
    """Carte du monde et voyages, lot 0 : le créateur dessine une zone sur la mappemonde, la dit connue de tous et la relie
    à la carte de la région ; un clic sur la zone ouvre ensuite la région, qui remonte au monde."""
    page, origin, access, owner, errors = studio
    from rpg_codex.domain.maps import MapImport
    image = png_file(tmp_path).read_bytes()
    import base64
    for slug, level, world in (('monde', 'world', True), ('royaume', 'region', False)):
        access.import_map(owner, U, MapImport(id='map/' + slug, name={'en': slug.title(), 'fr': slug.title()}, level=level,
                                              world=world, image_base64=base64.b64encode(image).decode()))
    open_studio(page, origin)
    page.get_by_role('button', name='Cartes', exact=True).click()
    page.get_by_role('button', name='Monde · carte du monde', exact=True).wait_for()
    page.wait_for_load_state('networkidle')  # la liste des cartes n'est plus redessinée
    page.get_by_role('button', name='Monde · carte du monde', exact=True).click()
    page.get_by_role('button', name='Dessiner une zone', exact=True).click()
    page.get_by_role('button', name='Glissez sur la carte…', exact=True).wait_for()
    page.locator('.map-stage').scroll_into_view_if_needed()
    stage = page.locator('.map-stage').bounding_box()
    page.mouse.move(stage['x'] + stage['width'] * 0.1, stage['y'] + stage['height'] * 0.1)
    page.mouse.down()
    page.mouse.move(stage['x'] + stage['width'] * 0.5, stage['y'] + stage['height'] * 0.9, steps=6)
    page.mouse.up()
    page.get_by_label('Nom (en)').fill('Kingdom')
    page.get_by_label('Connue de tous dès le départ').check()
    page.get_by_label('Carte ouverte d’un clic').select_option('map/royaume')
    with page.expect_response(lambda r: r.request.method == 'PUT' and r.url.split('?')[0].endswith('/areas')) as saved:
        page.get_by_role('button', name='Enregistrer les zones', exact=True).click()
    assert saved.value.status == 200, saved.value.text()
    area = access.get_map(owner, U, 'map/monde')['areas'][0]
    assert (area['name']['en'], area['known'], area['map_id']) == ('Kingdom', True, 'map/royaume')
    assert abs(area['c'][0] - 0.1) < 0.02 and abs(area['c'][5] - 0.9) < 0.02
    page.get_by_text('Zones enregistrées.', exact=False).wait_for()
    page.locator('.map-areas polygon').first.click()  # le créateur choisit la zone, puis ouvre sa carte
    page.get_by_role('button', name='Ouvrir la carte liée', exact=True).click()
    page.get_by_role('heading', name='Royaume', exact=True).wait_for()
    page.get_by_role('button', name='↑ Carte parente', exact=True).click()
    page.get_by_role('heading', name='Monde', exact=True).wait_for()
    assert errors == []


def test_text_only_universe_notice_then_attach_a_system(studio):
    page, origin, access, owner, errors = studio
    access.create_universe(owner, UniverseCreate(id='universe/pact', owner_sub=owner.sub, edition_id='text-only',
                                                 rules_system='Starfinder', name={'en': 'Pact Worlds'}))
    open_studio(page, origin, 'pact')
    page.get_by_role('heading', name='Règles absentes · texte seul').wait_for()
    page.get_by_text('Système choisi : Starfinder.', exact=False).wait_for()
    # Le formulaire montre le système déclaré tant que « texte seul » est choisi.
    page.get_by_role('button', name='Modifier l’univers', exact=True).click()
    system = page.get_by_label('Système de règles absent de la plateforme (ex. Starfinder)')
    assert system.input_value() == 'Starfinder' and system.is_visible()
    page.get_by_label('Règles de l’univers').select_option('dnd5e-srd-5.2.1')
    assert not system.is_visible()
    page.once('dialog', lambda dialog: dialog.accept())  # « Quitter ce brouillon sans enregistrer ? »
    page.get_by_role('button', name='Annuler', exact=True).click()
    page.get_by_role('button', name='Rattacher un système de règles', exact=True).click()
    page.get_by_label('Système de règles', exact=True).select_option('dnd5e-srd-5.2.1')
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/attach-rules')) as attached:
        page.get_by_role('button', name='Rattacher', exact=True).click()
    assert attached.value.status == 200
    page.get_by_text('Système rattaché.', exact=False).wait_for()
    universe = access.get_universe(owner, 'universe/pact')
    assert (universe['edition_id'], universe['rules_system']) == ('dnd5e-srd-5.2.1', None)
    assert page.get_by_role('heading', name='Règles absentes · texte seul').count() == 0
    assert errors == []
