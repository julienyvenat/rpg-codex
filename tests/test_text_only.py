"""CDC « Créer un univers par chat », lot 8 : univers sur un système absent (texte seul) puis rattachement du système."""
import json

import pytest
from pydantic import ValidationError

from rpg_codex.domain.schemas import EntityCreate, UniverseCreate, UniversePatch
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401 (fixtures)
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

U = 'universe/pact'
STARFINDER = 'Starfinder'


def ok(result):
    assert not result.get('isError'), json.dumps(result.get('structuredContent'))
    return result['structuredContent']


def error(result):
    assert result.get('isError'), result
    return result['structuredContent']['error']


def test_text_only_requires_a_named_system_and_only_then():
    base = {'id': U, 'owner_sub': 'user/owner', 'name': {'en': 'Pact Worlds'}}
    assert UniverseCreate(**base, edition_id='text-only', rules_system='  Starfinder ').rules_system == STARFINDER
    for value in ({'edition_id': 'text-only'}, {'edition_id': 'text-only', 'rules_system': ' '},
                  {'edition_id': 'dnd5e-srd-5.2.1', 'rules_system': STARFINDER}):
        with pytest.raises(ValidationError):
            UniverseCreate(**base, **value)


def test_starfinder_universe_by_chat_then_late_attachment(http, actors):
    client, token, access, membership, owner = http
    editions = ok(call(client, 'list_rule_editions', {'lang': 'fr'}))
    assert editions['text_only_edition'] == 'text-only'
    assert {row['id']: row['text_only'] for row in editions['items']} == {'dnd5e-srd-5.2.1': False, 'text-only': True}
    refused = error(call(client, 'create_universe', {'universe_id': U, 'name': {'en': 'Pact Worlds'}, 'edition_id': 'text-only'}))
    assert refused['code'] == 'validation_error' and 'rules_system' in json.dumps(refused['details'])
    universe = ok(call(client, 'create_universe', {'universe_id': U, 'name': {'en': 'Pact Worlds', 'fr': 'Mondes du Pacte'},
                                                    'edition_id': 'text-only', 'rules_system': STARFINDER,
                                                    'conversation_id': 'conv-sf'}))
    assert (universe['edition_id'], universe['rules_system'], universe['revision']) == ('text-only', STARFINDER, 1)
    for slug in ('captain', 'android'):
        ok(call(client, 'create_entity', {'universe_id': U, 'entity': {
            'id': 'npc/' + slug, 'universe_id': U, 'type': 'npc', 'name': {'en': slug.title()}, 'data': {}}}))
    # Pas de règles à relier tant que le système est absent : une référence de règles est refusée.
    linked = error(call(client, 'create_entity', {'universe_id': U, 'entity': {
        'id': 'npc/goblin', 'universe_id': U, 'type': 'npc', 'name': {'en': 'Goblin'},
        'data': {'stat_block': {'base': {'ref': 'rules:monster/goblin', 'edition_id': 'dnd5e-srd-5.2.1'}}}}}))
    assert linked['code'] == 'validation_error'
    # Les joueurs et la table voient le système déclaré (pour le signalement « règles absentes »).
    access.link_campaign(owner, U, 'campaign/a')
    seen = access.get_universe(player(actors), U, campaign_ref='campaign/a')
    assert (seen['edition_id'], seen['rules_system']) == ('text-only', STARFINDER)
    assert client.get('/api/v1/universes/pact').json()['rules_system'] == STARFINDER

    # Rattachement tardif : seulement vers une édition avec règles connue de rpg-rules, et avec la bonne révision.
    for edition, issue in (('text-only', 'text_only_target'), ('starfinder-2e', 'unknown_edition')):
        failed = error(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': edition, 'expected_revision': 1}))
        assert failed['code'] == 'validation_error' and failed['details'][0]['issue'] == issue
    assert error(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': 'dnd5e-srd-5.2.1',
                                                      'expected_revision': 9}))['details'][0]['issue'] == 'stale_revision'
    access.rules.unavailable = True
    assert error(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': 'dnd5e-srd-5.2.1',
                                                      'expected_revision': 1}))['code'] == 'service_unavailable'
    access.rules.unavailable = False
    with failure('forbidden'):
        access.attach_rules_system(player(actors), U, 'dnd5e-srd-5.2.1', 1, campaign_ref='campaign/a')
    attached = ok(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': 'dnd5e-srd-5.2.1',
                                                       'expected_revision': 1, 'conversation_id': 'conv-sf'}))
    assert attached['previous_rules_system'] == STARFINDER
    assert (attached['universe']['edition_id'], attached['universe'].get('rules_system'), attached['universe']['revision']) == (
        'dnd5e-srd-5.2.1', None, 2)
    assert [row['id'] for row in attached['to_link']] == ['npc/android', 'npc/captain']
    # Les PNJ se relient maintenant aux règles du système rattaché.
    ok(call(client, 'create_entity', {'universe_id': U, 'entity': {
        'id': 'npc/goblin', 'universe_id': U, 'type': 'npc', 'name': {'en': 'Goblin'},
        'data': {'stat_block': {'base': {'ref': 'rules:monster/goblin', 'edition_id': 'dnd5e-srd-5.2.1'}}}}}))
    again = error(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': 'dnd5e-srd-5.2.1', 'expected_revision': 2}))
    assert again['code'] == 'conflict' and again['details'][0]['issue'] == 'not_text_only'
    provenance = ok(call(client, 'get_provenance', {'universe_id': U, 'resource_id': U}))['provenance']
    assert provenance['updated']['origin'] == 'ai' and provenance['updated']['conversation_id'] == 'conv-sf'


def test_update_keeps_edition_and_declared_system_consistent(setup):
    access, membership, owner = setup
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id='text-only', rules_system=STARFINDER,
                                                 name={'en': 'Pact'}))
    renamed = access.update_universe(owner, U, UniversePatch(expected_revision=1, rules_system='Starfinder 2e'))
    assert renamed['rules_system'] == 'Starfinder 2e'
    with failure('validation_error'):
        access.update_universe(owner, U, UniversePatch(expected_revision=2, edition_id='dnd5e-srd-5.2.1', rules_system='Other'))
    with failure('validation_error'):
        access.update_universe(owner, 'universe/coast', UniversePatch(expected_revision=1, rules_system=STARFINDER))
    # Quitter « texte seul » par la mise à jour oublie le système déclaré ; y revenir exige de le nommer.
    left = access.update_universe(owner, U, UniversePatch(expected_revision=2, edition_id='dnd5e-srd-5.2.1'))
    assert (left['edition_id'], left['rules_system']) == ('dnd5e-srd-5.2.1', None)
    with failure('validation_error'):
        access.update_universe(owner, U, UniversePatch(expected_revision=3, edition_id='text-only'))
    back = access.update_universe(owner, U, UniversePatch(expected_revision=3, edition_id='text-only', rules_system=STARFINDER))
    assert back['rules_system'] == STARFINDER


def test_archive_round_trip_keeps_the_declared_system(setup):
    access, membership, owner = setup
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id='text-only', rules_system=STARFINDER,
                                                 name={'en': 'Pact'}))
    archive = access.export_archive(owner, U)
    access.update_universe(owner, U, UniversePatch(expected_revision=1, rules_system='Changed'))
    report = access.import_archive(owner, U, archive, dry_run=True)
    access.import_archive(owner, U, archive, dry_run=False, expected_revisions=report['required_revisions'])
    assert access.get_universe(owner, U)['rules_system'] == STARFINDER


@pytest.mark.skipif(not __import__('os').environ.get('CODEX_TEST_RULES_URL'), reason='Set CODEX_TEST_RULES_URL for the real rules service')
def test_real_rules_lists_text_only_and_validates_the_attached_edition(setup):
    import os
    from rpg_codex.core.rules import RulesProvider
    access, membership, owner = setup
    access.rules = RulesProvider(os.environ['CODEX_TEST_RULES_URL'], development=True)
    editions = {row['id']: row for row in access.rule_editions(owner, lang='fr')['items']}
    assert editions['text-only']['text_only'] is True and editions['text-only']['name'].startswith('Texte seul')
    assert editions['dnd5e-srd-5.2.1']['text_only'] is False and editions['dnd5e-srd-5.2.1']['name'] != 'dnd5e-srd-5.2.1'
    access.create_universe(owner, UniverseCreate(id=U, owner_sub=owner.sub, edition_id='text-only', rules_system=STARFINDER,
                                                 name={'en': 'Pact'}))
    with failure('validation_error'):
        access.attach_rules_system(owner, U, 'starfinder-1e', 1)
    attached = access.attach_rules_system(owner, U, 'dnd5e-srd-5.2.1', 1)
    assert attached['universe']['edition_id'] == 'dnd5e-srd-5.2.1'


def test_late_attachment_is_undoable_and_waits_after_a_hand_correction(http):
    client, token, access, membership, owner = http
    ok(call(client, 'create_universe', {'universe_id': U, 'name': {'en': 'Pact Worlds'}, 'edition_id': 'text-only',
                                         'rules_system': STARFINDER, 'conversation_id': 'conv-sf'}))
    ok(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': 'dnd5e-srd-5.2.1', 'expected_revision': 1,
                                            'conversation_id': 'conv-sf'}))
    ok(call(client, 'undo_conversation_writes', {'universe_id': U, 'request': {'conversation_id': 'conv-sf'}}))
    back = client.get('/api/v1/universes/pact').json()
    assert (back['edition_id'], back['rules_system']) == ('text-only', STARFINDER)
    # Univers corrigé à la main dans le Studio : le rattachement par l'IA attend le créateur.
    assert client.patch('/api/v1/universes/pact', json={'expected_revision': back['revision'],
                                                        'name': {'en': 'Pact Worlds (mine)'}}).status_code == 200
    held = ok(call(client, 'attach_rules_system', {'universe_id': U, 'edition_id': 'dnd5e-srd-5.2.1',
                                                   'expected_revision': back['revision'] + 1, 'conversation_id': 'conv-sf'}))
    assert held['pending_change']['status'] == 'pending' and held['universe']['edition_id'] == 'text-only'
