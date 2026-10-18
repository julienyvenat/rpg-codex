"""Explicit baseline migration. Startup never creates or migrates business tables."""
from __future__ import annotations

from sqlalchemy import CheckConstraint, MetaData, event, inspect, text
from sqlalchemy.schema import CreateTable
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine, Session, select

from rpg_codex.config import Settings
from .models import SchemaVersion, Entity, Relation, ScenarioPosition

SCHEMA_VERSION = 6
MIGRATION_TABLES = {
    1: ("codex_schema_version", "codex_reserved_id", "codex_universe", "codex_entity", "codex_relation"),
    2: ("codex_gm_grant", "codex_service_grant", "codex_campaign_universe", "codex_revelation"),
    3: ("codex_scenario_position",),
    4: ("codex_document_segment", "codex_index_job", "codex_embedding_consent"),
    5: ("codex_archive_extension",),
    6: (),
}


def make_engine(settings: Settings):
    if settings.database_url is None:
        raise ValueError("CODEX_DATABASE_URL is required")
    sqlite = settings.database_url.startswith("sqlite:")
    kwargs = {"connect_args": {"check_same_thread": False, "timeout": 10}} if sqlite else {"pool_pre_ping": True}
    if sqlite and settings.database_url in ("sqlite://", "sqlite:///:memory:"):
        kwargs["poolclass"] = StaticPool
    engine = create_engine(settings.database_url, **kwargs)
    if sqlite:
        @event.listens_for(engine, "connect")
        def sqlite_connection(connection, _):
            connection.isolation_level = None
            connection.execute("PRAGMA foreign_keys=ON")

        @event.listens_for(engine, "begin")
        def begin(connection):
            # SQLite development serializes graph edits as PostgreSQL's universe row lock does.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    return engine


def _version(connection):
    if not inspect(connection).has_table(SchemaVersion.__tablename__):
        return 0
    versions = sorted(connection.execute(select(SchemaVersion.version)).scalars().all())
    if not versions or versions != list(range(1, max(versions) + 1)) or max(versions) > SCHEMA_VERSION:
        raise ValueError("Unsupported codex schema version")
    return max(versions)


def current_version(engine) -> int:
    with engine.connect() as connection:
        return _version(connection)


BASE_ENTITY_TYPES = "type IN ('location','npc','faction','item','lore')"


def _baseline_tables():
    # Freeze baseline type constraint even when the current model supports more types.
    metadata = MetaData()
    for name in MIGRATION_TABLES[1]:
        SQLModel.metadata.tables[name].to_metadata(metadata)
    entity = metadata.tables["codex_entity"]
    for constraint in list(entity.constraints):
        if isinstance(constraint, CheckConstraint) and "type" in str(constraint.sqltext):
            entity.constraints.remove(constraint)
    entity.append_constraint(CheckConstraint(BASE_ENTITY_TYPES))
    return metadata


V3_ENTITY_TYPES = ("location", "npc", "faction", "item", "lore", "scenario", "act", "scene", "encounter", "clue")
V6_ENTITY_TYPES = V3_ENTITY_TYPES[:4] + ("ability",) + V3_ENTITY_TYPES[4:]


def _type_check(types):
    return "type IN (" + ",".join("'" + value + "'" for value in types) + ")"


def _expand_entity_types(connection, types):
    # Each migration freezes its own type list, whatever the current model allows.
    check = _type_check(types)
    if connection.dialect.name == "postgresql":
        constraints = inspect(connection).get_check_constraints("codex_entity")
        matches = [value for value in constraints if "type" in value["sqltext"] and "location" in value["sqltext"]]
        if len(matches) != 1:
            raise ValueError("Unexpected entity type constraint")
        quote = connection.dialect.identifier_preparer.quote
        connection.exec_driver_sql("ALTER TABLE codex_entity DROP CONSTRAINT " + quote(matches[0]["name"]))
        connection.exec_driver_sql("ALTER TABLE codex_entity ADD CONSTRAINT codex_entity_type_allowed CHECK (" + check + ")")
    else:
        # SQLite cannot ALTER a CHECK. Preserve inbound relation FKs by rebuilding
        # child/parent tables inside one transaction, with FK enforcement kept on.
        existing = set(inspect(connection).get_table_names())
        children = [table for table in (Relation.__table__, ScenarioPosition.__table__) if table.name in existing]
        for table in children:
            connection.exec_driver_sql(f"CREATE TEMP TABLE _backup_{table.name} AS SELECT * FROM {table.name}")
            table.drop(connection)
        metadata = MetaData()
        SQLModel.metadata.tables["codex_universe"].to_metadata(metadata)
        temporary = Entity.__table__.to_metadata(metadata, name="_codex_entity_v3")
        for constraint in list(temporary.constraints):
            if isinstance(constraint, CheckConstraint) and constraint.name == "codex_entity_type_allowed":
                temporary.constraints.remove(constraint)
        temporary.append_constraint(CheckConstraint(check, name="codex_entity_type_allowed"))
        connection.execute(CreateTable(temporary))
        columns = ", ".join(connection.dialect.identifier_preparer.quote(value.name) for value in Entity.__table__.columns)
        connection.exec_driver_sql(f"INSERT INTO _codex_entity_v3 ({columns}) SELECT {columns} FROM codex_entity")
        Entity.__table__.drop(connection)
        connection.exec_driver_sql("ALTER TABLE _codex_entity_v3 RENAME TO codex_entity")
        for index in Entity.__table__.indexes:
            index.create(connection)
        for table in children:
            table.create(connection)
            columns = ", ".join(connection.dialect.identifier_preparer.quote(value.name) for value in table.columns)
            connection.exec_driver_sql(f"INSERT INTO {table.name} ({columns}) SELECT {columns} FROM _backup_{table.name}")
            connection.exec_driver_sql(f"DROP TABLE _backup_{table.name}")
        if connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Invalid references after migration")


def migrate(engine, *, target_version=SCHEMA_VERSION) -> int:
    if type(target_version) is not int or not 1 <= target_version <= SCHEMA_VERSION:
        raise ValueError("Unsupported target schema version")
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(72836102)")
        current = _version(connection)
        if current > target_version:
            raise ValueError("Schema downgrades are not supported")
        existing = set(inspect(connection).get_table_names())
        expected = {name for version in range(1, current + 1) for name in MIGRATION_TABLES[version]}
        if not expected.issubset(existing):
            raise ValueError("Incomplete codex schema")
        for version in range(current + 1, target_version + 1):
            names = MIGRATION_TABLES[version]
            if any(name in existing for name in names):
                raise ValueError("Unversioned codex tables require manual repair")
            if version == 1:
                _baseline_tables().create_all(connection)
            elif version == 3:
                _expand_entity_types(connection, V3_ENTITY_TYPES)
                SQLModel.metadata.tables["codex_scenario_position"].create(connection)
            elif version == 6:
                _expand_entity_types(connection, V6_ENTITY_TYPES)
            else:
                if version == 4:
                    if connection.dialect.name == "postgresql":
                        # Requires an operator-provisioned pgvector extension, never installs system packages.
                        available = connection.exec_driver_sql("SELECT 1 FROM pg_extension WHERE extname='vector'").first()
                        if available is None:
                            raise ValueError("pgvector extension is required")
                    else:
                        connection.exec_driver_sql("CREATE VIRTUAL TABLE temp.codex_fts_probe USING fts5(body)")
                        connection.exec_driver_sql("DROP TABLE temp.codex_fts_probe")
                tables = [SQLModel.metadata.tables[name] for name in names]
                SQLModel.metadata.create_all(connection, tables=tables)
            connection.execute(SchemaVersion.__table__.insert().values(version=version))
            existing.update(names)
            if version == 4:
                # Bootstrap current entities as jobs without reading prose outside the database.
                from hashlib import sha256
                from .models import IndexJob
                rows = connection.exec_driver_sql("SELECT id, universe_id, revision FROM codex_entity").all()
                for resource_id, universe_id, revision in rows:
                    job_id = sha256(f"{resource_id}:{revision}".encode()).hexdigest()
                    connection.execute(IndexJob.__table__.insert().values(id=job_id, resource_id=resource_id,
                        universe_id=universe_id, revision=revision, operation="upsert", state="queued", attempts=0))
    return target_version
