from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
import pytest
from sqlmodel import select, Session
from tests.test_access import actors, engine, setup, visible, player, failure
from tests.test_archive import zip_records
from rpg_codex.domain.archive import read_zip, parse_markdown, markdown, MAX_FILES
from rpg_codex.domain.models import IndexJob, Universe, Entity, ArchiveExtension
from rpg_codex.domain.schemas import EntityPatch


def snapshot(access):
    with Session(access.repository.engine) as s:
        return {m.__name__: [x.model_dump() for x in s.exec(select(m).order_by(m.id if hasattr(m,'id') else m.resource_key))] for m in (Universe, Entity, IndexJob, ArchiveExtension)}


def test_dryrun_apply_late_error_and_revision_conflict_atomic(setup):
    access, _, owner = setup
    access.create_entity(owner, visible('first'))
    access.create_entity(owner, visible('last'))
    records, _ = read_zip(access.export_archive(owner, 'universe/coast'))
    for r in records:
        if r['kind'] == 'entity':
            r['resource']['body'] = {'en':'EDIT', 'fr':None}
    payload = zip_records(records)
    before = snapshot(access)
    report = access.import_archive(owner, 'universe/coast', payload)
    assert snapshot(access) == before
    with failure('conflict'):
        access.import_archive(owner, 'universe/coast', payload, dry_run=False, expected_revisions={'location/first':1, 'location/last':99})
    assert snapshot(access) == before
    records[-1]['extensions'] = {'nest': {'deep': {'value':float('nan')}}}
    with failure('validation_error'):
        access.import_archive(owner, 'universe/coast', zip_records(records), dry_run=False, expected_revisions=report['required_revisions'])
    assert snapshot(access) == before


def test_extensions_never_change_owner_or_permissions(setup, actors):
    access, _, owner = setup
    access.create_entity(owner, visible())
    records, _ = read_zip(access.export_archive(owner, 'universe/coast'))
    for r in records:
        r['extensions'] = {'owner_sub':'user/attacker', 'campaigns':{'campaign/a':'gm'}, 'scope':['codex:write'], 'roles':['admin'], 'visibility':'players'}
    report = access.import_archive(owner, 'universe/coast', zip_records(records))
    access.import_archive(owner, 'universe/coast', zip_records(records), dry_run=False, expected_revisions=report['required_revisions'])
    with failure('not_found'):
        access.export_archive(actors('user/attacker', campaigns={}), 'universe/coast')
    with failure('forbidden'):
        access.export_archive(player(actors), 'universe/coast', campaign_ref='campaign/a')
    assert access.get_universe(owner, 'universe/coast')['owner_sub'] == owner.sub
    assert access.list_entities(player(actors), 'universe/coast', campaign_ref='campaign/a')['total'] == 0


def test_forged_rules_legal_snapshot_rejected_without_changes(setup):
    access, _, owner = setup
    access.create_entity(owner, visible('wolf', type='npc', data={'stat_block':{'base':{'ref':'rules:monster/wolf','edition_id':'dnd5e-srd-5.2.1'}}}))
    records, _ = read_zip(access.export_archive(owner, 'universe/coast'))
    record = next(r for r in records if r['kind']=='entity')
    record['resource']['sources'][0]['attribution'] = 'FAKE LEGAL TEXT'
    before = snapshot(access)
    with failure('validation_error'):
        access.import_archive(owner, 'universe/coast', zip_records(records), dry_run=False, expected_revisions={'npc/wolf':1})
    assert snapshot(access) == before


def test_export_matrix_and_current_membership(setup, actors):
    access, membership, owner = setup
    gm = actors('user/editor')
    access.grant_gm(owner, 'universe/coast', gm.sub, can_edit=True)
    assert access.export_archive(gm, 'universe/coast', campaign_ref='campaign/a')
    membership.denied.add((gm.sub,'campaign/a'))
    with failure('forbidden'):
        access.export_archive(gm, 'universe/coast', campaign_ref='campaign/a')
    membership.denied.clear()
    machine = actors('service/gm-agents')
    access.grant_service(owner, 'universe/coast', machine.sub, 'campaign/a', ['read'])
    with failure('forbidden'):
        access.export_archive(machine, 'universe/coast', campaign_ref='campaign/a')
    access.grant_service(owner, 'universe/coast', machine.sub, 'campaign/a', ['read','write'])
    assert access.export_archive(machine, 'universe/coast', campaign_ref='campaign/a')
    with failure('not_found'):
        access.export_archive(machine, 'universe/coast', campaign_ref='campaign/b')


def test_zip_file_limit_and_yaml_depth_tags_duplicate_keys(setup):
    access, _, owner = setup
    buffer = BytesIO()
    with ZipFile(buffer,'w',ZIP_DEFLATED) as z:
        for i in range(MAX_FILES+1):
            z.writestr(f'unknown/{i}',b'')
    with failure('validation_error'):
        read_zip(buffer.getvalue())
    records,_ = read_zip(access.export_archive(owner,'universe/coast'))
    value = records[0]
    for _ in range(32):
        value = {'nested':value}
    with failure('validation_error'):
        parse_markdown(markdown('universe', records[0]['resource'], value).encode())
    for snippet in ('extensions: !!map {}','extensions: &x {}','extensions: {a: one, a: two}'):
        doc = markdown('universe', records[0]['resource']).replace('extensions: {}', snippet)
        with failure('validation_error'):
            parse_markdown(doc.encode())


def test_restore_consent_requires_owner_explicit_option(setup, actors):
    access, _, owner = setup
    access.set_embedding_consent(owner,'universe/coast',True)
    access.grant_gm(owner,'universe/coast','user/editor',can_edit=True)
    payload = access.export_archive(owner,'universe/coast')
    access.set_embedding_consent(owner,'universe/coast',False)
    result = access.import_archive(owner,'universe/coast',payload,dry_run=False)
    assert result['consent_restore_skipped']
    assert not access.get_embedding_consent(owner,'universe/coast')['external_allowed']
    before = snapshot(access)
    with failure('not_found'):
        access.import_archive(actors('user/editor'),'universe/coast',payload,dry_run=False,restore_consent=True,campaign_ref='campaign/a')
    assert snapshot(access) == before
    assert not access.get_embedding_consent(owner,'universe/coast')['external_allowed']
    access.import_archive(owner,'universe/coast',payload,dry_run=False,restore_consent=True)
    assert access.get_embedding_consent(owner,'universe/coast')['external_allowed']


@pytest.mark.parametrize('bad_id', [False, 42, [], 'invalid', '../npc/secret'])
def test_malformed_revelation_resource_id_is_validation_error(setup,bad_id):
    access, _, owner = setup
    access.create_entity(owner, visible())
    access.reveal(owner,'universe/coast','location/port','campaign/a',scope='presence')
    before = read_zip(access.export_archive(owner,'universe/coast'))
    records,_ = read_zip(access.export_archive(owner,'universe/coast'))
    next(r for r in records if r['kind']=='revelation')['resource']['resource_id'] = bad_id
    with failure('validation_error'):
        access.import_archive(owner,'universe/coast',zip_records(records),dry_run=False)
    assert read_zip(access.export_archive(owner,'universe/coast')) == before


def test_policy_preview_announces_grants_and_consent_without_writes(setup):
    access, _, owner = setup
    access.create_entity(owner,visible())
    access.grant_gm(owner,'universe/coast','user/editor',can_edit=False)
    access.grant_service(owner,'universe/coast','service/gm-agents','campaign/a',['read'])
    access.set_embedding_consent(owner,'universe/coast',False)
    before = read_zip(access.export_archive(owner,'universe/coast'))
    before_jobs = snapshot(access)
    records,_ = read_zip(access.export_archive(owner,'universe/coast'))
    for r in records:
        if r['kind']=='gm_grant':
            r['resource']['can_edit'] = True
        elif r['kind']=='service_grant':
            r['resource']['operations'] = ['read','write']
        elif r['kind']=='embedding_consent':
            r['resource']['external_allowed'] = True
        if r['kind']=='entity':
            r['extensions'] = {'scope':['codex:write'], 'private':True}
    payload = zip_records(records)
    preview = access.import_archive(owner,'universe/coast',payload)
    changes = {r['kind']:r['change'] for r in preview['policy_changes']}
    assert changes['gm_grant'] == changes['service_grant'] == 'updated'
    assert changes['embedding_consent'] == 'skipped'
    assert next(r for r in preview['extension_changes'] if r['kind']=='entity')['change'] == 'created'
    assert read_zip(access.export_archive(owner,'universe/coast')) == before
    assert snapshot(access) == before_jobs
    explicit = access.import_archive(owner,'universe/coast',payload,restore_consent=True)
    assert next(r for r in explicit['policy_changes'] if r['kind']=='embedding_consent')['change'] == 'updated'
    assert read_zip(access.export_archive(owner,'universe/coast')) == before
    assert snapshot(access) == before_jobs
    applied = access.import_archive(owner,'universe/coast',payload,dry_run=False,restore_consent=True,expected_revisions=explicit['required_revisions'])
    assert applied['policy_changes'] == explicit['policy_changes']
    assert applied['extension_changes'] == explicit['extension_changes']
