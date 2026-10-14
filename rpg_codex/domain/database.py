"""Explicit baseline migration. Startup never creates or migrates business tables."""
from __future__ import annotations

from sqlalchemy import event, inspect
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine, Session, select

from rpg_codex.config import Settings
from .models import SchemaVersion

SCHEMA_VERSION = 2
MIGRATION_TABLES = {
    1: ("codex_schema_version", "codex_reserved_id", "codex_universe", "codex_entity", "codex_relation"),
    2: ("codex_gm_grant", "codex_service_grant", "codex_campaign_universe", "codex_revelation"),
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
            tables = [SQLModel.metadata.tables[name] for name in names]
            SQLModel.metadata.create_all(connection, tables=tables)
            connection.execute(SchemaVersion.__table__.insert().values(version=version))
            existing.update(names)
    return target_version
