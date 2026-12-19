import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlmodel import Session

from rpg_codex.cli import main
from rpg_codex.config import Settings
from rpg_codex.domain.database import current_version, make_engine, migrate
from rpg_codex.domain.models import Entity, Relation
from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, RelationCreate, RelationPatch, UniverseCreate, UniversePatch


@pytest.fixture
def repo(tmp_path):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'domain.db'}"))
    migrate(engine)
    repository = Repository(engine)
    repository.create_universe(universe("coast"))
    yield repository
    engine.dispose()


def universe(slug):
    return UniverseCreate(id=f"universe/{slug}", owner_sub="user/julien", edition_id="dnd5e-srd-5.2.1",
                          name={"en": "Coast", "fr": "Côte"})


def entity(slug, type="location", universe="coast", **fields):
    return EntityCreate(id=f"{type}/{slug}", universe_id=f"universe/{universe}", type=type,
                        name={"en": slug, "fr": None}, **fields)


def relation(slug, source, target, kind="contains", universe="coast"):
    return RelationCreate(id=f"relation/{slug}", universe_id=f"universe/{universe}",
                          source_id=source, target_id=target, kind=kind)


def fails(code):
    return pytest.raises(DomainError, match=f"^{code}$")


def test_schema_migrations_and_restart(tmp_path):
    settings = Settings(development=True, database_url=f"sqlite:///{tmp_path / 'restart.db'}")
    engine = make_engine(settings)
    assert current_version(engine) == 0
    with fails("schema_not_initialized"):
        Repository(engine)
    assert migrate(engine) == migrate(engine) == 23
    assert all(name.startswith("codex_") for name in inspect(engine).get_table_names())
    repo = Repository(engine)
    repo.create_universe(universe("coast"))
    repo.create_entity(entity("port", data={"population": 42}, body={"fr": "Secret", "en": None}))
    engine.dispose()
    restarted_engine = make_engine(settings)
    restarted = Repository(restarted_engine)
    stored = restarted.raw_get_entity("universe/coast", "location/port")
    assert stored.name == {"en": "port", "fr": None}
    assert stored.body == {"en": None, "fr": "Secret"}
    assert stored.data == {"population": 42}
    assert stored.revision == 1 and stored.visibility == "gm"
    assert restarted.raw_get_universe("universe/coast").edition_id == "dnd5e-srd-5.2.1"
    with restarted_engine.begin() as connection:
        connection.execute(text("UPDATE codex_schema_version SET version=999 WHERE version=7"))
    with pytest.raises(ValueError, match="Unsupported"):
        migrate(restarted_engine)
    restarted_engine.dispose()


def test_configuration_and_explicit_cli_migration(tmp_path, monkeypatch, capsys):
    with pytest.raises(ValueError, match="SQLite"):
        Settings(database_url="sqlite://")
    with pytest.raises(ValueError):
        Settings(development=True, database_url="mysql://localhost/codex")
    postgres_settings = Settings(database_url="postgresql+psycopg://localhost/codex")
    engine = make_engine(postgres_settings)
    assert engine.dialect.name == "postgresql"  # Does not connect at startup.
    engine.dispose()
    monkeypatch.setenv("CODEX_DEVELOPMENT", "true")
    monkeypatch.setenv("CODEX_DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    assert main(["db-status"]) == 0
    assert "version: 0" in capsys.readouterr().out
    assert main(["migrate"]) == 0
    assert "version: 23" in capsys.readouterr().out
    assert main(["db-status"]) == 0
    assert "version: 23" in capsys.readouterr().out
    monkeypatch.setenv("CODEX_DATABASE_URL", "postgresql+psycopg://user:secret@127.0.0.1:1/db?connect_timeout=1")
    with pytest.raises(SystemExit) as error:
        main(["db-status"])
    assert error.value.code == 1
    assert "secret" not in capsys.readouterr().err


def test_typed_inputs_ids_languages_and_updates(repo):
    for fields in ({"id": "location/Bad Name"}, {"id": "npc/mismatch"},
                   {"data": {"population": -1}}, {"data": {"secret_unknown": 1}},
                   {"data": {"population": True}}, {"field_visibility": {"data.unknown": "players"}},
                   {"name": {"en": None, "fr": None}}, {"name": {"de": "X"}},
                   {"visibility": "public"}, {"type": "dragon"}):
        value = entity("port").model_dump()
        with pytest.raises(ValidationError):
            EntityCreate.model_validate({**value, **fields})
    with pytest.raises(ValidationError):
        UniverseCreate.model_validate({**universe("coast").model_dump(), "edition_id": "Bad edition"})
    with pytest.raises(ValidationError):
        EntityPatch.model_validate({"expected_revision": 1, "id": "location/new"})
    with pytest.raises(ValidationError):
        entity("gem", type="item", data={"value": 10})
    resource = repo.create_entity(entity("port"))
    updated = repo.update_entity("universe/coast", resource.id,
                                 EntityPatch(expected_revision=1, name={"fr": "Port", "en": None}))
    assert updated.id == "location/port" and updated.revision == 2
    assert updated.name == {"fr": "Port", "en": None}
    with fails("conflict"):
        repo.update_entity("universe/coast", resource.id, EntityPatch(expected_revision=1, tags=["stale"]))
    assert repo.raw_get_entity("universe/coast", resource.id).tags == []
    with pytest.raises(ValidationError):
        repo.update_entity("universe/coast", resource.id, EntityPatch(expected_revision=2, name=None))
    assert repo.raw_get_entity("universe/coast", resource.id).revision == 2
    updated_universe = repo.update_universe("universe/coast", UniversePatch(expected_revision=1, name={"fr": "Rivage"}))
    assert updated_universe.revision == 2
    with fails("conflict"):
        repo.update_universe("universe/coast", UniversePatch(expected_revision=1, edition_id="other"))


def test_parent_uniqueness_cycles_and_transactional_update(repo):
    for slug in ("a", "b", "c", "d"):
        repo.create_entity(entity(slug))
    repo.create_relation(relation("ab", "location/a", "location/b"))
    repo.create_relation(relation("bc", "location/b", "location/c"))
    with fails("conflict"):
        repo.create_relation(relation("dc", "location/d", "location/c"))
    with fails("conflict"):
        repo.create_relation(relation("ca", "location/c", "location/a"))
    with fails("conflict"):
        repo.update_relation("universe/coast", "relation/ab",
                             RelationPatch(expected_revision=1, source_id="location/c"))
    relations = repo.raw_list_relations("universe/coast")
    assert [(r.id, r.source_id, r.target_id, r.revision) for r in relations] == [
        ("relation/ab", "location/a", "location/b", 1), ("relation/bc", "location/b", "location/c", 1)]
    # The failed reservation/graph edit leaves no partial write or occupied id.
    valid = repo.create_relation(relation("ca", "location/c", "location/d"))
    assert valid.revision == 1
    with fails("conflict"):
        repo.update_relation("universe/coast", "relation/ca", RelationPatch(expected_revision=9, visibility="players"))
    assert repo.raw_list_relations("universe/coast")[-1].visibility == "gm"


def test_cross_universe_and_relation_types(repo):
    repo.create_universe(universe("island"))
    repo.create_entity(entity("port"))
    repo.create_entity(entity("castle", universe="island"))
    repo.create_entity(entity("mara", type="npc"))
    repo.create_entity(entity("guild", type="faction"))
    with fails("not_found"):
        repo.create_relation(relation("cross", "location/port", "location/castle"))
    with fails("validation_error"):
        repo.create_relation(relation("bad", "npc/mara", "location/port"))
    with fails("not_found"):
        repo.update_entity("universe/island", "npc/mara", EntityPatch(expected_revision=1, tags=["x"]))
    with fails("not_found"):
        repo.create_entity(entity("lost", universe="missing"))
    assert repo.raw_list_relations("universe/coast") == []
    assert repo.create_relation(relation("bad", "npc/mara", "faction/guild", "member_of")).kind == "member_of"
    repo.create_entity(entity("another", type="faction"))
    allied = repo.create_relation(relation("allies", "faction/guild", "faction/another", "allied_with"))
    assert allied.source_id < allied.target_id
    with fails("conflict"):
        repo.create_relation(relation("duplicate", "faction/another", "faction/guild", "allied_with"))
    # Storage FK also protects against bypassing service validation.
    with pytest.raises(IntegrityError):
        with Session(repo.engine) as session:
            session.add(Relation(id="relation/bypass", universe_id="universe/coast",
                                 source_id="location/port", target_id="location/castle", kind="contains"))
            session.commit()


def test_deletion_reserved_ids_and_references(repo):
    repo.create_entity(entity("a"))
    repo.create_entity(entity("b"))
    repo.create_relation(relation("ab", "location/a", "location/b"))
    with fails("conflict"):
        repo.delete_entity("universe/coast", "location/a", 1)
    with fails("conflict"):
        repo.delete_relation("universe/coast", "relation/ab", 3)
    repo.delete_relation("universe/coast", "relation/ab", 1)
    with fails("conflict"):
        repo.create_relation(relation("ab", "location/a", "location/b"))
    with fails("validation_error"):
        repo.delete_entity("universe/coast", "location/a", True)
    repo.delete_entity("universe/coast", "location/a", 1)
    with fails("not_found"):
        repo.raw_get_entity("universe/coast", "location/a")
    with fails("conflict"):
        repo.create_entity(entity("a"))
    repo.create_universe(universe("island"))
    # Ids are reserved per universe: the deleted id stays unusable in coast but is free in island (see
    # test_universe_scoped_ids.py).
    assert repo.create_entity(entity("a", universe="island")).universe_id == "universe/island"


def test_postgres_ddl_has_constraints_without_development_specific_sql():
    dialect = postgresql.dialect()
    entity_sql = str(CreateTable(Entity.__table__).compile(dialect=dialect))
    relation_sql = str(CreateTable(Relation.__table__).compile(dialect=dialect))
    assert "FOREIGN KEY(universe_id, source_id)" in relation_sql
    assert "UNIQUE (universe_id, kind, source_id, target_id)" in relation_sql
    assert "visibility IN ('gm','players')" in entity_sql
    index_sql = [str(CreateIndex(index).compile(dialect=dialect)) for index in Relation.__table__.indexes]
    assert any("CREATE UNIQUE INDEX codex_one_location_parent" in sql and "WHERE kind = 'contains'" in sql
               for sql in index_sql)



def test_graph_concurrent_parent_creation_is_serialized(repo):
    from concurrent.futures import ThreadPoolExecutor
    for slug in ("a", "b", "child"):
        repo.create_entity(entity(slug))

    def create(slug):
        try:
            repo.create_relation(relation(slug, f"location/{slug}", "location/child"))
            return "created"
        except DomainError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(create, ["a", "b"]))
    assert sorted(outcomes) == ["conflict", "created"]
    assert len(repo.raw_list_relations("universe/coast")) == 1


def test_migration_refuses_unversioned_or_incomplete_tables(tmp_path):
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'unversioned.db'}"))
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE codex_entity (id TEXT PRIMARY KEY)"))
    with pytest.raises(ValueError, match="Unversioned"):
        migrate(engine)
    engine.dispose()
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'incomplete.db'}"))
    migrate(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE codex_relation"))
    with pytest.raises(ValueError, match="Incomplete"):
        migrate(engine)
    engine.dispose()
