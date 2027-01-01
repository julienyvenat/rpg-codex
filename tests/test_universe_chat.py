"""CDC « Créer un univers par chat », lots 3 à 5 (§13) : tableau de bord (bilan et manques identiques quelle que soit
l'IA), liste de tâches qui lance la préparation, avant / après en attente jusqu'au choix du créateur, annulation des
dernières écritures d'une conversation."""
import json

import pytest

import tests.test_mcp_authoring as authoring
from rpg_codex.domain import dashboard
from rpg_codex.domain.database import migrate
from rpg_codex.domain.models import UniverseTask
from rpg_codex.domain.pending import PendingDecision, UndoRequest
from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, RelationCreate, UniverseCreate
from rpg_codex.domain.tasks import TaskLaunch, TaskReport
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup  # noqa: F401 (fixtures)
from tests.test_mcp import call
from tests.test_mcp_authoring import CONV, build_universe, error, ok, text
from tests.test_rest import http  # noqa: F401 (fixture)

ISLAND = 'universe/island'
CR = {'goblin': 0.25, 'ogre': 2.0, 'dragon': 7.0}


class CRRules(RulesFixture):
    """Créatures de rules avec leur facteur de puissance (`cr_value`), comme le vrai rpg-rules."""
    def load(self, reference):
        loaded = super().load(reference)
        slug = reference['ref'].rsplit('/', 1)[1]
        if reference['ref'].startswith('rules:monster/') and slug in CR:
            loaded['schema']['properties']['cr_value'] = {'type': 'number'}
            for entity in loaded['entities'].values():
                entity['data']['cr_value'] = CR[slug]
        return loaded


@pytest.fixture(autouse=True)
def clear_cr_cache():
    dashboard._CR_CACHE.clear()
    yield
    dashboard._CR_CACHE.clear()


def item(universe, type, slug, data=None, **fields):
    return EntityCreate(**{'id': f'{type}/{slug}', 'universe_id': universe, 'type': type, 'name': {'en': slug.title(), 'fr': slug.title()},
                           'data': data or {}, **fields})


def link(universe, slug, source, target, kind):
    return RelationCreate(id='relation/' + slug, universe_id=universe, source_id=source, target_id=target, kind=kind)


def monster(slug, count=1):
    return {'rules_ref': {'ref': 'rules:monster/' + slug, 'edition_id': 'dnd5e-srd-5.2.1'}, 'count': count}


def codes(board, entity_id=None):
    return [gap['code'] for gap in board['gaps'] if entity_id is None or gap['entity_id'] == entity_id]


def normalized(board, universe_id):
    """Le tableau de bord sans ce qui nomme l'univers lui-même (comparaison de deux univers au contenu identique)."""
    text_value = json.dumps({key: value for key, value in board.items() if key not in ('universe_id', 'fingerprint', 'name')})
    return json.loads(text_value.replace(universe_id, 'universe/X'))


# ---------- Lot 3 : tableau de bord ----------

def test_dashboard_is_the_same_whoever_wrote_the_universe_and_wherever_it_is_read(http):
    client, token, access, membership, owner = http
    access.rules = CRRules()
    build_universe(client)  # écrit par « une IA » via les outils MCP, dans l'ordre du guide
    ok(authoring.create(client, authoring.entity('encounter', 'wreckers', {'scene_id': 'scene/dock', 'position': 0,
                                                                           'creatures': [monster('ogre', 2)]})))
    # Le même contenu, écrit par un autre chemin (Studio, à la main) et dans un autre ordre.
    other = 'universe/brume-copy'
    access.create_universe(owner, UniverseCreate(id=other, owner_sub=owner.sub, edition_id='dnd5e-srd-5.2.1',
                                                 name={'en': 'Mist Isles', 'fr': 'Îles des Brumes'}, description=text('Foggy archipelago')))
    priority = {'location': 0, 'lore': 0, 'calendar': 0, 'faction': 1, 'item': 1, 'ability': 1, 'race': 1, 'npc': 2,
                'scenario': 3, 'act': 4, 'scene': 5, 'encounter': 6}
    rows = sorted(access.repository.raw_list_entities(authoring.U), key=lambda row: (priority[row.type], [-ord(c) for c in row.id]))
    for row in rows:
        access.create_entity(owner, EntityCreate(**{**{key: getattr(row, key) for key in EntityCreate.model_fields}, 'universe_id': other}))
    for row in access.repository.raw_list_relations(authoring.U):
        access.create_relation(owner, link(other, row.id.split('/')[1], row.source_id, row.target_id, row.kind))

    via_mcp = ok(call(client, 'get_universe_dashboard', {'universe_id': authoring.U}))
    via_rest = client.get('/api/v1/universes/brume/dashboard').json()
    assert via_mcp == via_rest == access.universe_dashboard(owner, authoring.U) | {}  # chat et Studio : même calcul
    assert ok(call(client, 'get_universe_dashboard', {'universe_id': authoring.U}))['fingerprint'] == via_mcp['fingerprint']
    copy = client.get('/api/v1/universes/brume-copy/dashboard').json()
    assert normalized(copy, other) == normalized(via_mcp, authoring.U)

    # Valeurs attendues des règles publiées : 1 scène (30 min) + 1 rencontre (30 min) = ~1 h ; ogre FP 2 → niveau 2.
    assert via_mcp['duration']['minutes'] == 60 and via_mcp['duration']['label']['fr'] == '~1 h de partie'
    assert via_mcp['level']['status'] == 'known' and via_mcp['level']['label']['fr'] == 'niveau 2'
    assert via_mcp['complexity']['level'] == 'simple' and via_mcp['complexity']['label']['fr'] == 'simple'
    assert via_mcp['summary']['fr'].startswith('~1 h de partie, complexité simple, niveau 2 ;')
    assert via_mcp['rules']['duration']['scene_minutes'] == 30 and 'location.no_npc' in via_mcp['rules']['gaps']['codes']


def test_dashboard_rules_gaps_duration_level_and_access(setup, actors):
    access, membership, owner = setup
    access.rules = CRRules()
    U = ISLAND
    access.create_entity(owner, item(U, 'location', 'trouville', {'population': 800}))
    board = access.universe_dashboard(owner, U)
    # « Trouville n'a ni PNJ, ni guilde » : un lieu habité appelle des PNJ et une faction.
    assert codes(board, 'location/trouville') == ['location.no_npc', 'location.no_faction', 'location.no_description']
    message = next(gap['message'] for gap in board['gaps'] if gap['code'] == 'location.no_npc')
    assert message == {'en': 'Trouville has no NPC.', 'fr': 'Trouville n’a aucun PNJ.'}
    assert codes(board, U)[:3] == ['universe.no_npc', 'universe.no_scenario', 'universe.no_faction']
    assert board['duration']['minutes'] == 0 and board['level']['status'] == 'no_encounter'
    assert board['gaps'][0]['severity'] == 'important' and board['gap_counts']['important'] == 3

    # Une guilde dans un quartier de la ville et un PNJ dans la ville comblent ces manques.
    access.create_entity(owner, item(U, 'location', 'docks', body={'en': 'Wharves'}))
    access.create_relation(owner, link(U, 'city-docks', 'location/trouville', 'location/docks', 'contains'))
    access.create_entity(owner, item(U, 'faction', 'guild', {'purpose': {'en': 'Thieves'}}))
    access.create_relation(owner, link(U, 'guild-docks', 'faction/guild', 'location/docks', 'located_in'))
    access.create_entity(owner, item(U, 'npc', 'mara', {'role': {'en': 'Fence'}}))
    access.create_relation(owner, link(U, 'mara-town', 'npc/mara', 'location/trouville', 'located_in'))
    access.create_relation(owner, link(U, 'mara-guild', 'npc/mara', 'faction/guild', 'member_of'))
    board = access.universe_dashboard(owner, U)
    assert codes(board, 'location/trouville') == ['location.no_description']
    assert not codes(board, 'npc/mara') and not codes(board, 'faction/guild')

    # Durée : 1 scène (30) + 2 rencontres (2 × 30) + 1 indice (5) = 95 min → ~1 h 30 ; niveau 1 (gobelin) à 2 (ogre).
    access.create_entity(owner, item(U, 'scenario', 'heist', {'summary': {'en': 'Steal'}}))
    access.create_entity(owner, item(U, 'act', 'one', {'scenario_id': 'scenario/heist', 'position': 0}))
    access.create_entity(owner, item(U, 'scene', 'vault', {'act_id': 'act/one', 'position': 0, 'location_id': 'location/docks',
                                                           'npc_ids': ['npc/mara'], 'objective': {'en': 'Open it'}}))
    access.create_entity(owner, item(U, 'scene', 'escape', {'act_id': 'act/one', 'position': 1}))
    access.create_entity(owner, item(U, 'scene', 'ambush', {'act_id': 'act/one', 'position': 2}))
    vault = access.get_entity(owner, U, 'scene/vault', bilingual=True)
    access.update_entity(owner, U, 'scene/vault', EntityPatch(expected_revision=vault['revision'], data={
        **vault['data'], 'issues': [{'id': 'run', 'text': {'en': 'Run'}, 'next_scene_id': 'scene/escape'},
                                    {'id': 'fight', 'text': {'en': 'Fight'}, 'next_scene_id': 'scene/ambush'}]}))
    access.create_entity(owner, item(U, 'encounter', 'guards', {'scene_id': 'scene/vault', 'position': 0, 'creatures': [monster('goblin', 4)]}))
    access.create_entity(owner, item(U, 'encounter', 'brute', {'scene_id': 'scene/vault', 'position': 1, 'creatures': [monster('ogre')]}))
    access.create_entity(owner, item(U, 'clue', 'key', {'scene_id': 'scene/vault', 'position': 2, 'text': {'en': 'A key'}}))
    board = access.universe_dashboard(owner, U)
    assert board['duration']['scenarios'][0]['minutes'] == 95 + 2 * 30  # trois scènes : 95 + 30 + 30
    assert board['duration']['minutes'] == 150 and board['duration']['label'] == {'en': '~2 h 30 of play', 'fr': '~2 h 30 de partie'}
    assert board['level']['min'] == 1 and board['level']['max'] == 2 and board['level']['status'] == 'known'
    assert board['level']['label']['fr'] == 'niveau 1–2'
    assert board['complexity']['factors']['branches'] == 1
    # score = 3 scènes + 2 × 1 embranchement + 1 faction + (1 PNJ + 2 lieux + 1 indice) // 2 + 4 liens // 4 = 9 → simple
    assert board['complexity']['score'] == 9 and board['complexity']['level'] == 'simple'
    assert 'scene.no_outcome' in codes(board, 'scene/escape') and 'scene.no_outcome' not in codes(board, 'scene/vault')

    # rules indisponible : le reste du bilan est calculé, le niveau dit pourquoi il manque.
    dashboard._CR_CACHE.clear()
    access.rules.unavailable = True
    board = access.universe_dashboard(owner, U)
    assert board['level']['status'] == 'rules_unavailable' and board['duration']['minutes'] == 150

    # Vue MJ complète seulement : un joueur de la campagne n'y a pas accès.
    with failure('forbidden'):
        access.universe_dashboard(player(actors, 'b'), U, campaign_ref='campaign/b')
    with failure('not_found'):
        access.universe_dashboard(actors('user/stranger'), U)


# ---------- Lot 4 : liste de tâches ----------

def agent(actors):
    return actors('service/gm-agents', scopes=['codex:prepare'], campaigns={})


def tasks(access, owner, universe):
    return {(row['kind'], row['target_id']): row['state'] for row in access.universe_tasks(owner, universe)['items']}


def test_task_list_triggers_preparation_and_npc_identity_and_follows_progress(http, actors):
    client, token, access, membership, owner = http
    build_universe(client)
    U = authoring.U
    listed = ok(call(client, 'get_universe_tasks', {'universe_id': U}))
    states = {(row['kind'], row['target_id']): row['state'] for row in listed['items']}
    # Créer par le chat un PNJ, un lieu ou une scène met aussitôt sa tâche en file (UC-18).
    assert states[('npc_portrait', 'npc/keeper')] == states[('npc_voice', 'npc/keeper')] == 'queued'
    assert states[('location_image', 'location/trouville')] == states[('location_image', 'location/lighthouse')] == 'queued'
    assert states[('scene_preparation', 'scene/dock')] == 'queued'
    assert states[('art_direction', U)] == 'queued'  # fiche et planche de référence, dès la création (DAU-9)
    # Le lieu de la scène, placé sur aucune carte, est une carte à construire (cartes 3D, lot 3, DC-15) : sans file.
    assert [key for key in states if key[0] == 'map_3d'] == [('map_3d', 'location/trouville')]
    assert states[('map_3d', 'location/trouville')] == 'todo'
    assert listed['totals']['npc_portrait']['queued'] == 1 and listed['count'] == 7

    worker = agent(actors)
    queue = access.task_queue(worker, limit=200)['items']
    mine = [row for row in queue if row['universe_id'] == U]
    assert {(row['kind'], row['target_id']) for row in mine} == {('npc_portrait', 'npc/keeper'), ('npc_voice', 'npc/keeper'),
        ('location_image', 'location/trouville'), ('location_image', 'location/lighthouse'), ('art_direction', U)}
    assert access.preparation_queue(worker, limit=200)['items']  # la scène suit la file de préparation existante
    material = access.task_material(worker, U, 'npc_portrait', 'npc/keeper')
    assert material['target']['id'] == 'npc/keeper' and material['related'][0]['id'] == 'race/tidefolk'
    revision = material['task']['revision']

    access.report_universe_task(worker, U, 'npc_portrait', 'npc/keeper', TaskReport(request_revision=revision, status='in_progress'))
    assert tasks(access, owner, U)[('npc_portrait', 'npc/keeper')] == 'in_progress'
    done = access.report_universe_task(worker, U, 'npc_portrait', 'npc/keeper', TaskReport(
        request_revision=revision, status='ready', result={'assets': [{'ref': 'media:asset/abc', 'role': 'candidate'}]}))
    assert done['status'] == 'ready' and not done['pending']
    access.report_universe_task(worker, U, 'npc_voice', 'npc/keeper', TaskReport(request_revision=1, status='error',
                                                                                  error_code='provider-unavailable'))
    states = tasks(access, owner, U)
    assert states[('npc_portrait', 'npc/keeper')] == 'ready' and states[('npc_voice', 'npc/keeper')] == 'error'
    assert ('npc_voice', 'npc/keeper') not in {(row['kind'], row['target_id']) for row in access.task_queue(worker, limit=200)['items']}

    # « Lancer » remet en file ce qui est à faire ou en erreur, jamais ce qui est prêt (sauf redo_ready).
    launched = ok(call(client, 'launch_universe_tasks', {'universe_id': U}))['launched']
    assert {'kind': 'npc_voice', 'target_id': 'npc/keeper'} in launched
    assert {'kind': 'npc_portrait', 'target_id': 'npc/keeper'} not in launched
    assert tasks(access, owner, U)[('npc_voice', 'npc/keeper')] == 'queued'
    redo = client.post('/api/v1/universes/brume/tasks/launch', json={'kinds': ['npc_portrait'], 'redo_ready': True}).json()
    assert redo['launched'] == [{'kind': 'npc_portrait', 'target_id': 'npc/keeper'}]
    # Un rapport sur une ancienne demande ne clôt pas la nouvelle.
    stale = access.report_universe_task(worker, U, 'npc_portrait', 'npc/keeper', TaskReport(request_revision=revision, status='ready'))
    assert stale['pending']

    # Supprimer un élément retire ses tâches ; l'agent seul lit la file (jamais un humain, même avec le scope).
    ok(authoring.create(client, authoring.entity('npc', 'ghost')))
    ok(call(client, 'delete_entity', {'universe_id': U, 'entity_id': 'npc/ghost', 'expected_revision': 1}))
    assert ('npc_portrait', 'npc/ghost') not in tasks(access, owner, U)
    with failure('forbidden'):
        access.task_queue(actors('user/owner', scopes=['codex:read', 'codex:prepare']))
    with failure('forbidden'):
        access.universe_tasks(player(actors), 'universe/coast', campaign_ref='campaign/a')
    assert error(call(client, 'get_task_queue', {}))['code'] == 'forbidden'


def test_migration_12_puts_existing_npcs_and_locations_in_the_task_queue(engine, actors):
    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.repository import Repository
    from sqlmodel import Session, select
    assert migrate(engine, target_version=11) == 11
    old = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors()
    old.create_universe(owner, UniverseCreate(id='universe/old', owner_sub=owner.sub, edition_id='dnd5e-srd-5.2.1', name={'en': 'Old'}))
    old.create_entity(owner, item('universe/old', 'npc', 'mara'))
    old.create_entity(owner, item('universe/old', 'location', 'port'))
    old.create_entity(owner, item('universe/old', 'lore', 'myth'))
    assert migrate(engine) == 35
    with Session(engine) as session:
        rows = {(row.kind, row.target_id, row.reason) for row in session.exec(select(UniverseTask))}
    assert rows == {('npc_portrait', 'npc/mara', 'migration'), ('npc_voice', 'npc/mara', 'migration'),
                    ('location_image', 'location/port', 'migration')}


# ---------- Lot 5 : avant / après et annulation ----------

def test_ai_change_to_a_hand_corrected_element_waits_for_the_creator(http, actors):
    client, token, access, membership, owner = http
    build_universe(client)
    U = authoring.U
    # Écrit par l'IA, l'élément reste modifiable directement par l'IA (confirmation jamais bloquante, UC-6).
    direct = ok(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'location/lighthouse', 'conversation_id': CONV,
                                               'patch': {'expected_revision': 1, 'body': text('A tall tower')}}))
    assert direct['revision'] == 2 and 'pending_change' not in direct
    # Corrigé à la main dans le Studio : la modification suivante de l'IA attend le créateur (UC-8).
    assert client.patch('/api/v1/universes/brume/entities/race/tidefolk',
                        json={'expected_revision': 1, 'body': text('Corrected by hand')}).status_code == 200
    proposal = ok(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'race/tidefolk', 'conversation_id': CONV,
                                                 'patch': {'expected_revision': 2, 'body': text('Rewritten by the AI')}}))
    assert proposal['revision'] == 2 and proposal['body'] == text('Corrected by hand')
    assert proposal['pending_change']['status'] == 'pending' and proposal['pending_change']['message']['fr']
    assert client.get('/api/v1/universes/brume/entities/race/tidefolk?view=bilingual').json()['body'] == text('Corrected by hand')
    # Une proposition invalide est refusée comme une écriture directe : rien n'est mis en attente.
    refused = error(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'race/tidefolk', 'conversation_id': CONV,
                                                   'patch': {'expected_revision': 2, 'data': {'homeland_id': 'npc/keeper'}}}))
    assert refused['code'] == 'validation_error' and refused['details'][0]['issue'] == 'wrong_reference_type'

    page = client.get('/api/v1/universes/brume/pending-changes').json()
    assert page['total'] == 1
    change = page['items'][0]
    assert change['before']['body'] == text('Corrected by hand') and change['after']['body'] == text('Rewritten by the AI')
    assert change['conversation_id'] == CONV and not change['stale'] and change['type'] == 'race'
    assert ok(call(client, 'list_pending_changes', {'universe_id': U}))['items'][0]['id'] == change['id']

    # Le créateur garde sa version : rien ne change.
    slug = change['id'].split('/')[1]
    kept = client.post(f'/api/v1/universes/brume/pending-changes/{slug}/decision', json={'decision': 'reject'}).json()
    assert kept['status'] == 'rejected'
    assert client.post(f'/api/v1/universes/brume/pending-changes/{slug}/decision', json={'decision': 'accept'}).status_code == 409
    assert access.get_entity(owner, U, 'race/tidefolk', bilingual=True)['body'] == text('Corrected by hand')

    # Nouvelle proposition, confirmée : appliquée telle que validée, provenance « ai » de la conversation.
    proposal = ok(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'race/tidefolk', 'conversation_id': CONV,
                                                 'patch': {'expected_revision': 2, 'body': text('Second AI text')}}))
    newer = ok(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'race/tidefolk', 'conversation_id': CONV,
                                              'patch': {'expected_revision': 2, 'body': text('Third AI text')}}))
    superseded = client.get('/api/v1/universes/brume/pending-changes?status=superseded').json()['items']
    assert [row['id'] for row in superseded] == [proposal['pending_change']['id']]
    slug = newer['pending_change']['id'].split('/')[1]
    accepted = client.post(f'/api/v1/universes/brume/pending-changes/{slug}/decision', json={'decision': 'accept'}).json()
    assert accepted['status'] == 'accepted' and accepted['current_revision'] == 3
    assert access.get_entity(owner, U, 'race/tidefolk', bilingual=True)['body'] == text('Third AI text')
    provenance = access.get_provenance(owner, U, 'race/tidefolk')['provenance']
    assert provenance['updated']['origin'] == 'ai' and provenance['updated']['conversation_id'] == CONV

    # Une proposition devenue obsolète (corrigée à la main entre-temps) ne peut plus qu'être refusée.
    client.patch('/api/v1/universes/brume/entities/lore/origins', json={'expected_revision': 1, 'body': text('By hand')})
    waiting = ok(call(client, 'delete_entity', {'universe_id': U, 'entity_id': 'lore/origins', 'expected_revision': 2,
                                                'conversation_id': CONV}))
    assert waiting['deleted'] is None and waiting['pending_change']['status'] == 'pending'
    assert access.get_entity(owner, U, 'lore/origins')['revision'] == 2  # rien n'est supprimé
    client.patch('/api/v1/universes/brume/entities/lore/origins', json={'expected_revision': 2, 'body': text('Again')})
    slug = waiting['pending_change']['id'].split('/')[1]
    stale = client.get('/api/v1/universes/brume/pending-changes').json()['items'][0]
    assert stale['stale'] and stale['after'] is None and stale['operation'] == 'delete'
    response = client.post(f'/api/v1/universes/brume/pending-changes/{slug}/decision', json={'decision': 'accept'})
    assert response.status_code == 409 and response.json()['error']['code'] == 'conflict'

    # Seul le créateur (jeton utilisateur, droits d'écriture) décide ; un joueur ne voit rien.
    worker = actors('service/gm-agents', scopes=['codex:read', 'codex:write'], campaigns={'campaign/a': 'gm'})
    with pytest.raises(DomainError):
        access.decide_pending_change(worker, U, 'pending/' + slug, PendingDecision(decision='reject'))
    with failure('not_found'):
        access.list_pending_changes(actors('user/stranger'), U)
    # Le Studio (écriture manuelle) n'est jamais mis en attente.
    assert client.patch('/api/v1/universes/brume/entities/lore/origins',
                        json={'expected_revision': 3, 'body': text('Studio')}).status_code == 200


def test_undo_the_last_writes_of_a_conversation(http, actors):
    client, token, access, membership, owner = http
    build_universe(client)
    U = authoring.U
    other = 'conv-other'
    # Une seconde conversation enrichit l'univers : création, modification, lien, réordonnancement, suppression.
    ok(call(client, 'create_entity', {'universe_id': U, 'conversation_id': other, 'entity': authoring.entity(
        'faction', 'guild', {'purpose': text('Thieves')})}))
    ok(call(client, 'create_relation', {'universe_id': U, 'conversation_id': other, 'relation': {
        'id': 'relation/keeper-guild', 'universe_id': U, 'source_id': 'npc/keeper', 'target_id': 'faction/guild', 'kind': 'member_of'}}))
    ok(call(client, 'update_entity', {'universe_id': U, 'entity_id': 'npc/keeper', 'conversation_id': other,
                                      'patch': {'expected_revision': 1, 'body': text('Now a smuggler')}}))
    ok(call(client, 'create_entity', {'universe_id': U, 'conversation_id': other, 'entity': authoring.entity(
        'scene', 'tower', {'act_id': 'act/arrival', 'position': 1})}))
    ok(call(client, 'reorder_children', {'universe_id': U, 'conversation_id': other, 'request': {
        'parent_id': 'act/arrival', 'child_type': 'scene', 'items': [{'id': 'scene/dock', 'position': 1, 'expected_revision': 1},
                                                                      {'id': 'scene/tower', 'position': 0, 'expected_revision': 1}]}}))
    ok(call(client, 'delete_entity', {'universe_id': U, 'entity_id': 'item/lantern', 'expected_revision': 1, 'conversation_id': other}))

    listed = ok(call(client, 'list_conversation_writes', {'universe_id': U}))
    conversation = next(row for row in listed['items'] if row['conversation_id'] == other)
    assert conversation['undoable'] == 6 and conversation['groups'][0]['writes'][0]['operation'] == 'delete'
    assert conversation['groups'][1]['writes'][0]['operation'] == 'update' and len(conversation['groups'][1]['writes']) == 2

    # Annuler le dernier appel : l'objet supprimé revient, avec son id et sa provenance d'origine.
    undone = ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': other}}))
    assert undone['undone'] == [{'resource_id': 'item/lantern', 'resource_kind': 'entity', 'operation': 'delete'}]
    lantern = access.get_entity(owner, U, 'item/lantern', bilingual=True)
    assert lantern['data']['properties'] == text('Never goes out') and lantern['revision'] == 2
    assert access.get_provenance(owner, U, 'item/lantern')['provenance']['created']['conversation_id'] == CONV

    # Annuler deux appels : l'ordre des scènes est rétabli, puis la scène ajoutée disparaît.
    result = client.post('/api/v1/universes/brume/conversations/undo', json={'conversation_id': other, 'count': 2}).json()
    assert result['groups'] == 2
    assert access.get_entity(owner, U, 'scene/dock')['data']['position'] == 0
    with failure('not_found'):
        access.get_entity(owner, U, 'scene/tower')

    # Un élément modifié depuis à la main bloque l'annulation, qui ne change alors rien.
    keeper = access.get_entity(owner, U, 'npc/keeper', bilingual=True)
    assert keeper['body'] == text('Now a smuggler')
    client.patch('/api/v1/universes/brume/entities/npc/keeper', json={'expected_revision': keeper['revision'], 'body': text('Mine')})
    blocked = error(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': other, 'count': 'all'}}))
    assert blocked['code'] == 'conflict' and blocked['details'][0]['issue'] == 'changed_since'
    assert access.get_entity(owner, U, 'faction/guild')  # rien n'a été défait
    assert ok(call(client, 'list_conversation_writes', {'universe_id': U, 'conversation_id': other}))['items'][0]['undoable'] == 3
    # Les écritures de la première conversation sont intactes ; un inconnu n'annule rien.
    assert access.get_entity(owner, U, 'npc/keeper')['data']['race_id'] == 'race/tidefolk'
    with failure('not_found'):
        access.undo_conversation(actors('user/stranger'), U, UndoRequest(conversation_id=CONV))


def test_hold_also_applies_with_a_campaign_to_co_creators_and_after_a_reorder(setup, actors):
    """Revue indépendante : ni un `campaign_ref` (base sans version), ni un co-créateur, ni un réordonnancement ne
    contournent l'avant / après d'un élément corrigé à la main."""
    access, membership, owner = setup
    U = 'universe/coast'
    ai = access.as_author('ai', 'chat-9')
    access.create_entity(owner, item(U, 'npc', 'mara', body={'en': 'By hand'}))
    held = ai.update_entity(owner, U, 'npc/mara', EntityPatch(expected_revision=1, body={'en': 'AI'}), campaign_ref='campaign/a')
    assert held['pending_change']['status'] == 'pending' and held['body'] == {'en': 'By hand', 'fr': None}

    # Un MJ autorisé à modifier (co-créateur) écrit avec sa campagne : son IA est retenue de même, et il décide.
    access.grant_gm(owner, U, 'user/co-gm', can_edit=True)
    co = actors('user/co-gm', campaigns={'campaign/a': 'gm'})
    proposal = ai.update_entity(co, U, 'npc/mara', EntityPatch(expected_revision=1, body={'en': 'Co AI'}), campaign_ref='campaign/a')
    assert proposal['pending_change']['status'] == 'pending'
    decided = access.decide_pending_change(co, U, proposal['pending_change']['id'], PendingDecision(decision='accept'),
                                           campaign_ref='campaign/a')
    assert decided['status'] == 'accepted' and access.get_entity(owner, U, 'npc/mara')['body']['text'] == 'Co AI'

    # Un réordonnancement par l'IA ne change que la position : la scène corrigée à la main reste protégée.
    from tests.test_scenarios import hierarchy
    from rpg_codex.domain.schemas import ReorderRequest
    hierarchy(access, owner)
    access.update_entity(owner, U, 'scene/dock', EntityPatch(expected_revision=1, body={'en': 'Hand scene'}))
    ai.reorder(owner, U, ReorderRequest(parent_id='act/arrival', child_type='scene',
                                        items=[{'id': 'scene/dock', 'position': 0, 'expected_revision': 2}]))
    assert access.get_provenance(owner, U, 'scene/dock')['provenance']['updated']['origin'] == 'manual'
    after = ai.update_entity(owner, U, 'scene/dock', EntityPatch(expected_revision=3, body={'en': 'AI overwrite'}))
    assert after['pending_change']['status'] == 'pending' and after['body'] == {'en': 'Hand scene', 'fr': None}

    # Annuler est réservé au créateur et aux co-créateurs (jetons utilisateur), jamais à un service délégué.
    access.grant_service(owner, U, 'service/gm-agents', 'campaign/a', ['read', 'write'])
    service = actors('service/gm-agents', scopes=['codex:read', 'codex:write'], campaigns={'campaign/a': 'gm'})
    with failure('forbidden'):
        access.undo_conversation(service, U, UndoRequest(conversation_id='chat-9'), campaign_ref='campaign/a')
