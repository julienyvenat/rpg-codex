from io import BytesIO
import stat
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from sqlmodel import Session, select
import pytest

from rpg_codex.domain.access import AccessService
from rpg_codex.domain.archive import BODY_START, BODY_END, MAX_BYTES, markdown, parse_markdown, read_zip
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.models import ArchiveExtension, Entity, IndexJob, Universe
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityPatch, RelationCreate
from rpg_codex.config import Settings
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible
from tests.test_scenarios import hierarchy, story_entity


def zip_records(records, unknown=None):
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for record in records:
            archive.writestr(record["path"], markdown(record["kind"], record["resource"], record["extensions"]))
        if unknown:
            archive.writestr(unknown, "Ignored file")
    return buffer.getvalue()


def populated(setup):
    access, membership, owner = setup
    access.create_entity(owner, visible("port", body={"en": "A port.\n\n", "fr": "Un port.\r\n"}, visibility="players"))
    access.create_entity(owner, visible("ward", body={"fr": "Corps FR seulement\n\n", "en": None}))
    access.create_relation(owner, RelationCreate(id="relation/contains", universe_id="universe/coast", source_id="location/port", target_id="location/ward", kind="contains"))
    access.create_entity(owner, visible("mara", type="npc", data={"role": {"en": "Guide"}}))
    access.create_entity(owner, visible("guild", type="faction", data={"purpose": {"fr": "Protéger le port"}}))
    access.create_relation(owner, RelationCreate(id="relation/member", universe_id="universe/coast", source_id="npc/mara", target_id="faction/guild", kind="member_of"))
    hierarchy(access, owner)
    access.create_entity(owner, story_entity("clue", "mark", {"scene_id": "scene/dock", "position": 0, "text": {"fr": "Une marque"}, "target_entity_ids": ["faction/guild"]}))
    access.grant_gm(owner, "universe/coast", "user/co-gm", can_edit=True)
    access.grant_service(owner, "universe/coast", "service/gm-agents", "campaign/a", ["read", "write", "reveal"])
    access.reveal(owner, "universe/coast", "location/port", "campaign/a", scope="all_fields")
    access.update_entity(owner, "universe/coast", "location/port", EntityPatch(expected_revision=1, body={"en": "New prose\n\n", "fr": "Autre prose\r\n"}))
    access.set_embedding_consent(owner, "universe/coast", True)
    with access.repository.transaction() as session:
        session.add(ArchiveExtension(universe_id="universe/coast", resource_key="entities/location/port.md", payload={"obsidian": {"aliases": ["Port"], "owner_sub": "ignored extension"}}))
    return access, membership, owner


def test_full_roundtrip_preserves_languages_secrets_dates_revisions_links_authority_and_extensions(setup, actors, tmp_path):
    access, membership, owner = populated(setup)
    exported = access.export_archive(owner, "universe/coast")
    original, unknown = read_zip(exported)
    assert not unknown and any(record["resource"].get("visibility") == "gm" for record in original)
    assert any(record["resource"].get("wikilinks") is not None or record["wikilinks"] for record in original)
    target_engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target_engine)
    restored = AccessService(Repository(target_engine), Membership(), RulesFixture())
    dry = restored.import_archive(owner, "universe/coast", exported)
    assert dry["dry_run"] and dry["created"]
    with Session(target_engine) as session:
        assert session.get(Universe, "universe/coast") is None
    applied = restored.import_archive(owner, "universe/coast", exported, dry_run=False, restore_consent=True)
    assert not applied["dry_run"] and not applied["consent_restore_skipped"]
    roundtripped, _ = read_zip(restored.export_archive(owner, "universe/coast"))
    assert sorted(original, key=lambda item: item["path"]) == sorted(roundtripped, key=lambda item: item["path"])
    with Session(target_engine) as session:
        jobs = session.exec(select(IndexJob)).all()
        assert len(jobs) == len(session.exec(select(Entity)).all())
        assert all(job.revision == session.get(Entity, {"id": job.resource_id, "universe_id": job.universe_id}).revision for job in jobs)
    target_engine.dispose()


def test_existing_dryrun_body_edit_expected_revision_atomicity_and_no_implicit_delete(setup, actors):
    access, membership, owner = populated(setup)
    records, _ = read_zip(access.export_archive(owner, "universe/coast"))
    port = next(record for record in records if record["path"] == "entities/location/port.md")
    port["resource"]["body"]["en"] = "Edited in frontmatter\n\n"
    port["resource"]["revision"] = 1  # Old backup metadata never lowers current revision.
    subset = [record for record in records if record["path"] != "entities/location/ward.md"]
    # Its relation still references the retained local ward; absence is not deletion.
    payload = zip_records(subset, unknown="notes/unrecognized.md")
    before = access.get_entity(owner, "universe/coast", "location/port", bilingual=True)
    preview = access.import_archive(owner, "universe/coast", payload)
    assert preview["required_revisions"]["location/port"] == 2
    assert preview["unknown_files"] == ["notes/unrecognized.md"]
    assert access.get_entity(owner, "universe/coast", "location/port", bilingual=True) == before
    with failure("conflict"):
        access.import_archive(owner, "universe/coast", payload, dry_run=False)
    with failure("conflict"):
        access.import_archive(owner, "universe/coast", payload, dry_run=False, expected_revisions={"location/port": 1})
    report = access.import_archive(owner, "universe/coast", payload, dry_run=False, expected_revisions=preview["required_revisions"])
    after = access.get_entity(owner, "universe/coast", "location/port", bilingual=True)
    assert after["body"]["en"] == "Edited in frontmatter\n\n" and after["revision"] > 2
    assert access.get_entity(owner, "universe/coast", "location/ward")["id"] == "location/ward"
    # Markdown prose, not only YAML, is editable and preserves exact trailing newlines.
    with ZipFile(BytesIO(access.export_archive(owner, "universe/coast"))) as archive:
        document = archive.read("entities/location/ward.md")
    text = document.decode().replace("Corps FR seulement\n\n"+BODY_END, "Edition Obsidian\r\n\n"+BODY_END)
    parsed = parse_markdown(text.encode())
    assert parsed["resource"]["body"] == {"en": None, "fr": "Edition Obsidian\r\n\n"}


def test_archive_permissions_current_membership_and_consent_not_file_authority(setup, actors, tmp_path):
    access, membership, owner = populated(setup)
    payload = access.export_archive(owner, "universe/coast")
    p = player(actors)
    with failure("forbidden"):
        access.export_archive(p, "universe/coast", campaign_ref="campaign/a")
    with failure("forbidden"):
        access.import_archive(p, "universe/coast", payload, campaign_ref="campaign/a")
    readonly = actors("user/read-only")
    access.grant_gm(owner, "universe/coast", readonly.sub, can_edit=False)
    with failure("forbidden"):
        access.export_archive(readonly, "universe/coast", campaign_ref="campaign/a")
    membership.denied.add((owner.sub, None))
    with failure("forbidden"):
        access.import_archive(owner, "universe/coast", payload)
    membership.denied.clear()
    target_engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'consent.db'}"))
    migrate(target_engine)
    restored = AccessService(Repository(target_engine), Membership(), RulesFixture())
    restored.import_archive(owner, "universe/coast", payload, dry_run=False)
    assert restored.get_embedding_consent(owner, "universe/coast")["external_allowed"] is False
    records, _ = read_zip(payload)
    next(record for record in records if record["kind"] == "universe")["resource"]["owner_sub"] = "user/attacker"
    with failure("forbidden"):
        access.import_archive(owner, "universe/coast", zip_records(records))
    target_engine.dispose()


def test_inactive_revelations_and_rules_revalidate_without_provenance_loss(setup, actors, tmp_path):
    access, membership, owner = setup
    access.create_entity(owner, visible("mara", type="npc", data={"stat_block": {"base": {"ref": "rules:monster/wolf", "edition_id": "dnd5e-srd-5.2.1"}, "overrides": {"hit_points": 20}}}))
    access.reveal(owner, "universe/coast", "npc/mara", "campaign/a", scope="all_fields")
    access.update_entity(owner, "universe/coast", "npc/mara", EntityPatch(expected_revision=1, visibility="gm"))
    payload = access.export_archive(owner, "universe/coast")
    target_engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'rules.db'}"))
    migrate(target_engine)
    provider = RulesFixture()
    restored = AccessService(Repository(target_engine), Membership(), provider)
    provider.unavailable = True
    with failure("service_unavailable"):
        restored.import_archive(owner, "universe/coast", payload, dry_run=False)
    with Session(target_engine) as session:
        assert session.get(Universe, "universe/coast") is None
    provider.unavailable = False
    restored.import_archive(owner, "universe/coast", payload, dry_run=False)
    assert read_zip(restored.export_archive(owner, "universe/coast"))[0] == read_zip(payload)[0]
    assert provider.calls
    with failure("not_found"):
        restored.get_entity(player(actors), "universe/coast", "npc/mara", campaign_ref="campaign/a")
    target_engine.dispose()


def test_zip_and_yaml_adversarial_paths_duplicates_tags_aliases_limits(setup, actors):
    access, _, owner = setup
    safe = access.export_archive(owner, "universe/coast")
    with ZipFile(BytesIO(safe)) as archive:
        document = archive.read("universe.md")
    for name in ("/universe.md", "../universe.md", "C:\\universe.md", "a/../universe.md", "a//universe.md"):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr(name, document)
        with failure("validation_error"):
            access.import_archive(owner, "universe/coast", buffer.getvalue())
    for bad in (b"---\nkind: !!python/object/apply:os.system ['false']\n---\n", b"---\na: &ref [one]\nb: *ref\n---\n", b"---\na: one\na: two\n---\n"):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("universe.md", bad)
        with failure("validation_error"):
            access.import_archive(owner, "universe/coast", buffer.getvalue())
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("universe.md", document)
        archive.writestr("UNIVERSE.md", document)
    with failure("validation_error"):
        access.import_archive(owner, "universe/coast", buffer.getvalue())
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        link = ZipInfo("universe.md")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, b"/private")
    with failure("validation_error"):
        access.import_archive(owner, "universe/coast", buffer.getvalue())
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("unknown.bin", b"x"*(MAX_BYTES+1))
    with failure("validation_error"):
        access.import_archive(owner, "universe/coast", buffer.getvalue())


def test_synthetic_example_roundtrip_into_fresh_sqlite_or_postgres(engine, actors):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "examples" / "lantern-coast"
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*.md")):
            archive.writestr(path.relative_to(root).as_posix(), path.read_bytes())
    payload = buffer.getvalue()
    original, _ = read_zip(payload)
    assert sum(record["kind"] == "entity" for record in original) == 12
    migrate(engine)
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner = actors("user/julien", campaigns={"campaign/lantern-coast": "gm"})
    access.import_archive(owner, "universe/lantern-coast", payload, dry_run=False, restore_consent=True)
    restored, _ = read_zip(access.export_archive(owner, "universe/lantern-coast"))
    assert restored == original


@pytest.mark.parametrize('kind,field,value', [
    ('revelation', 'resource_id', False),
    ('revelation', 'resource_id', 'not-a-local-id'),
    ('revelation', 'campaign_ref', 42),
    ('revelation', 'field_path', []),
    ('gm_grant', 'user_sub', {}),
    ('gm_grant', 'can_edit', 1),
    ('service_grant', 'service_sub', []),
    ('service_grant', 'operations', 'read'),
    ('service_grant', 'operations', [False]),
    ('embedding_consent', 'external_allowed', 'true'),
])
def test_malformed_authority_scalars_refused_without_mutation(setup, kind, field, value):
    access, membership, owner = populated(setup)
    before = access.export_archive(owner, 'universe/coast')
    records, _ = read_zip(before)
    next(record for record in records if record['kind'] == kind)['resource'][field] = value
    with failure('validation_error'):
        access.import_archive(owner, 'universe/coast', zip_records(records), dry_run=False, restore_consent=True)
    assert read_zip(access.export_archive(owner, 'universe/coast')) == read_zip(before)


def test_dryrun_announces_grants_consent_and_extensions_without_writes(setup):
    access, membership, owner = populated(setup)
    before = access.export_archive(owner, 'universe/coast')
    records, _ = read_zip(before)
    next(record for record in records if record['kind'] == 'gm_grant')['resource']['can_edit'] = False
    next(record for record in records if record['kind'] == 'service_grant')['resource']['operations'] = ['read']
    next(record for record in records if record['kind'] == 'embedding_consent')['resource']['external_allowed'] = False
    port = next(record for record in records if record['path'] == 'entities/location/port.md')
    port['extensions'] = {'obsidian': {'aliases': ['New port']}}
    payload = zip_records(records)
    preview = access.import_archive(owner, 'universe/coast', payload)
    policies = {change['kind']: change['change'] for change in preview['policy_changes']}
    assert policies == {'campaign': 'unchanged', 'gm_grant': 'updated', 'service_grant': 'updated',
                        'embedding_consent': 'skipped', 'revelation': 'unchanged'}
    assert next(change for change in preview['extension_changes'] if change['path'] == port['path'])['change'] == 'updated'
    assert read_zip(access.export_archive(owner, 'universe/coast')) == read_zip(before)
    preview = access.import_archive(owner, 'universe/coast', payload, restore_consent=True)
    assert next(change for change in preview['policy_changes'] if change['kind'] == 'embedding_consent')['change'] == 'updated'
    applied = access.import_archive(owner, 'universe/coast', payload, dry_run=False, restore_consent=True,
                                    expected_revisions=preview['required_revisions'])
    assert applied['policy_changes'] == preview['policy_changes']
    assert applied['extension_changes'] == preview['extension_changes']
    records, _ = read_zip(access.export_archive(owner, 'universe/coast'))
    next(record for record in records if record['kind'] == 'gm_grant')['resource']['can_edit'] = True
    next(record for record in records if record['kind'] == 'service_grant')['resource']['operations'] = ['read', 'write']
    granting = access.import_archive(owner, 'universe/coast', zip_records(records))
    assert all(change['change'] == 'updated' for change in granting['policy_changes']
               if change['kind'] in ('gm_grant', 'service_grant'))
