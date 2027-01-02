"""Explicit baseline migration. Startup never creates or migrates business tables."""
from __future__ import annotations

from hashlib import sha256

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, Integer, JSON, MetaData,
                        PrimaryKeyConstraint, Table, UniqueConstraint, event, inspect, text)
from sqlalchemy.schema import CreateTable
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine, Session, select
from sqlmodel.sql.sqltypes import AutoString

from rpg_codex.config import Settings
from .models import (DEFAULT_WALL_HEIGHT, CopyBaseline, UniverseCopy, Entity, HistoryEntry, IndexJob, MapFile, MapPlace, NpcIdentity, PendingChange, PlaceKnowledge, PreparationRequest, PreparedElement, Provenance, Relation,
                     ReservedId, RulesEditionSeen, ScenarioPosition, SchemaVersion, Song, TextOnlyWait, Universe, UniverseMap, UniverseTask, WriteJournal, utc_now)

SCHEMA_VERSION = 37
MIGRATION_TABLES = {
    1: ("codex_schema_version", "codex_reserved_id", "codex_universe", "codex_entity", "codex_relation"),
    2: ("codex_gm_grant", "codex_service_grant", "codex_campaign_universe", "codex_revelation"),
    3: ("codex_scenario_position",),
    4: ("codex_document_segment", "codex_index_job", "codex_embedding_consent"),
    5: ("codex_archive_extension",),
    6: (),
    7: (),
    8: ("codex_house_rule",),
    9: ("codex_universe_version", "codex_version_baseline"),
    10: ("codex_provenance",),
    11: ("codex_prepared_element", "codex_preparation_request", "codex_improvisation", "codex_scenario_usage"),
    12: ("codex_pending_change", "codex_write_journal", "codex_universe_task"),
    13: ("codex_map", "codex_map_place"),
    14: ("codex_npc_identity",),
    15: (),
    16: ("codex_visual_effect", "codex_art_direction"),  # effets visuels de combat, lot 4 (EV-9, EV-10)
    17: (),  # butin préparé et improvisé, lot 2 (BU-8, BU-9) : type d'élément préparé « loot »
    18: (),  # marchand préparé, lot 4 (BU-15) : type d'élément préparé « merchant »
    19: (),  # terrain difficile des cartes, CDC Mesure des distances, lot 4 (MD-15)
    20: (),  # zones d'altitude et hauteur des murs des cartes, CDC Hauteur et altitude, lot 2 (HA-5, HA-7)
    21: ("codex_random_table",),  # tables aléatoires des univers, CDC Tables aléatoires, lot 0 (TA-2 à TA-4)
    22: (),  # proposition des tables par l'IA, CDC Tables aléatoires, lot 1 (TA-2) : tâche « random_tables »
    23: ("codex_place_knowledge",),  # niveaux, zones, lieux connus et entendus, CDC Carte du monde et voyages, lot 0
    24: ("codex_music_request", "codex_music_track"),  # bibliothèque musicale de l'univers, CDC Musique générée, lot 2
    25: ("codex_song",),  # chansons du monde du jeu, CDC Musique générée, lot 5 (MG-12 à MG-14)
    26: (),  # fiche « direction artistique » complète, CDC Direction artistique par univers, lot 0 (DAU-1, DAU-2)
    27: ("codex_share", "codex_share_recipient", "codex_shared_campaign"),  # partage d'univers, lot 0 (PU-1 à PU-4)
    28: ("codex_world", "codex_world_campaign", "codex_world_event"),  # monde partagé, lot 3 (PU-8 à PU-12)
    29: ("codex_text_only_wait", "codex_rules_edition"),  # systèmes compatibles, rattachement (CDC Systèmes de règles, lot 3)
    30: ("codex_history",),  # co-création, lot 2 (PU-17 à PU-21) : historique, propositions des contributeurs
    31: ("codex_universe_copy", "codex_copy_baseline"),  # copies d'univers partagé, lot 1 (PU-13 à PU-16)
    32: (),  # bibliothèque publique, lot 4 (PU-22, PU-24) : genre et illustration de l'univers, retrait par la modération
    33: (),  # direction artistique, lot 2 (DAU-9) : tâche « art_direction » (proposition de la fiche, planche de référence)
    34: ("codex_map_file",),  # cartes 3D, lot 1 (DC-1, DC-3 à DC-5) : voie, version, auteur, fichiers du paquet
    35: ("codex_campaign_maps", "codex_map_snapshot"),  # cartes 3D, lot 3 (DC-17) : versions épinglées par campagne
    36: (),  # tables personnelles du MJ, CDC Tables aléatoires v1.1 (TA-13) : les tables existantes restent de l'univers
    37: ("codex_style_precision",),  # direction artistique, lot 3 (DAU-12) : précisions de style par élément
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


def index_job_id(universe_id, resource_id, revision):
    """Job ids are per universe: the same local resource id may exist in several universes."""
    return sha256(f"{universe_id}:{resource_id}:{revision}".encode()).hexdigest()


def _legacy_job_id(resource_id, revision):
    return sha256(f"{resource_id}:{revision}".encode()).hexdigest()


def _timestamp(name):
    return Column(name, DateTime(timezone=True), nullable=False, default=utc_now)


def _legacy_tables(metadata):
    """Schema 1-6 shape of the tables whose identity changed in version 7 (ids unique globally, not per universe).

    Frozen on purpose: migrations 1-6 keep creating exactly what existing installations hold, and migration 7 converts
    it. Never edit these definitions; change ``models.py`` and add a migration instead."""
    SQLModel.metadata.tables["codex_universe"].to_metadata(metadata)
    universe_fk = lambda: ForeignKeyConstraint(["universe_id"], ["codex_universe.id"])
    Table("codex_reserved_id", metadata, Column("id", AutoString(200), primary_key=True),
          Column("deleted", Boolean, nullable=False))
    versioned = lambda: (Column("revision", Integer, nullable=False), _timestamp("created_at"), _timestamp("updated_at"))
    Table("codex_entity", metadata, *versioned(), Column("id", AutoString(200), primary_key=True),
          Column("universe_id", AutoString, nullable=False, index=True), Column("type", AutoString, nullable=False, index=True),
          Column("name", JSON, nullable=False), Column("body", JSON), Column("visibility", AutoString, nullable=False),
          Column("field_visibility", JSON, nullable=False), Column("data", JSON, nullable=False),
          Column("tags", JSON, nullable=False), Column("sources", JSON, nullable=False),
          universe_fk(), UniqueConstraint("universe_id", "id"),
          CheckConstraint("type IN ('location','npc','faction','item','ability','lore','scenario','act','scene','encounter','clue')",
                          name="codex_entity_type_allowed"),
          CheckConstraint("visibility IN ('gm','players')"), CheckConstraint("revision >= 1"))
    Table("codex_relation", metadata, *versioned(), Column("id", AutoString(200), primary_key=True),
          Column("universe_id", AutoString, nullable=False, index=True), Column("source_id", AutoString, nullable=False),
          Column("target_id", AutoString, nullable=False), Column("kind", AutoString, nullable=False),
          Column("visibility", AutoString, nullable=False), Column("field_visibility", JSON, nullable=False),
          universe_fk(),
          ForeignKeyConstraint(["universe_id", "source_id"], ["codex_entity.universe_id", "codex_entity.id"]),
          ForeignKeyConstraint(["universe_id", "target_id"], ["codex_entity.universe_id", "codex_entity.id"]),
          UniqueConstraint("universe_id", "kind", "source_id", "target_id"),
          CheckConstraint("kind IN ('contains','member_of','located_in','knows','allied_with','opposed_to','related_to')"),
          CheckConstraint("visibility IN ('gm','players')"), CheckConstraint("source_id <> target_id"),
          CheckConstraint("revision >= 1"),
          Index("codex_one_location_parent", "target_id", unique=True,
                sqlite_where=text("kind = 'contains'"), postgresql_where=text("kind = 'contains'")))
    Table("codex_scenario_position", metadata, Column("entity_id", AutoString(200), primary_key=True),
          Column("universe_id", AutoString, nullable=False, index=True), Column("parent_id", AutoString(200), nullable=False, index=True),
          Column("child_type", AutoString, nullable=False), Column("position", Integer, nullable=False),
          ForeignKeyConstraint(["universe_id", "entity_id"], ["codex_entity.universe_id", "codex_entity.id"]),
          ForeignKeyConstraint(["universe_id", "parent_id"], ["codex_entity.universe_id", "codex_entity.id"]),
          UniqueConstraint("universe_id", "parent_id", "child_type", "position"),
          CheckConstraint("child_type IN ('act','scene','encounter','clue')"), CheckConstraint("position >= 0"))
    Table("codex_index_job", metadata, Column("id", AutoString(64), primary_key=True),
          Column("universe_id", AutoString, nullable=False, index=True), Column("resource_id", AutoString(200), nullable=False, index=True),
          Column("revision", Integer, nullable=False), Column("operation", AutoString, nullable=False),
          Column("state", AutoString, nullable=False), Column("attempts", Integer, nullable=False),
          Column("error_code", AutoString), _timestamp("created_at"), universe_fk(),
          UniqueConstraint("resource_id", "revision"),
          CheckConstraint("operation IN ('upsert','delete')"), CheckConstraint("state IN ('queued','done','stale','error')"))
    return metadata


def legacy_table(name):
    """Schema 1-6 definition of one of the version-7 tables (for the migration chain and its tests)."""
    return _legacy_tables(MetaData()).tables[name]


BASE_ENTITY_TYPES = "type IN ('location','npc','faction','item','lore')"


def _baseline_tables():
    # Freeze baseline type constraint even when the current model supports more types.
    metadata = _legacy_tables(MetaData())
    SQLModel.metadata.tables["codex_schema_version"].to_metadata(metadata)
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
        legacy = _legacy_tables(MetaData())
        entity_table = legacy.tables["codex_entity"]
        children = [legacy.tables[name] for name in ("codex_relation", "codex_scenario_position") if name in existing]
        for table in children:
            connection.exec_driver_sql(f"CREATE TEMP TABLE _backup_{table.name} AS SELECT * FROM {table.name}")
            table.drop(connection)
        metadata = MetaData()
        SQLModel.metadata.tables["codex_universe"].to_metadata(metadata)
        temporary = entity_table.to_metadata(metadata, name="_codex_entity_v3")
        for constraint in list(temporary.constraints):
            if isinstance(constraint, CheckConstraint) and constraint.name == "codex_entity_type_allowed":
                temporary.constraints.remove(constraint)
        temporary.append_constraint(CheckConstraint(check, name="codex_entity_type_allowed"))
        connection.execute(CreateTable(temporary))
        columns = ", ".join(connection.dialect.identifier_preparer.quote(value.name) for value in entity_table.columns)
        connection.exec_driver_sql(f"INSERT INTO _codex_entity_v3 ({columns}) SELECT {columns} FROM codex_entity")
        entity_table.drop(connection)
        connection.exec_driver_sql("ALTER TABLE _codex_entity_v3 RENAME TO codex_entity")
        for index in entity_table.indexes:
            index.create(connection)
        for table in children:
            table.create(connection)
            columns = ", ".join(connection.dialect.identifier_preparer.quote(value.name) for value in table.columns)
            connection.exec_driver_sql(f"INSERT INTO {table.name} ({columns}) SELECT {columns} FROM _backup_{table.name}")
            connection.exec_driver_sql(f"DROP TABLE _backup_{table.name}")
        if connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Invalid references after migration")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 7: entity/relation/reservation identity is (universe, id) instead of a global id.
# Idempotent (each step inspects the live schema and skips what is already converted), lossless (row counts are checked
# inside the transaction, which is rolled back on any mismatch) and transactional on both PostgreSQL and SQLite.
# ---------------------------------------------------------------------------------------------------------------------
V7_TABLES = ("codex_reserved_id", "codex_entity", "codex_relation", "codex_scenario_position", "codex_index_job")
RESERVED_UNIVERSE = """COALESCE(
    (SELECT e.universe_id FROM codex_entity e WHERE e.id = {r}.id),
    (SELECT x.universe_id FROM codex_relation x WHERE x.id = {r}.id),
    (SELECT u.id FROM codex_universe u WHERE u.id = {r}.id),
    (SELECT v.universe_id FROM codex_revelation v WHERE v.id = {r}.id),
    (SELECT g.universe_id FROM codex_service_grant g WHERE g.id = {r}.id),
    (SELECT MIN(j.universe_id) FROM codex_index_job j WHERE j.resource_id = {r}.id),
    '')"""


def _count(connection, table):
    return connection.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar_one()


def _pk(connection, table):
    return inspect(connection).get_pk_constraint(table)


def _job_unique_is_global(connection):
    return any(set(value["column_names"]) == {"resource_id", "revision"}
               for value in inspect(connection).get_unique_constraints("codex_index_job"))


def _location_index_is_global(connection):
    return any(value["name"] == "codex_one_location_parent" and list(value["column_names"]) != ["universe_id", "target_id"]
               for value in inspect(connection).get_indexes("codex_relation"))


def _v7_pending(connection):
    """Names of the version-7 tables that still have the pre-7 identity (empty once the migration is complete)."""
    inspector = inspect(connection)
    pending = []
    if "universe_id" not in {value["name"] for value in inspector.get_columns("codex_reserved_id")} \
            or set(_pk(connection, "codex_reserved_id")["constrained_columns"]) != {"id", "universe_id"}:
        pending.append("codex_reserved_id")
    if set(_pk(connection, "codex_entity")["constrained_columns"]) != {"id", "universe_id"}:
        pending.append("codex_entity")
    if set(_pk(connection, "codex_relation")["constrained_columns"]) != {"id", "universe_id"} or _location_index_is_global(connection):
        pending.append("codex_relation")
    if set(_pk(connection, "codex_scenario_position")["constrained_columns"]) != {"entity_id", "universe_id"}:
        pending.append("codex_scenario_position")
    if _job_unique_is_global(connection):
        pending.append("codex_index_job")
    return pending


def _sqlite_rebuild(connection, table, select=None):
    """Recreate ``table`` from the current model, copying its rows (SQLite cannot ALTER a primary key)."""
    quote = connection.dialect.identifier_preparer.quote
    backup = f"_backup_{table.name}"
    connection.exec_driver_sql(f"CREATE TEMP TABLE {backup} AS SELECT * FROM {table.name}")
    table.drop(connection)
    table.create(connection)
    columns = ", ".join(quote(value.name) for value in table.columns)
    connection.exec_driver_sql(f"INSERT INTO {table.name} ({columns}) SELECT {select or columns} FROM {backup}")
    connection.exec_driver_sql(f"DROP TABLE {backup}")


def _postgres_primary_key(connection, table, columns):
    value = _pk(connection, table)
    if set(value["constrained_columns"]) == set(columns):
        return
    quote = connection.dialect.identifier_preparer.quote
    if value["name"]:
        connection.exec_driver_sql(f"ALTER TABLE {table} DROP CONSTRAINT {quote(value['name'])}")
    connection.exec_driver_sql(f"ALTER TABLE {table} ADD CONSTRAINT {table}_pkey PRIMARY KEY ({', '.join(columns)})")


def _scope_ids_per_universe(connection):
    pending = _v7_pending(connection)
    if not pending:
        return
    before = {name: _count(connection, name) for name in V7_TABLES}
    if connection.dialect.name == "postgresql":
        if "codex_reserved_id" in pending:
            if "universe_id" not in {value["name"] for value in inspect(connection).get_columns("codex_reserved_id")}:
                connection.exec_driver_sql("ALTER TABLE codex_reserved_id ADD COLUMN universe_id VARCHAR(200)")
            connection.exec_driver_sql("UPDATE codex_reserved_id SET universe_id = " + RESERVED_UNIVERSE.format(r="codex_reserved_id")
                                       + " WHERE universe_id IS NULL")
            connection.exec_driver_sql("ALTER TABLE codex_reserved_id ALTER COLUMN universe_id SET NOT NULL")
            _postgres_primary_key(connection, "codex_reserved_id", ("id", "universe_id"))
        for table, columns in (("codex_entity", ("id", "universe_id")), ("codex_relation", ("id", "universe_id")),
                               ("codex_scenario_position", ("entity_id", "universe_id"))):
            if table in pending:
                _postgres_primary_key(connection, table, columns)
        if _location_index_is_global(connection):
            connection.exec_driver_sql("DROP INDEX codex_one_location_parent")
            connection.exec_driver_sql("CREATE UNIQUE INDEX codex_one_location_parent ON codex_relation (universe_id, target_id) "
                                       "WHERE kind = 'contains'")
        if _job_unique_is_global(connection):
            for value in inspect(connection).get_unique_constraints("codex_index_job"):
                if set(value["column_names"]) == {"resource_id", "revision"}:
                    connection.exec_driver_sql("ALTER TABLE codex_index_job DROP CONSTRAINT "
                                               + connection.dialect.identifier_preparer.quote(value["name"]))
            connection.exec_driver_sql("ALTER TABLE codex_index_job ADD CONSTRAINT codex_index_job_universe_id_resource_id_revision_key "
                                       "UNIQUE (universe_id, resource_id, revision)")
    else:
        if "codex_reserved_id" in pending:
            if "universe_id" in {value["name"] for value in inspect(connection).get_columns("codex_reserved_id")}:
                select = "id, universe_id, deleted"
            else:
                select = "id, " + RESERVED_UNIVERSE.format(r="_backup_codex_reserved_id") + ", deleted"
            _sqlite_rebuild(connection, ReservedId.__table__, select)
        if "codex_index_job" in pending:
            _sqlite_rebuild(connection, IndexJob.__table__)
        if {"codex_entity", "codex_relation", "codex_scenario_position"} & set(pending):
            children = (Relation.__table__, ScenarioPosition.__table__)
            for table in children:
                connection.exec_driver_sql(f"CREATE TEMP TABLE _backup_{table.name} AS SELECT * FROM {table.name}")
                table.drop(connection)
            _sqlite_rebuild(connection, Entity.__table__)
            quote = connection.dialect.identifier_preparer.quote
            for table in children:
                table.create(connection)
                columns = ", ".join(quote(value.name) for value in table.columns)
                connection.exec_driver_sql(f"INSERT INTO {table.name} ({columns}) SELECT {columns} FROM _backup_{table.name}")
                connection.exec_driver_sql(f"DROP TABLE _backup_{table.name}")
    # Job ids now include the universe; rows keep their (universe, resource, revision) identity.
    for old, universe_id, resource_id, revision in connection.exec_driver_sql(
            "SELECT id, universe_id, resource_id, revision FROM codex_index_job").all():
        new = index_job_id(universe_id, resource_id, revision)
        if new != old:
            connection.execute(text("UPDATE codex_index_job SET id = :new WHERE id = :old"), {"new": new, "old": old})
    if {name: _count(connection, name) for name in V7_TABLES} != before or _v7_pending(connection):
        raise ValueError("Identity migration did not preserve the data")
    if connection.dialect.name == "sqlite" and connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Invalid references after migration")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 10 (CDC « Créer un univers par chat », lot 0): entity types race/calendar and the provenance table.
# Runs on the version-7 identity, so SQLite rebuilds the current (universe, id) shape with the frozen type list below.
# ---------------------------------------------------------------------------------------------------------------------
V10_ENTITY_TYPES = V6_ENTITY_TYPES + ("race", "calendar")


def _expand_entity_types_v10(connection):
    check = _type_check(V10_ENTITY_TYPES)
    if connection.dialect.name == "postgresql":
        constraints = inspect(connection).get_check_constraints("codex_entity")
        matches = [value for value in constraints if "type" in value["sqltext"] and "location" in value["sqltext"]]
        if len(matches) != 1:
            raise ValueError("Unexpected entity type constraint")
        quote = connection.dialect.identifier_preparer.quote
        connection.exec_driver_sql("ALTER TABLE codex_entity DROP CONSTRAINT " + quote(matches[0]["name"]))
        connection.exec_driver_sql("ALTER TABLE codex_entity ADD CONSTRAINT codex_entity_type_allowed CHECK (" + check + ")")
        return
    before = _count(connection, "codex_entity")
    metadata = MetaData()
    SQLModel.metadata.tables["codex_universe"].to_metadata(metadata)
    entity = Entity.__table__.to_metadata(metadata)
    for constraint in list(entity.constraints):
        if isinstance(constraint, CheckConstraint) and constraint.name == "codex_entity_type_allowed":
            entity.constraints.remove(constraint)
    entity.append_constraint(CheckConstraint(check, name="codex_entity_type_allowed"))
    quote = connection.dialect.identifier_preparer.quote
    children = (Relation.__table__, ScenarioPosition.__table__)
    for table in children:
        connection.exec_driver_sql(f"CREATE TEMP TABLE _backup_{table.name} AS SELECT * FROM {table.name}")
        table.drop(connection)
    _sqlite_rebuild(connection, entity)
    for table in children:
        table.create(connection)
        columns = ", ".join(quote(value.name) for value in table.columns)
        connection.exec_driver_sql(f"INSERT INTO {table.name} ({columns}) SELECT {columns} FROM _backup_{table.name}")
        connection.exec_driver_sql(f"DROP TABLE _backup_{table.name}")
    if _count(connection, "codex_entity") != before or connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Entity type migration did not preserve the data")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 13 (CDC « Créer un univers par chat », lots 6 et 8) : cartes et lieux placés, système de règles nommé d'un
# univers en texte seul, cartes admises dans l'avant / après et le journal d'annulation. La colonne est ajoutée (nullable) ;
# une base créée d'un coup la porte déjà depuis la version 1, dont la table univers suit le modèle courant.
# ---------------------------------------------------------------------------------------------------------------------
def _maps_and_rules_system_v13(connection):
    if "rules_system" not in {value["name"] for value in inspect(connection).get_columns("codex_universe")}:
        connection.exec_driver_sql("ALTER TABLE codex_universe ADD COLUMN rules_system VARCHAR(100)")
    UniverseMap.__table__.create(connection)
    MapPlace.__table__.create(connection)
    # Les cartes entrent dans l'avant / après et le journal d'annulation de la migration 12.
    check = "resource_kind IN ('universe','entity','relation','map')"
    for table, name in ((PendingChange.__table__, "codex_pending_kind"), (WriteJournal.__table__, "codex_journal_kind")):
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql(f"ALTER TABLE {table.name} DROP CONSTRAINT {name}")
            connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD CONSTRAINT {name} CHECK ({check})")
        else:
            _sqlite_rebuild(connection, table)


# ---------------------------------------------------------------------------------------------------------------------
# Migration 14 (CDC « Identité visuelle et sonore des PNJ », lots 2 et 4) : identités des PNJ et des types de créatures,
# tâches « répliques fétiches » et « cri » dans la liste de tâches de l'univers.
# ---------------------------------------------------------------------------------------------------------------------
def _npc_identity_v14(connection):
    NpcIdentity.__table__.create(connection)
    _task_kinds(connection)


def _task_kinds(connection):
    """La contrainte des types de tâches suit le modèle (migrations 14, 22 et 33)."""
    table = UniverseTask.__table__
    if connection.dialect.name == "postgresql":
        check = next(value for value in table.constraints if getattr(value, "name", None) == "codex_task_kind")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} DROP CONSTRAINT codex_task_kind")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD CONSTRAINT codex_task_kind CHECK ({check.sqltext})")
    else:
        _sqlite_rebuild(connection, table)


# ---------------------------------------------------------------------------------------------------------------------
# Migration 15 (CDC « Murs, portes, vision et éclairage », lot 0) : murs et lumières enregistrés avec chaque carte (listes
# vides pour les cartes existantes) et source « uvtt » (Universal VTT : Dungeondraft, Dungeon Alchemist).
# ---------------------------------------------------------------------------------------------------------------------
def _map_walls_v15(connection):
    # Une base créée d'un coup porte déjà les colonnes : la migration 13 crée la table depuis le modèle courant.
    table = UniverseMap.__table__
    present = {value["name"] for value in inspect(connection).get_columns(table.name)}
    if connection.dialect.name == "postgresql":
        for name in ("walls", "lights"):
            if name not in present:
                connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {name} JSON NOT NULL DEFAULT '[]'")
                connection.exec_driver_sql(f"ALTER TABLE {table.name} ALTER COLUMN {name} DROP DEFAULT")
        check = next(value for value in table.constraints if getattr(value, "name", None) == "codex_map_source")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} DROP CONSTRAINT codex_map_source")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD CONSTRAINT codex_map_source CHECK ({check.sqltext})")
        return
    if {"walls", "lights"} <= present:
        return
    # SQLite : la table est recréée ; les lieux placés, qui la référencent, sont mis de côté le temps de la copie.
    connection.exec_driver_sql("CREATE TEMP TABLE _backup_codex_map_place AS SELECT * FROM codex_map_place")
    connection.exec_driver_sql("DELETE FROM codex_map_place")
    quote = connection.dialect.identifier_preparer.quote
    # Les colonnes des migrations 19 et 20 manquent aussi à une table antérieure aux murs : la reconstruction les ajoute
    # vides (hauteur de mur par défaut : 3 m).
    # Idem pour le niveau et les zones de la migration 23 (la carte du monde est de niveau « world ») et pour la voie, la
    # version, l'auteur et la description 3D de la migration 34.
    columns = ", ".join("'[]'" if value.name in ("walls", "lights", "difficult_terrain", "elevation_zones", "areas")
                        else str(DEFAULT_WALL_HEIGHT) if value.name == "wall_height"
                        else "CASE WHEN world THEN 'world' ELSE 'place' END" if value.name == "level"
                        else {"way": "'2d'", "version": "1", "author": "NULL", "scene3d": "NULL"}.get(value.name, quote(value.name))
                        for value in table.columns)
    _sqlite_rebuild(connection, table, columns)
    connection.exec_driver_sql("INSERT INTO codex_map_place SELECT * FROM _backup_codex_map_place")
    connection.exec_driver_sql("DROP TABLE _backup_codex_map_place")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 19 (CDC « Mesure des distances », lot 4) : terrain difficile enregistré avec chaque carte (MD-15), liste vide
# pour les cartes existantes.
# ---------------------------------------------------------------------------------------------------------------------
def _map_terrain_v19(connection):
    # Une base créée d'un coup, ou reconstruite par la migration 15, porte déjà la colonne.
    table = UniverseMap.__table__
    if "difficult_terrain" in {value["name"] for value in inspect(connection).get_columns(table.name)}:
        return
    connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN difficult_terrain JSON NOT NULL DEFAULT '[]'")
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"ALTER TABLE {table.name} ALTER COLUMN difficult_terrain DROP DEFAULT")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 20 (CDC « Hauteur et altitude », lot 2) : zones d'altitude (HA-5) et hauteur par défaut des murs (HA-7)
# enregistrées avec chaque carte ; liste vide et 3 m pour les cartes existantes.
# ---------------------------------------------------------------------------------------------------------------------
def _map_elevation_v20(connection):
    # Une base créée d'un coup, ou reconstruite par la migration 15, porte déjà les colonnes.
    table = UniverseMap.__table__
    present = {value["name"] for value in inspect(connection).get_columns(table.name)}
    postgresql = connection.dialect.name == "postgresql"
    for name, definition in (("elevation_zones", "JSON NOT NULL DEFAULT '[]'"),
                             ("wall_height", f"FLOAT NOT NULL DEFAULT {DEFAULT_WALL_HEIGHT}")):
        if name in present:
            continue
        connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {name} {definition}")
        if postgresql:
            connection.exec_driver_sql(f"ALTER TABLE {table.name} ALTER COLUMN {name} DROP DEFAULT")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 23 (CDC « Carte du monde et voyages », lot 0) : niveau de chaque carte (la carte du monde existante devient
# « world », les autres « place »), zones des cartes (vides), lieux placés connus au départ (aucun) et connaissance des
# lieux par campagne (table neuve).
# ---------------------------------------------------------------------------------------------------------------------
def _world_maps_v23(connection):
    # Une base créée d'un coup porte déjà les colonnes : la migration 13 crée les tables depuis le modèle courant.
    PlaceKnowledge.__table__.create(connection)
    postgresql = connection.dialect.name == "postgresql"
    present = {value["name"] for value in inspect(connection).get_columns("codex_map")}
    if "level" not in present:
        check = "" if postgresql else " CHECK (level IN ('world','region','place'))"
        connection.exec_driver_sql(f"ALTER TABLE codex_map ADD COLUMN level VARCHAR(10) NOT NULL DEFAULT 'place'{check}")
        if postgresql:
            connection.exec_driver_sql("ALTER TABLE codex_map ADD CONSTRAINT codex_map_level "
                                       "CHECK (level IN ('world','region','place'))")
        connection.exec_driver_sql("UPDATE codex_map SET level = 'world' WHERE world")
    if "areas" not in present:
        connection.exec_driver_sql("ALTER TABLE codex_map ADD COLUMN areas JSON NOT NULL DEFAULT '[]'")
    if "known" not in {value["name"] for value in inspect(connection).get_columns("codex_map_place")}:
        connection.exec_driver_sql("ALTER TABLE codex_map_place ADD COLUMN known BOOLEAN NOT NULL DEFAULT false")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 25 (CDC « Musique générée en local », lot 5) : chansons du monde du jeu, et leur trace sur les demandes et
# les morceaux de la bibliothèque (rien pour les morceaux instrumentaux existants).
# ---------------------------------------------------------------------------------------------------------------------
def _songs_v25(connection):
    Song.__table__.create(connection)
    # Une base créée d'un coup porte déjà les colonnes : la migration 24 crée les tables depuis le modèle courant.
    present = {value["name"] for value in inspect(connection).get_columns("codex_music_request")}
    if "song_id" not in present:
        connection.exec_driver_sql("ALTER TABLE codex_music_request ADD COLUMN song_id VARCHAR(60)")
    if "song" not in present:
        connection.exec_driver_sql("ALTER TABLE codex_music_request ADD COLUMN song JSON")
    if "song" not in {value["name"] for value in inspect(connection).get_columns("codex_music_track")}:
        connection.exec_driver_sql("ALTER TABLE codex_music_track ADD COLUMN song JSON")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 26 (CDC « Direction artistique par univers », lot 0) : parties images, son, voix, interface et notes du MJ de la
# fiche, à côté des effets (migration 16). Tout est vide au départ : la charte commune s'applique.
# ---------------------------------------------------------------------------------------------------------------------
def _art_direction_v26(connection):
    # Une base créée d'un coup porte déjà les colonnes : la migration 16 crée la table depuis le modèle courant.
    present = {value["name"] for value in inspect(connection).get_columns("codex_art_direction")}
    for name, kind in (("status", "VARCHAR(20)"), *((part, "JSON") for part in ("images", "sound", "voice", "interface", "gm_notes"))):
        if name not in present:
            connection.exec_driver_sql(f"ALTER TABLE codex_art_direction ADD COLUMN {name} {kind}")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 29 (CDC « Systèmes de règles multiples », lot 3) : systèmes compatibles d'un univers (SR-6). Chaque univers
# existant se joue avec sa seule édition ; une base créée d'un coup porte déjà la colonne (table univers du modèle courant).
# Les univers de base en texte seul attendent leur système depuis leur création (SR-9).
# ---------------------------------------------------------------------------------------------------------------------
def _universe_editions_v29(connection):
    if "editions" not in {value["name"] for value in inspect(connection).get_columns("codex_universe")}:
        connection.exec_driver_sql("ALTER TABLE codex_universe ADD COLUMN editions JSON")
    table = Universe.__table__
    for universe_id, edition_id, editions in connection.execute(select(table.c.id, table.c.edition_id, table.c.editions)).all():
        if editions is None:
            connection.execute(table.update().where(table.c.id == universe_id).values(editions=[edition_id]))
    TextOnlyWait.__table__.create(connection)
    RulesEditionSeen.__table__.create(connection)
    versions = {row[0] for row in connection.exec_driver_sql("SELECT universe_id FROM codex_universe_version")}
    for universe_id, created_at in connection.execute(select(table.c.id, table.c.created_at).where(
            table.c.edition_id == "text-only")).all():
        if universe_id not in versions:
            connection.execute(TextOnlyWait.__table__.insert().values(universe_id=universe_id, since=created_at))


# ---------------------------------------------------------------------------------------------------------------------
# Migration 17 (CDC « Butin, inventaire de groupe et commerce », lot 2) : type d'élément préparé « loot » (BU-8, BU-9).
# Migration 18 (lot 4) rejoue la même reconstruction pour le type « merchant » (BU-15).
# ---------------------------------------------------------------------------------------------------------------------
def _prepared_loot_v17(connection):
    table = PreparedElement.__table__
    if connection.dialect.name == "postgresql":
        check = next(value for value in table.constraints if getattr(value, "name", None) == "codex_prepared_kind")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} DROP CONSTRAINT codex_prepared_kind")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD CONSTRAINT codex_prepared_kind CHECK ({check.sqltext})")
    else:
        before = _count(connection, table.name)
        _sqlite_rebuild(connection, table)
        if _count(connection, table.name) != before:
            raise ValueError("Prepared element migration did not preserve the data")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 30 (CDC « Partage d'univers, monde partagé et co-création », lot 2) : historique des modifications (PU-19) ;
# propositions des contributeurs dans la file de l'avant / après (PU-17) : création possible, provenance et nom.
# ---------------------------------------------------------------------------------------------------------------------
def _cocreation_v30(connection):
    table = PendingChange.__table__
    present = {value["name"] for value in inspect(connection).get_columns(table.name)}
    added = {"origin": "'ai'", "proposed_by_name": "NULL"}  # les propositions existantes viennent toutes de l'IA
    if connection.dialect.name == "postgresql":
        for name, kind in (("origin", "VARCHAR(20) NOT NULL DEFAULT 'ai'"), ("proposed_by_name", "VARCHAR(100)")):
            if name not in present:
                connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {name} {kind}")
        check = next(value for value in table.constraints if getattr(value, "name", None) == "codex_pending_operation")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} DROP CONSTRAINT codex_pending_operation")
        connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD CONSTRAINT codex_pending_operation CHECK ({check.sqltext})")
    else:
        quote = connection.dialect.identifier_preparer.quote
        before = _count(connection, table.name)
        _sqlite_rebuild(connection, table, ", ".join(quote(column.name) if column.name in present else added[column.name]
                                                     for column in table.columns))
        if _count(connection, table.name) != before:
            raise ValueError("Pending change migration did not preserve the data")
    HistoryEntry.__table__.create(connection)


# Migration 31 (CDC « Partage d'univers », lot 1) : permission de copie du partage de l'univers (refusée au départ) et
# tables des copies, vides.
# ---------------------------------------------------------------------------------------------------------------------
def _copies_v31(connection):
    UniverseCopy.__table__.create(connection)
    CopyBaseline.__table__.create(connection)
    # Une base créée d'un coup porte déjà la colonne : la migration 27 crée la table depuis le modèle courant.
    if "copy_allowed" not in {value["name"] for value in inspect(connection).get_columns("codex_share")}:
        connection.exec_driver_sql("ALTER TABLE codex_share ADD COLUMN copy_allowed BOOLEAN NOT NULL DEFAULT false")


def _library_v32(connection):
    """Colonnes ajoutées (vides) : une table créée d'un coup depuis le modèle courant les porte déjà."""
    moment = "TIMESTAMP WITH TIME ZONE" if connection.dialect.name == "postgresql" else "DATETIME"
    for table, name, kind in (("codex_universe", "genre", "JSON"), ("codex_universe", "cover", "VARCHAR(60)"),
                              ("codex_share", "withdrawn_at", moment)):
        if name not in {value["name"] for value in inspect(connection).get_columns(table)}:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 34 (CDC « Décors et cartes de combat en 3D », lot 1) : voie (les cartes existantes restent en 2D), version (1),
# auteur (inconnu) et description 3D (vide) de chaque carte, source « scene3d » (4e source de murs, DC-7), fichiers des
# paquets (table neuve).
# ---------------------------------------------------------------------------------------------------------------------
def _maps_3d_v34(connection):
    MapFile.__table__.create(connection)
    table = UniverseMap.__table__
    present = {value["name"] for value in inspect(connection).get_columns(table.name)}
    if connection.dialect.name == "postgresql":
        for name, definition in (("way", "VARCHAR(2) NOT NULL DEFAULT '2d'"), ("version", "INTEGER NOT NULL DEFAULT 1"),
                                 ("author", "VARCHAR(200)"), ("scene3d", "JSON")):
            if name not in present:
                connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {name} {definition}")
        for name in ("codex_map_source", "codex_map_way"):
            check = next(value for value in table.constraints if getattr(value, "name", None) == name)
            connection.exec_driver_sql(f"ALTER TABLE {table.name} DROP CONSTRAINT IF EXISTS {name}")
            connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD CONSTRAINT {name} CHECK ({check.sqltext})")
        return
    # SQLite : une table créée d'un coup depuis le modèle courant (migration 13) est déjà à jour ; sinon elle est recréée
    # (contrainte de source élargie), les lieux placés, qui la référencent, mis de côté le temps de la copie.
    if "scene3d" in present:
        return
    connection.exec_driver_sql("CREATE TEMP TABLE _backup_codex_map_place AS SELECT * FROM codex_map_place")
    connection.exec_driver_sql("DELETE FROM codex_map_place")
    quote = connection.dialect.identifier_preparer.quote
    added = {"way": "'2d'", "version": "1", "author": "NULL", "scene3d": "NULL"}
    _sqlite_rebuild(connection, table, ", ".join(added.get(value.name, quote(value.name)) for value in table.columns))
    connection.exec_driver_sql("INSERT INTO codex_map_place SELECT * FROM _backup_codex_map_place")
    connection.exec_driver_sql("DROP TABLE _backup_codex_map_place")


# ---------------------------------------------------------------------------------------------------------------------
# Migration 36 (CDC « Tables aléatoires » v1.1, TA-13) : campagne d'une table personnelle. Les tables existantes la gardent
# vide : elles restent des tables de l'univers, lues comme avant par tous ceux qui lisent l'univers ; rien n'est caché.
# ---------------------------------------------------------------------------------------------------------------------
def _personal_tables_v36(connection):
    if "campaign_ref" not in {value["name"] for value in inspect(connection).get_columns("codex_random_table")}:
        connection.exec_driver_sql("ALTER TABLE codex_random_table ADD COLUMN campaign_ref VARCHAR(200)")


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
                baseline = _baseline_tables()
                baseline.create_all(connection, tables=[baseline.tables[name] for name in names])
            elif version == 3:
                _expand_entity_types(connection, V3_ENTITY_TYPES)
                legacy_table("codex_scenario_position").create(connection)
            elif version == 6:
                _expand_entity_types(connection, V6_ENTITY_TYPES)
            elif version == 7:
                _scope_ids_per_universe(connection)
            elif version == 10:
                _expand_entity_types_v10(connection)
                Provenance.__table__.create(connection)
            elif version == 13:
                _maps_and_rules_system_v13(connection)
            elif version == 14:
                _npc_identity_v14(connection)
            elif version == 15:
                _map_walls_v15(connection)
            elif version in (17, 18):
                _prepared_loot_v17(connection)  # même reconstruction : la contrainte des types suit le modèle
            elif version == 19:
                _map_terrain_v19(connection)
            elif version == 20:
                _map_elevation_v20(connection)
            elif version == 23:
                _world_maps_v23(connection)
            elif version == 22:
                _task_kinds(connection)  # tâche « random_tables » (CDC Tables aléatoires, lot 1)
            elif version == 25:
                _songs_v25(connection)
            elif version == 26:
                _art_direction_v26(connection)
            elif version == 29:
                _universe_editions_v29(connection)
            elif version == 30:
                _cocreation_v30(connection)
            elif version == 31:
                _copies_v31(connection)
            elif version == 32:
                _library_v32(connection)
            elif version == 33:
                _task_kinds(connection)  # tâche « art_direction » (CDC Direction artistique par univers, lot 2)
            elif version == 34:
                _maps_3d_v34(connection)
            elif version == 36:
                _personal_tables_v36(connection)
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
                # document_segment and embedding_consent are unchanged by version 7; index_job keeps its pre-7 shape here.
                SQLModel.metadata.create_all(connection, tables=[SQLModel.metadata.tables[name] for name in names
                                                                 if name != "codex_index_job"])
                if "codex_index_job" in names:
                    legacy_table("codex_index_job").create(connection)
            connection.execute(SchemaVersion.__table__.insert().values(version=version))
            existing.update(names)
            if version == 11:
                # Préparation du scénario : l'existant entre dans la file, comme s'il venait d'être enregistré au Studio
                # (univers de base et leurs scènes ; jamais une version de campagne).
                bases = [row[0] for row in connection.exec_driver_sql(
                    "SELECT id FROM codex_universe WHERE id NOT IN (SELECT universe_id FROM codex_universe_version) ORDER BY id")]
                for universe_id in bases:
                    owners = [universe_id] + [row[0] for row in connection.execute(text(
                        "SELECT id FROM codex_entity WHERE universe_id = :universe AND type = 'scene' ORDER BY id"),
                        {"universe": universe_id})]
                    for owner_id in owners:
                        connection.execute(PreparationRequest.__table__.insert().values(
                            universe_id=universe_id, owner_id=owner_id, requested_revision=1, processed_revision=0,
                            reason="migration", requested_at=utc_now()))
            if version == 12:
                # Liste de tâches de l'univers (UC-18) : les PNJ et lieux existants des univers de base entrent dans la file,
                # comme s'ils venaient d'être créés.
                from .tasks import TARGET_KINDS
                rows = connection.exec_driver_sql(
                    "SELECT universe_id, id, type FROM codex_entity WHERE type IN ('npc','location') AND universe_id NOT IN "
                    "(SELECT universe_id FROM codex_universe_version) ORDER BY universe_id, id").all()
                for universe_id, target_id, entity_type in rows:
                    for kind in TARGET_KINDS[entity_type]:
                        connection.execute(UniverseTask.__table__.insert().values(
                            universe_id=universe_id, kind=kind, target_id=target_id, status="queued", requested_revision=1,
                            processed_revision=0, reason="migration", requested_at=utc_now(), updated_at=utc_now()))
            if version == 4:
                # Bootstrap current entities as jobs without reading prose outside the database.
                rows = connection.exec_driver_sql("SELECT id, universe_id, revision FROM codex_entity").all()
                for resource_id, universe_id, revision in rows:
                    job_id = _legacy_job_id(resource_id, revision)
                    connection.execute(legacy_table("codex_index_job").insert().values(id=job_id, resource_id=resource_id,
                        universe_id=universe_id, revision=revision, operation="upsert", state="queued", attempts=0))
    return target_version
