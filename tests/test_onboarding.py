"""Lot 4 « Nouvel univers » : points de départ, vérification et prêt à jouer."""
from io import BytesIO
from zipfile import ZipFile

from rpg_codex.domain.onboarding import START_TAG, read_notes
from tests.test_access import actors, engine, setup  # noqa: F401
from tests.test_rest import http  # noqa: F401


def notes_zip(files):
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def zip_post(client, path, payload):
    return client.post(path, content=payload, headers={'Content-Type': 'application/zip'})


def readiness(client, slug):
    r = client.get(f'/api/v1/universes/{slug}/readiness?lang=fr')
    assert r.status_code == 200, r.text
    return r.json()


def new_universe(client, slug, **extra):
    value = {'id': 'universe/' + slug, 'owner_sub': 'user/owner', 'edition_id': 'dnd5e-srd-5.2.1', 'name': {'en': None, 'fr': 'Monde ' + slug}}
    return {**value, **extra}


def test_from_zero_starts_with_name_and_rules_only(http):
    client, *_ = http
    assert client.post('/api/v1/universes', json=new_universe(client, 'zero')).status_code == 201
    state = readiness(client, 'zero')
    assert [(item['key'], item['done']) for item in state['items']] == [
        ('name', True), ('rules', True), ('start_location', False), ('scenario', False)]
    assert state['done'] == 2 and state['total'] == 4 and not state['ready'] and state['launch_url'] is None
    assert state['items'][0]['value'] == 'Monde zero' and state['items'][1]['value'] == 'dnd5e-srd-5.2.1'


def test_example_is_gm_only_namespaced_and_ready_to_play(http):
    client, *_ = http
    r = client.post('/api/v1/universes/from-example', json=new_universe(client, 'demo'))
    assert r.status_code == 201, r.text
    entities = client.get('/api/v1/universes/demo/entities?limit=200').json()['items']
    assert entities and all(row['visibility'] == 'gm' and row['field_visibility'] == {} for row in entities)
    assert all(row['id'].split('/')[1].startswith('demo-') for row in entities)
    assert {row['type'] for row in entities} >= {'location', 'npc', 'faction', 'lore', 'scenario', 'act', 'scene', 'clue'}
    state = readiness(client, 'demo')
    assert state['ready'] and state['done'] == 4
    assert state['items'][2]['value'] == 'location/demo-harbor'
    assert state['launch_url'].endswith('/dashboard?universe=codex%3Auniverse%2Fdemo&edition=dnd5e-srd-5.2.1')
    # A second example universe does not collide with the first one.
    assert client.post('/api/v1/universes/from-example', json=new_universe(client, 'demo-two')).status_code == 201
    assert readiness(client, 'demo-two')['ready']
    assert client.post('/api/v1/universes/from-example', json=new_universe(client, 'demo')).status_code == 409
    assert client.post('/api/v1/universes/from-example', json=new_universe(client, 'other', owner_sub='user/else')).status_code == 403


def test_notes_import_sorts_obsidian_vault_by_folder_and_front_matter(http):
    client, *_ = http
    assert client.post('/api/v1/universes', json=new_universe(client, 'vault')).status_code == 201
    payload = notes_zip({
        'Mon monde/Lieux/Port Lumière.md': '---\ndepart: true\ntags: [Côte, port]\n---\n# Port Lumière\nUn port <script>x</script> [[Phare]].\n',
        'Mon monde/PNJ/Mara.md': 'La guide du port.',
        'Mon monde/Factions/Gardiens.md': '---\ntitle: Gardiens des lanternes\n---\nIls veillent.',
        'Mon monde/Divers/Légende.md': 'Une vieille histoire.',
        'Mon monde/Aventures/La lumière disparue.md': '---\ntype: scénario\n---\nLe phare ne s’allume plus.',
        'Mon monde/Divers/Typé.md': '---\ntype: pnj\nname: Capitaine\n---\n',
        'Mon monde/Objets/Clé.md': 'Une clé de cuivre.',
        'Mon monde/.obsidian/workspace.json': '{}',
        'Mon monde/Lieux/carte.png': 'binary',
    })
    r = zip_post(client, '/api/v1/universes/vault/notes-import?lang=fr', payload)
    assert r.status_code == 200, r.text
    report = r.json()
    assert sorted(report['created']) == ['faction/gardiens', 'item/cle', 'location/port-lumiere', 'lore/legende', 'npc/mara', 'npc/type',
                                         'scenario/la-lumiere-disparue']
    assert report['ignored'] == ['Mon monde/.obsidian/workspace.json', 'Mon monde/Lieux/carte.png']
    port = client.get('/api/v1/universes/vault/entities/location/port-lumiere?view=bilingual').json()
    assert port['name'] == {'en': None, 'fr': 'Port Lumière'} and port['visibility'] == 'gm'
    assert port['body']['fr'] == 'Un port <script>x</script> [[Phare]].'
    assert port['tags'] == ['import-notes', 'cote', 'port', START_TAG]
    faction = client.get('/api/v1/universes/vault/entities/faction/gardiens?view=bilingual').json()
    assert faction['name']['fr'] == 'Gardiens des lanternes'
    assert client.get('/api/v1/universes/vault/entities/npc/type?view=bilingual').json()['name']['fr'] == 'Capitaine'
    assert readiness(client, 'vault')['ready']
    # Re-importing never overwrites: identifiers are suffixed instead.
    again = zip_post(client, '/api/v1/universes/vault/notes-import', notes_zip({'PNJ/Mara.md': 'Autre Mara'})).json()
    assert again['created'] == ['npc/mara-2']


def test_notes_import_rejects_unsafe_archives_and_non_editors(http):
    client, token, *_ = http
    for payload in (b'not a zip', notes_zip({'../evil.md': 'x'}), notes_zip({'/abs.md': 'x'})):
        assert zip_post(client, '/api/v1/universes/coast/notes-import', payload).status_code == 422
    assert client.post('/api/v1/universes/coast/notes-import', content=notes_zip({'a.md': 'x'}),
                       headers={'Content-Type': 'application/json'}).status_code == 422
    client.headers['Authorization'] = 'Bearer ' + token('user/player', campaigns={'campaign/a': 'player'})
    assert zip_post(client, '/api/v1/universes/coast/notes-import?campaign_ref=campaign/a', notes_zip({'a.md': 'x'})).status_code == 403
    assert client.get('/api/v1/universes/coast/readiness?campaign_ref=campaign/a').status_code == 403
    assert client.get('/api/v1/universes/coast/readiness').status_code == 404
    assert client.post('/api/v1/universes/coast/review/gm-only?campaign_ref=campaign/a').status_code == 403


def test_read_notes_limits_and_headings():
    notes, ignored = read_notes(notes_zip({'Sans titre.md': '# Titre trouvé\n\nCorps', '_modeles/x.md': 'y', 'vide.md': ''}))
    assert [(note['name'], note['body'], note['type']) for note in notes] == [('Titre trouvé', 'Corps', 'lore'), ('vide', '', 'lore')]
    assert ignored == ['_modeles/x.md']


def test_start_location_is_unique_and_suggested_from_first_scene(http):
    client, *_ = http
    client.post('/api/v1/universes/from-example', json=new_universe(client, 'pick'))
    harbor = client.get('/api/v1/universes/pick/entities/location/pick-harbor').json()
    assert client.patch('/api/v1/universes/pick/entities/location/pick-harbor',
                        json={'expected_revision': harbor['revision'], 'tags': []}).status_code == 200
    state = readiness(client, 'pick')
    assert not state['ready'] and state['suggested_start_location_id'] == 'location/pick-harbor'
    r = client.put('/api/v1/universes/pick/start-location', json={'location_id': 'location/pick-lighthouse'})
    assert r.status_code == 200 and r.json()['ready'] and r.json()['items'][2]['value'] == 'location/pick-lighthouse'
    r = client.put('/api/v1/universes/pick/start-location', json={'location_id': 'location/pick-coast'})
    starts = [row['id'] for row in client.get(f'/api/v1/universes/pick/entities?tags={START_TAG}').json()['items']]
    assert starts == ['location/pick-coast']
    assert client.put('/api/v1/universes/pick/start-location', json={'location_id': 'npc/pick-mara'}).status_code == 422
    assert client.put('/api/v1/universes/pick/start-location', json={'location_id': 'location/port'}).status_code == 404


def test_all_gm_only_resets_entities_and_relations(http):
    client, *_ = http
    client.post('/api/v1/universes/from-example', json=new_universe(client, 'open'))
    coast = client.get('/api/v1/universes/open/entities/location/open-coast').json()
    client.patch('/api/v1/universes/open/entities/location/open-coast', json={
        'expected_revision': coast['revision'], 'visibility': 'players', 'field_visibility': {'name': 'players'}})
    link = client.get('/api/v1/universes/open/relations/open-coast-harbor').json()
    client.patch('/api/v1/universes/open/relations/open-coast-harbor', json={'expected_revision': link['revision'], 'visibility': 'players'})
    assert readiness(client, 'open')['players_visible'] == 1
    r = client.post('/api/v1/universes/open/review/gm-only')
    assert r.status_code == 200 and r.json() == {'removed': [], 'updated': ['location/open-coast', 'relation/open-coast-harbor']}
    assert readiness(client, 'open')['players_visible'] == 0
    assert client.get('/api/v1/universes/open/relations/open-coast-harbor').json()['visibility'] == 'gm'
    assert client.post('/api/v1/universes/open/review/gm-only').json()['updated'] == []


def test_remove_cascades_scenario_tree_and_cleans_references(http):
    client, *_ = http
    client.post('/api/v1/universes/from-example', json=new_universe(client, 'trim'))
    get = lambda entity: client.get('/api/v1/universes/trim/entities/' + entity).json()
    # Removing a location referenced by a scene and a clue, plus an NPC with a relation.
    r = client.post('/api/v1/universes/trim/review/remove', json={'items': [
        {'id': 'location/trim-lighthouse', 'expected_revision': get('location/trim-lighthouse')['revision']},
        {'id': 'npc/trim-mara', 'expected_revision': get('npc/trim-mara')['revision']}]})
    assert r.status_code == 200, r.text
    assert r.json() == {'removed': ['location/trim-lighthouse', 'npc/trim-mara'],
                        'updated': ['clue/trim-burn-mark', 'scene/trim-harbor', 'scene/trim-lighthouse']}
    assert 'location_id' not in get('scene/trim-lighthouse')['data'] and get('scene/trim-harbor')['data']['npc_ids'] == []
    assert get('clue/trim-burn-mark')['data']['target_entity_ids'] == []
    relations = [row['id'] for row in client.get('/api/v1/universes/trim/relations').json()['items']]
    assert relations == ['relation/trim-coast-harbor']
    # Removing the scenario removes its acts, scenes and clues.
    r = client.post('/api/v1/universes/trim/review/remove', json={'items': [
        {'id': 'scenario/trim-missing-light', 'expected_revision': get('scenario/trim-missing-light')['revision']}]})
    assert r.json()['removed'] == ['act/trim-arrival', 'clue/trim-burn-mark', 'scenario/trim-missing-light',
                                   'scene/trim-harbor', 'scene/trim-lighthouse']
    left = sorted(row['id'] for row in client.get('/api/v1/universes/trim/entities').json()['items'])
    assert left == ['faction/trim-keepers', 'item/trim-copper-key', 'location/trim-coast', 'location/trim-harbor', 'lore/trim-first-lantern']
    state = readiness(client, 'trim')
    assert not state['ready'] and [item['key'] for item in state['items'] if not item['done']] == ['scenario']
    # Stale revisions, unknown or duplicated ids are refused without partial writes.
    coast = get('location/trim-coast')
    assert client.post('/api/v1/universes/trim/review/remove', json={'items': [{'id': 'location/trim-coast', 'expected_revision': coast['revision'] + 1}]}).status_code == 409
    assert client.post('/api/v1/universes/trim/review/remove', json={'items': [
        {'id': 'location/trim-coast', 'expected_revision': coast['revision']}, {'id': 'npc/missing', 'expected_revision': 1}]}).status_code == 404
    assert client.post('/api/v1/universes/trim/review/remove', json={'items': [
        {'id': 'location/trim-coast', 'expected_revision': coast['revision']}] * 2}).status_code == 422
    assert get('location/trim-coast')['revision'] == coast['revision']
    # Removed identifiers stay reserved: a new note import never reuses them.
    report = zip_post(client, '/api/v1/universes/trim/notes-import', notes_zip({'PNJ/trim-mara.md': 'x'})).json()
    assert report['created'] == ['npc/trim-mara-2']
