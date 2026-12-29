"""CDC « Systèmes de règles multiples », lot 3 : systèmes compatibles d'un univers (SR-6) et rattachement d'un univers en
texte seul dès que rpg-rules publie le module de son système (SR-9)."""
import json
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from rpg_codex.api.app import create_app
from rpg_codex.config import Settings
from rpg_codex.domain.schemas import UniverseCreate, UniversePatch
from tests.test_access import actors, engine, failure, player, setup  # noqa: F401 (fixtures)
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

DND = 'dnd5e-srd-5.2.1'
SF = 'sf2e-player-core'
STARFINDER = {'id': SF, 'name': 'Player Core', 'system_id': 'starfinder', 'system_name': 'Starfinder Second Edition'}


def ok(result):
    assert not result.get('isError'), json.dumps(result.get('structuredContent'))
    return result['structuredContent']


def test_compatible_systems_include_the_universe_edition():
    base = {'id': 'universe/pact', 'owner_sub': 'user/owner', 'name': {'en': 'Pact'}}
    assert UniverseCreate(**base, edition_id=DND).editions == [DND]
    assert UniverseCreate(**base, edition_id=DND, editions=[SF, DND]).editions == [SF, DND]
    assert UniverseCreate(**base, edition_id='text-only', rules_system='Starfinder').editions == ['text-only']
    for editions in ([SF], [DND, DND], [DND, 'text-only'], [], [DND] + [f'e{n}' for n in range(8)]):
        with pytest.raises(ValidationError):
            UniverseCreate(**base, edition_id=DND, editions=editions)


def test_universe_lists_its_systems_for_campaigns(http, actors):
    client, token, access, membership, owner = http
    created = ok(call(client, 'create_universe', {'universe_id': 'universe/pact', 'name': {'en': 'Pact'},
                                                   'edition_id': DND, 'editions': [DND, SF]}))
    assert created['editions'] == [DND, SF]
    # Le hub lit les systèmes compatibles (création de campagne, SR-7), un joueur aussi.
    assert client.get('/api/v1/universes/pact').json()['editions'] == [DND, SF]
    access.link_campaign(owner, 'universe/pact', 'campaign/a')
    assert access.get_universe(player(actors), 'universe/pact', campaign_ref='campaign/a')['editions'] == [DND, SF]
    assert access.get_universe(owner, 'universe/coast')['editions'] == [DND]
    with failure('validation_error'):
        access.update_universe(owner, 'universe/pact', UniversePatch(expected_revision=1, editions=[SF]))
    narrowed = access.update_universe(owner, 'universe/pact', UniversePatch(expected_revision=1, editions=[DND]))
    assert narrowed['editions'] == [DND]


def test_changing_the_edition_replaces_it_among_the_systems(setup):
    access, membership, owner = setup
    access.create_universe(owner, UniverseCreate(id='universe/pact', owner_sub=owner.sub, edition_id='other-1',
                                                 editions=['other-1', SF], name={'en': 'Pact'}))
    moved = access.update_universe(owner, 'universe/pact', UniversePatch(expected_revision=1, edition_id=DND))
    assert moved['editions'] == [DND, SF]
    merged = access.update_universe(owner, 'universe/pact', UniversePatch(expected_revision=2, edition_id=SF))
    assert merged['editions'] == [SF]


def test_archive_round_trip_keeps_the_systems(setup):
    access, membership, owner = setup
    access.create_universe(owner, UniverseCreate(id='universe/pact', owner_sub=owner.sub, edition_id=DND,
                                                 editions=[DND, SF], name={'en': 'Pact'}))
    archive = access.export_archive(owner, 'universe/pact')
    access.update_universe(owner, 'universe/pact', UniversePatch(expected_revision=1, editions=[DND]))
    report = access.import_archive(owner, 'universe/pact', archive, dry_run=True)
    access.import_archive(owner, 'universe/pact', archive, dry_run=False, expected_revisions=report['required_revisions'])
    assert access.get_universe(owner, 'universe/pact')['editions'] == [DND, SF]


def test_text_only_universe_is_attached_as_soon_as_its_module_arrives(setup):
    access, membership, owner = setup
    for slug, declared in (('pact', 'Starfinder'), ('golarion', 'Pathfinder 2e'), ('drift', 'starfinder second edition')):
        access.create_universe(owner, UniverseCreate(id='universe/' + slug, owner_sub=owner.sub, edition_id='text-only',
                                                     rules_system=declared, name={'en': slug}))
    assert access.attach_arrived_rules() == []
    access.rules.arrived.append(STARFINDER)
    attached = access.attach_arrived_rules()
    assert attached == [{'universe_id': 'universe/drift', 'edition_id': SF, 'previous_rules_system': 'starfinder second edition'},
                        {'universe_id': 'universe/pact', 'edition_id': SF, 'previous_rules_system': 'Starfinder'}]
    pact = access.get_universe(owner, 'universe/pact')
    assert (pact['edition_id'], pact['rules_system'], pact['editions'], pact['revision']) == (SF, None, [SF], 2)
    assert access.get_universe(owner, 'universe/golarion')['edition_id'] == 'text-only'  # système toujours absent
    assert access.attach_arrived_rules() == []


def test_ambiguous_or_unreachable_rules_attach_nothing(setup):
    access, membership, owner = setup
    access.create_universe(owner, UniverseCreate(id='universe/pact', owner_sub=owner.sub, edition_id='text-only',
                                                 rules_system='Starfinder', name={'en': 'Pact'}))
    access.rules.arrived += [STARFINDER, {**STARFINDER, 'id': 'sf2e-galaxy-guide', 'name': 'Galaxy Guide'}]
    assert access.attach_arrived_rules() == []  # deux éditions possibles : le créateur choisit (attach_rules_system)
    access.rules.unavailable = True
    with failure('service_unavailable'):
        access.attach_arrived_rules()
    assert access.get_universe(owner, 'universe/pact')['edition_id'] == 'text-only'


def test_service_checks_for_arrived_modules_at_startup(tmp_path):
    class Access:
        calls = 0

        def attach_arrived_rules(self):
            Access.calls += 1
            return []

    (tmp_path / 'jwks.json').write_text('{"keys": []}')
    settings = Settings(data_dir=tmp_path, development=True, issuer='urn:rpg:dev:local', jwks_file=tmp_path / 'jwks.json',
                        rules_origin='http://localhost:9', rules_attach_seconds=30)
    with TestClient(create_app(settings, access_service=Access())):
        deadline = time.monotonic() + 5
        while not Access.calls and time.monotonic() < deadline:
            time.sleep(0.05)
    assert Access.calls == 1
    with pytest.raises(ValueError):
        Settings(rules_attach_seconds=5)


def test_migration_29_gives_existing_universes_their_edition(engine, actors):
    from sqlalchemy import text

    from rpg_codex.domain.access import AccessService
    from rpg_codex.domain.database import migrate
    from rpg_codex.domain.repository import Repository
    from tests.test_access import Membership
    from tests.rules_fixture import RulesFixture
    assert migrate(engine, target_version=28) == 28
    old = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors()
    old.create_universe(owner, UniverseCreate(id='universe/old', owner_sub=owner.sub, edition_id=DND, name={'en': 'Old'}))
    old.create_universe(owner, UniverseCreate(id='universe/two', owner_sub=owner.sub, edition_id=DND, editions=[DND, SF],
                                              name={'en': 'Two'}))
    with engine.begin() as connection:  # universes written before migration 29 carry no systems
        connection.execute(text("UPDATE codex_universe SET editions = NULL WHERE id = 'universe/old'"))
    assert migrate(engine) == 29
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    assert access.get_universe(owner, 'universe/old')['editions'] == [DND]
    assert access.get_universe(owner, 'universe/two')['editions'] == [DND, SF]
