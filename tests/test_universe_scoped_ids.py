"""Entity, relation and reservation ids are unique per (universe, id), not globally (defect 8)."""
import json
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from rpg_codex.config import Settings
from rpg_codex.core.embeddings import DeterministicEmbeddings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.archive import read_zip
from rpg_codex.domain.database import current_version, index_job_id, legacy_table, make_engine, migrate
from rpg_codex.domain.models import Entity, IndexJob, Relation, ReservedId, Revelation
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, RelationCreate, ReorderRequest, UniverseCreate
from rpg_codex.domain.search import IndexWorker
from tests.rules_fixture import RulesFixture
from tests.test_access import Membership, actors, engine, failure, player, setup, visible
from tests.test_rest import http
from tests.test_scenarios import story_entity

FIXTURES = Path(__file__).parent / "fixtures"
U1, U2 = "universe/coast", "universe/island"


def tavern(universe, text_en, slug="rusty-flagon", **fields):
    return visible(slug, universe=universe.split("/")[1], type="location", name={"en": text_en, "fr": None},
                   body={"en": "BODY " + text_en}, **fields)


def both(access, owner, slug="rusty-flagon"):
    access.create_entity(owner, tavern(U1, "Coast tavern", slug))
    access.create_entity(owner, tavern(U2, "Island tavern", slug))


# ----------------------------------------------------------------------------------------------------- isolation

def test_same_ids_in_two_universes_reads_writes_and_deletes_are_isolated(setup):
    access, _, owner = setup
    both(access, owner)
    for slug in ("hall", "cellar"):
        access.create_entity(owner, visible(slug, universe="coast", type="location"))
        access.create_entity(owner, visible(slug, universe="island", type="location"))
    for universe, label in ((U1, "Coast"), (U2, "Island")):
        assert access.get_entity(owner, universe, "location/rusty-flagon", bilingual=True)["name"]["en"] == label + " tavern"
        assert access.list_entities(owner, universe)["total"] == 3
    access.update_entity(owner, U1, "location/rusty-flagon", EntityPatch(expected_revision=1, tags=["edited"]))
    assert access.get_entity(owner, U1, "location/rusty-flagon", bilingual=True)["revision"] == 2
    island = access.get_entity(owner, U2, "location/rusty-flagon", bilingual=True)
    assert island["revision"] == 1 and island["tags"] == ["public"]
    with failure("conflict"):  # stale revision of the other universe's copy is not confused with this one
        access.update_entity(owner, U2, "location/rusty-flagon", EntityPatch(expected_revision=2, tags=["x"]))
    access.delete_entity(owner, U1, "location/hall", 1)
    with failure("not_found"):
        access.get_entity(owner, U1, "location/hall")
    assert access.get_entity(owner, U2, "location/hall", bilingual=True)["revision"] == 1
    with Session(access.repository.engine) as session:
        assert {(row.universe_id, row.id) for row in session.exec(select(Entity))} == {
            (U1, "location/rusty-flagon"), (U1, "location/cellar"), (U2, "location/rusty-flagon"), (U2, "location/hall"),
            (U2, "location/cellar")}


def test_relations_and_graph_rules_are_per_universe(setup):
    access, _, owner = setup
    for universe in ("coast", "island"):
        for slug in ("town", "tavern", "cellar"):
            access.create_entity(owner, visible(slug, universe=universe, type="location"))
    link = lambda universe, source, target, slug="inside": RelationCreate(
        id="relation/" + slug, universe_id="universe/" + universe, source_id="location/" + source,
        target_id="location/" + target, kind="contains")
    access.create_relation(owner, link("coast", "town", "tavern"))
    # Same relation id, same child ("one parent per location"), other universe: independent graph.
    access.create_relation(owner, link("island", "cellar", "tavern"))
    with failure("conflict"):  # the rule still holds inside one universe
        access.create_relation(owner, link("coast", "cellar", "tavern", "second"))
    # A cycle in one universe does not depend on the other universe's edges.
    access.create_relation(owner, link("coast", "tavern", "cellar", "down"))
    with failure("conflict"):
        access.create_relation(owner, link("coast", "cellar", "town", "loop"))
    access.create_relation(owner, link("island", "tavern", "town", "up"))
    # Deleting an entity is only blocked by relations of its own universe.
    access.delete_relation(owner, U1, "relation/inside", 1)
    access.delete_relation(owner, U1, "relation/down", 1)
    access.delete_entity(owner, U1, "location/tavern", 1)
    assert access.get_entity(owner, U2, "location/tavern", bilingual=True)["revision"] == 1
    assert [row["id"] for row in access.list_relations(owner, U2)["items"]] == ["relation/inside", "relation/up"]
    assert access.get_relation(owner, U2, "relation/inside")["source_id"] == "location/cellar"
    with failure("conflict"):
        access.delete_entity(owner, U2, "location/tavern", 1)


def test_references_and_scenario_positions_are_resolved_inside_the_universe(setup):
    access, _, owner = setup
    for universe in (U1, U2):
        access.create_entity(owner, story_entity("scenario", "light", {"premise": {"en": "Dark"}}, universe_id=universe))
        access.create_entity(owner, story_entity("act", "arrival", {"scenario_id": "scenario/light", "position": 0}, universe_id=universe))
        for position, slug in enumerate(("dock", "tower")):
            access.create_entity(owner, story_entity("scene", slug, {"act_id": "act/arrival", "position": position}, universe_id=universe))
    access.reorder(owner, U1, ReorderRequest(parent_id="act/arrival", child_type="scene", items=[
        {"id": "scene/dock", "position": 1, "expected_revision": 1}, {"id": "scene/tower", "position": 0, "expected_revision": 1}]))
    ids = lambda universe: [row["id"] for row in access.list_children(owner, universe, "act/arrival", "scene")["items"]]
    assert ids(U1) == ["scene/tower", "scene/dock"] and ids(U2) == ["scene/dock", "scene/tower"]
    with failure("conflict"):  # position slots are per universe and still unique inside one
        access.create_entity(owner, story_entity("scene", "extra", {"act_id": "act/arrival", "position": 0}, universe_id=U2))
    # A reference to an id that only exists in the other universe behaves exactly like a missing id.
    access.create_entity(owner, story_entity("location", "only-coast", universe_id=U1))
    with failure("not_found") as missing:
        access.create_entity(owner, story_entity("scene", "x", {"act_id": "act/arrival", "position": 5, "location_id": "location/only-coast"}, universe_id=U2))
    with failure("not_found"):
        access.create_entity(owner, story_entity("scene", "y", {"act_id": "act/arrival", "position": 5, "location_id": "location/nowhere"}, universe_id=U2))
    access.delete_entity(owner, U1, "scene/dock", 2)
    assert ids(U1) == ["scene/tower"] and ids(U2) == ["scene/dock", "scene/tower"]


def test_revelations_are_not_shared_nor_deleted_across_universes(setup, actors):
    access, _, owner = setup
    both(access, owner)
    p = player(actors, "b")  # campaign/b is linked to both universes
    access.reveal(owner, U1, "location/rusty-flagon", "campaign/b", scope="all_fields")
    assert access.get_entity(p, U1, "location/rusty-flagon", campaign_ref="campaign/b")["name"]["text"] == "Coast tavern"
    with failure("not_found"):  # revealed in coast; the island namesake stays hidden
        access.get_entity(p, U2, "location/rusty-flagon", campaign_ref="campaign/b")
    access.reveal(owner, U2, "location/rusty-flagon", "campaign/b", scope="presence")
    assert access.get_entity(p, U2, "location/rusty-flagon", campaign_ref="campaign/b") == {
        "id": "location/rusty-flagon", "type": "location", "lang": "en"}
    access.delete_entity(owner, U1, "location/rusty-flagon", 1)
    with Session(access.repository.engine) as session:
        remaining = session.exec(select(Revelation)).all()
    assert [(row.universe_id, row.resource_id, row.scope) for row in remaining] == [(U2, "location/rusty-flagon", "presence")]
    assert access.get_entity(p, U2, "location/rusty-flagon", campaign_ref="campaign/b")["id"] == "location/rusty-flagon"


def test_search_and_index_jobs_are_isolated_between_universes(setup):
    access, _, owner = setup
    provider = DeterministicEmbeddings(development=True, dimensions=16)
    access.embeddings = provider
    worker = IndexWorker(access.repository, provider)
    both(access, owner)
    assert worker.run()["done"] == 2
    ids = lambda universe, word: [(row["id"], row["excerpt"]["text"]) for row in access.search(owner, universe, word, mode="text")["items"]]
    assert ids(U1, "Coast") == [("location/rusty-flagon", "BODY Coast tavern")] and ids(U2, "Coast") == []
    assert ids(U2, "Island") == [("location/rusty-flagon", "BODY Island tavern")] and ids(U1, "Island") == []
    access.update_entity(owner, U2, "location/rusty-flagon", EntityPatch(expected_revision=1, body={"en": "Harbour inn"}))
    assert worker.run()["done"] == 1
    assert ids(U2, "Harbour") == [("location/rusty-flagon", "Harbour inn")] and ids(U1, "Harbour") == []
    assert ids(U1, "Coast") == [("location/rusty-flagon", "BODY Coast tavern")]  # the other copy keeps its index
    access.delete_entity(owner, U1, "location/rusty-flagon", 1)
    assert worker.run()["done"] == 1
    assert ids(U2, "Harbour") == [("location/rusty-flagon", "Harbour inn")]
    with Session(access.repository.engine) as session:
        keys = {(job.universe_id, job.resource_id, job.revision) for job in session.exec(select(IndexJob))}
        assert (U1, "location/rusty-flagon", 1) in keys and (U2, "location/rusty-flagon", 2) in keys
        assert session.get(IndexJob, index_job_id(U2, "location/rusty-flagon", 2)).universe_id == U2


def test_archive_export_import_with_ids_that_exist_in_another_universe(setup, tmp_path):
    access, _, owner = setup
    both(access, owner)
    exported = {universe: access.export_archive(owner, universe) for universe in (U1, U2)}
    names = lambda payload: {record["resource"]["id"]: record["resource"].get("name") for record in read_zip(payload)[0]
                             if record["kind"] == "entity"}
    assert names(exported[U1])["location/rusty-flagon"]["en"] == "Coast tavern"
    assert names(exported[U2])["location/rusty-flagon"]["en"] == "Island tavern"
    # Restore the coast archive where the island universe already owns the same entity id: no conflict, no mixing.
    target = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restore.db'}"))
    migrate(target)
    restored = AccessService(Repository(target), Membership(), RulesFixture())
    restored.create_universe(owner, UniverseCreate(id=U2, owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "island"}))
    restored.create_entity(owner, tavern(U2, "Island tavern"))
    restored.import_archive(owner, U1, exported[U1], dry_run=False)
    assert restored.get_entity(owner, U1, "location/rusty-flagon", bilingual=True)["name"]["en"] == "Coast tavern"
    assert restored.get_entity(owner, U2, "location/rusty-flagon", bilingual=True)["name"]["en"] == "Island tavern"
    again = restored.import_archive(owner, U1, exported[U1], dry_run=False)
    assert again["created"] == [] and again["updated"] == []
    target.dispose()


# ----------------------------------------------------------------------------------------------------- no leak

def test_conflicts_do_not_reveal_ids_of_other_universes(setup, actors):
    access, membership, owner = setup
    access.create_entity(owner, tavern(U1, "Coast tavern"))
    other = actors("user/other-gm", campaigns={"campaign/z": "gm"})
    access.create_universe(other, UniverseCreate(id="universe/elsewhere", owner_sub=other.sub, edition_id="dnd5e-srd-5.2.1", name={"en": "x"}))
    # Another GM creates the very same id in their own universe: no 409, so no existence signal.
    created = access.create_entity(other, tavern("universe/elsewhere", "Their tavern"))
    assert created["id"] == "location/rusty-flagon" and created["universe_id"] == "universe/elsewhere"
    # The only 409 left is a duplicate inside the caller's own universe.
    with failure("conflict"):
        access.create_entity(other, tavern("universe/elsewhere", "Duplicate"))
    # Probing the other GM's ids through one's own universe gives the same answer as a missing id.
    probes = {}
    for entity_id, label in (("location/rusty-flagon", "foreign"), ("location/never-existed", "missing")):
        for action, call in (
                ("update", lambda: access.update_entity(owner, U2, entity_id, EntityPatch(expected_revision=1, tags=["x"]))),
                ("delete", lambda: access.delete_entity(owner, U2, entity_id, 1)),
                ("get", lambda: access.get_entity(owner, U2, entity_id))):
            with pytest.raises(DomainError) as info:
                call()
            probes[(action, label)] = info.value.code
    assert probes[("update", "foreign")] == probes[("update", "missing")] == "not_found"
    assert probes[("delete", "foreign")] == probes[("delete", "missing")] == "not_found"
    assert probes[("get", "foreign")] == probes[("get", "missing")] == "not_found"
    # Relations: same id in two universes is fine and a foreign relation id is simply unknown.
    for universe in ("coast", "island"):
        for slug in ("a", "b"):
            access.create_entity(owner, visible(slug, universe=universe, type="location"))
    edge = lambda universe: RelationCreate(id="relation/same", universe_id="universe/" + universe, source_id="location/a",
                                           target_id="location/b", kind="contains")
    access.create_relation(owner, edge("coast"))
    access.create_relation(owner, edge("island"))
    with failure("conflict"):
        access.create_relation(owner, edge("island"))
    with failure("not_found"):
        access.get_relation(other, "universe/elsewhere", "relation/same")


def test_deleted_ids_stay_reserved_only_inside_their_universe(setup):
    access, _, owner = setup
    both(access, owner)
    access.delete_entity(owner, U1, "location/rusty-flagon", 1)
    with failure("conflict"):
        access.create_entity(owner, tavern(U1, "Reborn"))
    with Session(access.repository.engine) as session:
        assert session.get(ReservedId, {"id": "location/rusty-flagon", "universe_id": U1}).deleted is True
        assert session.get(ReservedId, {"id": "location/rusty-flagon", "universe_id": U2}).deleted is False
    access.delete_entity(owner, U2, "location/rusty-flagon", 1)
    with failure("conflict"):
        access.create_entity(owner, tavern(U2, "Reborn"))


# ----------------------------------------------------------------------------------------------------- migration

LEGACY_JSON = json.dumps({"en": "x"})


def legacy_insert(connection, name, **values):
    table = legacy_table(name)
    row = {column.name: values[column.name] for column in table.columns if column.name in values}
    connection.execute(table.insert().values(**row))


def seed_pre7(engine):
    """Two universes whose ids are globally unique (the only thing the old schema allows), tombstones included."""
    with engine.begin() as connection:
        for universe in ("coast", "island"):
            connection.execute(text("INSERT INTO codex_universe (id, owner_sub, edition_id, name, revision, created_at, updated_at) "
                                    "VALUES (:id, 'user/owner', 'dnd5e-srd-5.2.1', :name, 1, '2026-01-01', '2026-01-01')"),
                               {"id": "universe/" + universe, "name": LEGACY_JSON})
            legacy_insert(connection, "codex_reserved_id", id="universe/" + universe, deleted=False)
        for universe, ids in (("coast", ("location/town", "location/tavern")), ("island", ("location/cellar", "npc/bob"))):
            for entity_id in ids:
                connection.execute(text(
                    "INSERT INTO codex_entity (id, universe_id, type, name, body, visibility, field_visibility, data, tags, sources, "
                    "revision, created_at, updated_at) VALUES (:id, :u, :t, :n, NULL, 'gm', '{}', '{}', '[]', '[]', 1, '2026-01-01', "
                    "'2026-01-01')"), {"id": entity_id, "u": "universe/" + universe, "t": entity_id.split("/")[0], "n": LEGACY_JSON})
                legacy_insert(connection, "codex_reserved_id", id=entity_id, deleted=False)
        for relation_id, universe, source, target in (("relation/in", "coast", "location/town", "location/tavern"),):
            connection.execute(text(
                "INSERT INTO codex_relation (id, universe_id, source_id, target_id, kind, visibility, field_visibility, revision, "
                "created_at, updated_at) VALUES (:id, :u, :s, :t, 'contains', 'gm', '{}', 1, '2026-01-01', '2026-01-01')"),
                {"id": relation_id, "u": "universe/" + universe, "s": source, "t": target})
            legacy_insert(connection, "codex_reserved_id", id=relation_id, deleted=False)
        # Tombstones: a deleted entity (recoverable through its delete job), and a deleted relation (unattributable).
        legacy_insert(connection, "codex_reserved_id", id="location/gone", deleted=True)
        legacy_insert(connection, "codex_reserved_id", id="relation/gone", deleted=True)
        from rpg_codex.domain.database import _legacy_job_id
        for resource, universe, revision, operation in (("location/town", "coast", 1, "upsert"), ("location/gone", "island", 2, "delete")):
            legacy_insert(connection, "codex_index_job", id=_legacy_job_id(resource, revision), universe_id="universe/" + universe,
                          resource_id=resource, revision=revision, operation=operation, state="queued", attempts=0)


def rows(engine, sql):
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(sql))]


def test_migration_7_converts_a_populated_pre7_schema_losslessly_and_idempotently(engine):
    assert migrate(engine, target_version=6) == 6
    for table, columns in (("codex_entity", ["id"]), ("codex_relation", ["id"]), ("codex_reserved_id", ["id"]),
                           ("codex_scenario_position", ["entity_id"])):
        assert inspect(engine).get_pk_constraint(table)["constrained_columns"] == columns
    seed_pre7(engine)
    snapshot = lambda: {"entities": rows(engine, "SELECT id, universe_id, name FROM codex_entity ORDER BY 1, 2"),
                        "relations": rows(engine, "SELECT id, universe_id, source_id, target_id FROM codex_relation ORDER BY 1, 2"),
                        "universes": rows(engine, "SELECT id FROM codex_universe ORDER BY 1")}
    before = snapshot()
    assert migrate(engine) == 21 and current_version(engine) == 21
    assert snapshot() == before                                    # nothing lost, nothing altered
    for table, columns in (("codex_entity", {"id", "universe_id"}), ("codex_relation", {"id", "universe_id"}),
                           ("codex_reserved_id", {"id", "universe_id"}), ("codex_scenario_position", {"entity_id", "universe_id"})):
        assert set(inspect(engine).get_pk_constraint(table)["constrained_columns"]) == columns
    reserved = {(row[0], row[1], bool(row[2])) for row in rows(engine, "SELECT id, universe_id, deleted FROM codex_reserved_id")}
    assert reserved == {("universe/coast", "universe/coast", False), ("universe/island", "universe/island", False),
                        ("location/town", "universe/coast", False), ("location/tavern", "universe/coast", False),
                        ("location/cellar", "universe/island", False), ("npc/bob", "universe/island", False),
                        ("relation/in", "universe/coast", False),
                        ("location/gone", "universe/island", True),   # attributed through its delete job
                        ("relation/gone", "", True)}                   # unattributable legacy tombstone, kept
    assert {row[0] for row in rows(engine, "SELECT id FROM codex_index_job")} == {
        index_job_id("universe/coast", "location/town", 1), index_job_id("universe/island", "location/gone", 2)}
    assert migrate(engine) == 21 and snapshot() == before            # idempotent
    # The migrated database behaves per universe.
    access = AccessService(Repository(engine), Membership(), RulesFixture())
    owner_universe = lambda slug: UniverseCreate(id="universe/" + slug, owner_sub="user/owner", edition_id="dnd5e-srd-5.2.1", name={"en": slug})
    repository = access.repository
    repository.create_entity(visible("town", universe="island", type="location"))        # id already used in coast
    repository.create_entity(visible("tavern", universe="island", type="location"))
    repository.create_relation(RelationCreate(id="relation/in", universe_id="universe/island", source_id="location/town",
                                              target_id="location/tavern", kind="contains"))  # same id, same child
    with pytest.raises(DomainError, match="^conflict$"):
        repository.create_entity(visible("town", universe="coast", type="location"))      # still unique inside a universe
    with pytest.raises(DomainError, match="^conflict$"):
        repository.create_entity(visible("gone", universe="island", type="location"))     # tombstone kept where known
    repository.create_entity(visible("gone", universe="coast", type="location"))          # ...and not leaking elsewhere


def test_migration_7_on_the_real_pre7_ddl_fixture_sqlite(tmp_path):
    """Independent of ``legacy_table``: the DDL of the previous release, generated from its models at 289f46b."""
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'old.db'}"))
    with engine.begin() as connection:
        for statement in (FIXTURES / "legacy_schema_v6_sqlite.sql").read_text().split(";\n"):
            if statement.strip():
                connection.exec_driver_sql(statement.strip().rstrip(";"))
        for version in range(1, 7):
            connection.execute(text("INSERT INTO codex_schema_version (version, applied_at) VALUES (:v, '2026-01-01')"), {"v": version})
    assert current_version(engine) == 6
    seed_pre7(engine)
    assert migrate(engine) == 21
    assert [row[0] for row in rows(engine, "SELECT id FROM codex_entity ORDER BY id")] == [
        "location/cellar", "location/tavern", "location/town", "npc/bob"]
    assert rows(engine, "PRAGMA foreign_key_check") == []
    assert migrate(engine) == 21
    repository = Repository(engine)
    repository.create_entity(visible("town", universe="island", type="location"))
    assert {row[0] for row in rows(engine, "SELECT universe_id FROM codex_entity WHERE id = 'location/town'")} == {"universe/coast", "universe/island"}
    engine.dispose()


def test_migration_7_rolls_back_entirely_when_it_would_lose_data(tmp_path, monkeypatch):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'rb.db'}"))
    assert migrate(engine, target_version=6) == 6
    seed_pre7(engine)
    from rpg_codex.domain import database
    monkeypatch.setattr(database, "_count", lambda connection, table: 0 if table == "codex_entity" and
                        inspect(connection).get_pk_constraint("codex_entity")["constrained_columns"] != ["id"] else
                        connection.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar_one())
    with pytest.raises(ValueError, match="did not preserve"):
        migrate(engine)
    assert current_version(engine) == 6                              # version row rolled back with the DDL
    assert inspect(engine).get_pk_constraint("codex_entity")["constrained_columns"] == ["id"]
    assert len(rows(engine, "SELECT id FROM codex_entity")) == 4
    monkeypatch.undo()
    assert migrate(engine) == 21
    engine.dispose()


@pytest.mark.parametrize("dialect_name", ["sqlite", "postgresql"])
def test_frozen_pre7_tables_match_the_previous_release_ddl(dialect_name):
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateIndex, CreateTable
    dialect = {"sqlite": sqlite, "postgresql": postgresql}[dialect_name].dialect()
    reference = (FIXTURES / f"legacy_schema_v6_{dialect_name}.sql").read_text()
    normalise = lambda ddl: sorted(line.strip().rstrip(",") for line in ddl.splitlines() if line.strip())
    for name in ("codex_reserved_id", "codex_entity", "codex_relation", "codex_scenario_position", "codex_index_job"):
        table = legacy_table(name)
        statements = [str(CreateTable(table).compile(dialect=dialect)).strip() + ";"] + [
            str(CreateIndex(index).compile(dialect=dialect)).strip() + ";" for index in table.indexes]
        start = reference.index(f"CREATE TABLE {name} (")
        block = reference[start:reference.index(");", start) + 2]
        expected = [block] + [line for line in reference.splitlines() if line.startswith(("CREATE INDEX", "CREATE UNIQUE INDEX"))
                              and f" ON {name} " in line]
        assert normalise("\n".join(statements)) == normalise("\n".join(expected)), name


def test_current_models_use_composite_identity_and_postgres_ddl_compiles():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable
    for model, columns in ((Entity, {"id", "universe_id"}), (Relation, {"id", "universe_id"}), (ReservedId, {"id", "universe_id"})):
        assert {column.name for column in model.__table__.primary_key.columns} == columns
    ddl = str(CreateTable(Relation.__table__).compile(dialect=postgresql.dialect()))
    assert "PRIMARY KEY (id, universe_id)" in ddl
    index = next(i for i in Relation.__table__.indexes if i.name == "codex_one_location_parent")
    assert "(universe_id, target_id) WHERE kind = 'contains'" in str(CreateIndex(index).compile(dialect=postgresql.dialect()))


# ----------------------------------------------------------------------------------------------------- REST and MCP

def test_rest_and_mcp_accept_the_same_id_in_two_universes_without_409(http):
    from tests.test_mcp import call
    client, token, access, membership, owner = http
    for slug in ("coast", "island"):
        value = tavern("universe/" + slug, slug.title() + " tavern")
        response = client.post(f"/api/v1/universes/{slug}/entities", json=value.model_dump())
        assert response.status_code == 201, response.text
        assert client.get(f"/api/v1/universes/{slug}/entities/location/rusty-flagon").json()["name"]["text"] == slug.title() + " tavern"
    again = client.post("/api/v1/universes/coast/entities", json=tavern(U1, "Dup").model_dump())
    assert again.status_code == 409 and again.json()["error"]["code"] == "conflict"
    # An id that exists only elsewhere reads exactly like an id that exists nowhere.
    access.create_entity(owner, visible("only-coast", universe="coast", type="location"))
    foreign = client.get("/api/v1/universes/island/entities/location/only-coast")
    missing = client.get("/api/v1/universes/island/entities/location/nowhere")
    assert foreign.status_code == missing.status_code == 404 and foreign.json()["error"] == missing.json()["error"]
    for universe in (U1, U2):
        result = call(client, "get_location", {"universe_id": universe, "location_id": "location/rusty-flagon"})
        assert not result.get("isError")
        assert result["structuredContent"]["location"]["universe_id"] == universe
