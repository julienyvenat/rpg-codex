"""Explicit baseline migration. Startup never creates or migrates business tables."""
from __future__ import annotations

from sqlalchemy import event, inspect
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine, Session, select

from rpg_codex.config import Settings
from .models import SchemaVersion

SCHEMA_VERSION = 1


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


def current_version(engine) -> int:
    with engine.connect() as connection:
        if not inspect(connection).has_table(SchemaVersion.__tablename__):
            return 0
        versions = connection.execute(select(SchemaVersion.version)).scalars().all()
        if versions != [SCHEMA_VERSION]:
            raise ValueError("Unsupported codex schema version")
        return SCHEMA_VERSION


def migrate(engine) -> int:
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # Serialize explicit migration processes, without touching another service's tables.
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(72836102)")
        has_version = inspect(connection).has_table(SchemaVersion.__tablename__)
        if has_version:
            versions = connection.execute(select(SchemaVersion.version)).scalars().all()
            if versions != [SCHEMA_VERSION]:
                raise ValueError("Unsupported codex schema version")
            expected = {table.name for table in SQLModel.metadata.sorted_tables if table.name.startswith("codex_")}
            if not expected.issubset(inspect(connection).get_table_names()):
                raise ValueError("Incomplete codex schema")
            return SCHEMA_VERSION
        tables = [table for table in SQLModel.metadata.sorted_tables if table.name.startswith("codex_")]
        if any(inspect(connection).has_table(table.name) for table in tables):
            raise ValueError("Unversioned codex tables require manual repair")
        SQLModel.metadata.create_all(connection, tables=tables)
        connection.execute(SchemaVersion.__table__.insert().values(version=SCHEMA_VERSION))
    return SCHEMA_VERSION
