"""Seed a database that still has an older (pre-7) schema.

The current code only writes the current schema, so the data of an "existing installation" is built with the current
code in a scratch SQLite database and transplanted row by row into the older-shaped database (columns that do not exist
there, such as ``codex_reserved_id.universe_id`` before version 7, are dropped)."""
from datetime import datetime, timezone

from sqlalchemy import MetaData, Table, inspect, insert, select

from rpg_codex.config import Settings
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.repository import Repository

ORDER = ("codex_universe", "codex_reserved_id", "codex_entity", "codex_relation", "codex_scenario_position",
         "codex_campaign_universe", "codex_gm_grant", "codex_service_grant", "codex_revelation", "codex_embedding_consent")


def scratch(tmp_path, membership, rules=None):
    """A current-schema (version 7) database and its AccessService, to build the data to transplant."""
    engine = make_engine(Settings(development=True, database_url=f"sqlite:///{tmp_path / 'scratch.db'}"))
    migrate(engine)
    return AccessService(Repository(engine), membership, rules), engine


def utc(value):
    """SQLite hands back naive datetimes that are UTC; PostgreSQL timestamptz columns return aware ones in the session zone."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return value


def same_instants(value):
    """Normalize every datetime of a payload to aware UTC, so a SQLite read and a PostgreSQL read compare by instant."""
    if isinstance(value, dict):
        return {key: same_instants(item) for key, item in value.items()}
    if isinstance(value, list):
        return [same_instants(item) for item in value]
    return utc(value)


def transplant(source, target):
    present = [name for name in ORDER if inspect(target).has_table(name)]
    source_meta, target_meta = MetaData(), MetaData()
    # Reflect first: SQLite serializes connections, so no reflection may happen while a transaction is open.
    tables = [(Table(name, source_meta, autoload_with=source), Table(name, target_meta, autoload_with=target)) for name in present]
    with source.connect() as reader, target.begin() as writer:
        for origin, destination in tables:
            rows = [{key: utc(value) if destination.c[key].type.python_type is datetime and getattr(destination.c[key].type, "timezone", False) else value
                     for key, value in row._mapping.items() if key in destination.c}
                    for row in reader.execute(select(origin))]
            if rows:
                writer.execute(insert(destination), rows)
