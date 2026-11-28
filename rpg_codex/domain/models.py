from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, JSON, UniqueConstraint, text
from sqlmodel import Field, SQLModel


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Versioned(SQLModel):
    revision: int = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class SchemaVersion(SQLModel, table=True):
    __tablename__ = "codex_schema_version"
    version: int = Field(primary_key=True)
    applied_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class ReservedId(SQLModel, table=True):
    """Ids are unique per universe (never reused, even after deletion); a universe reserves itself under its own id."""
    __tablename__ = "codex_reserved_id"
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, max_length=200)
    deleted: bool = False


class Universe(Versioned, table=True):
    __tablename__ = "codex_universe"
    __table_args__ = (CheckConstraint("revision >= 1"),)
    id: str = Field(primary_key=True, max_length=200)
    owner_sub: str = Field(max_length=200)
    edition_id: str = Field(max_length=100)
    name: dict = Field(sa_column=Column(JSON, nullable=False))
    description: dict | None = Field(default=None, sa_column=Column(JSON))


class Entity(Versioned, table=True):
    __tablename__ = "codex_entity"
    __table_args__ = (
        UniqueConstraint("universe_id", "id"),
        CheckConstraint("type IN ('location','npc','faction','item','ability','lore','scenario','act','scene','encounter','clue','race','calendar')", name="codex_entity_type_allowed"),
        CheckConstraint("visibility IN ('gm','players')"),
        CheckConstraint("revision >= 1"),
    )
    # Identity is (universe_id, id): the same local id may exist in several universes.
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    type: str = Field(index=True)
    name: dict = Field(sa_column=Column(JSON, nullable=False))
    body: dict | None = Field(default=None, sa_column=Column(JSON))
    visibility: str = "gm"
    field_visibility: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    data: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    tags: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    sources: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class Relation(Versioned, table=True):
    __tablename__ = "codex_relation"
    __table_args__ = (
        ForeignKeyConstraint(["universe_id", "source_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        ForeignKeyConstraint(["universe_id", "target_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        UniqueConstraint("universe_id", "kind", "source_id", "target_id"),
        CheckConstraint("kind IN ('contains','member_of','located_in','knows','allied_with','opposed_to','related_to')"),
        CheckConstraint("visibility IN ('gm','players')"),
        CheckConstraint("source_id <> target_id"),
        CheckConstraint("revision >= 1"),
        Index("codex_one_location_parent", "universe_id", "target_id", unique=True,
              sqlite_where=text("kind = 'contains'"), postgresql_where=text("kind = 'contains'")),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    source_id: str
    target_id: str
    kind: str
    visibility: str = "gm"
    field_visibility: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


class UniverseGMGrant(SQLModel, table=True):
    __tablename__ = "codex_gm_grant"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    user_sub: str = Field(primary_key=True, max_length=200)
    can_edit: bool = False
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class UniverseServiceGrant(SQLModel, table=True):
    __tablename__ = "codex_service_grant"
    id: str = Field(default_factory=lambda: "service-grant/" + str(uuid4()), unique=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    service_sub: str = Field(primary_key=True, max_length=200)
    campaign_ref: str = Field(primary_key=True, max_length=200)
    operations: list = Field(sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class CampaignUniverse(SQLModel, table=True):
    __tablename__ = "codex_campaign_universe"
    campaign_ref: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class Revelation(SQLModel, table=True):
    __tablename__ = "codex_revelation"
    __table_args__ = (
        ForeignKeyConstraint(["campaign_ref", "universe_id"],
                             ["codex_campaign_universe.campaign_ref", "codex_campaign_universe.universe_id"]),
        UniqueConstraint("campaign_ref", "universe_id", "resource_id", "scope", "field_path"),
        CheckConstraint("scope IN ('presence','all_fields','field')"),
        CheckConstraint("(scope = 'field' AND field_path <> '') OR (scope <> 'field' AND field_path = '')"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(index=True)
    campaign_ref: str = Field(index=True, max_length=200)
    resource_id: str = Field(index=True, max_length=200)
    scope: str
    # Normalized empty string for presence/global avoids NULL uniqueness ambiguity.
    field_path: str = ""
    revealed_by: str = Field(max_length=200)
    revealed_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class ScenarioPosition(SQLModel, table=True):
    __tablename__ = "codex_scenario_position"
    __table_args__ = (
        ForeignKeyConstraint(["universe_id", "entity_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        ForeignKeyConstraint(["universe_id", "parent_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        UniqueConstraint("universe_id", "parent_id", "child_type", "position"),
        CheckConstraint("child_type IN ('act','scene','encounter','clue')"),
        CheckConstraint("position >= 0"),
    )
    entity_id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, index=True)
    parent_id: str = Field(index=True, max_length=200)
    child_type: str
    position: int


class Provenance(SQLModel, table=True):
    """Provenance of a universe, entity or relation (CDC « Créer un univers par chat », UC-9).

    ``created_*`` never changes after creation; ``updated_*`` describes the latest write. ``origin`` is ``ai`` for a write
    made through the MCP tools (an AI acting for the member) and ``manual`` for the Studio/REST forms."""
    __tablename__ = "codex_provenance"
    __table_args__ = (
        CheckConstraint("created_origin IN ('ai','manual')", name="codex_provenance_created_origin"),
        CheckConstraint("updated_origin IN ('ai','manual')", name="codex_provenance_updated_origin"),
    )
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    resource_id: str = Field(primary_key=True, max_length=200)
    created_origin: str
    created_by: str = Field(max_length=200)
    created_conversation: str | None = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    updated_origin: str
    updated_by: str = Field(max_length=200)
    updated_conversation: str | None = Field(default=None, max_length=200)
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class HouseRule(Versioned, table=True):
    """Règle maison d'un univers (moteur de règles, lot 8) ; cycle de vie dans domain/house_rules.py."""
    __tablename__ = "codex_house_rule"
    __table_args__ = (
        UniqueConstraint("universe_id", "id"),
        CheckConstraint("mode IN ('replace','extend','add')", name="codex_house_rule_mode"),
        CheckConstraint("status IN ('proposed','validated','rejected','superseded','withdrawn')", name="codex_house_rule_status"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    target: str = Field(max_length=200, index=True)
    mode: str
    recipe: dict = Field(sa_column=Column(JSON, nullable=False))
    title: dict = Field(sa_column=Column(JSON, nullable=False))
    text: dict | None = Field(default=None, sa_column=Column(JSON))
    status: str = "proposed"
    author_sub: str = Field(max_length=200)
    validator_sub: str | None = Field(default=None, max_length=200)
    validated_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    history: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class UniverseVersion(SQLModel, table=True):
    """Version d'un univers propre à une campagne (mémoire de campagne, MC-12) ; cycle de vie dans domain/versions.py.

    La version est un univers interne complet (entités, relations, positions) que le codex sert à la place de la base
    dès qu'une requête porte le `campaign_ref` de la campagne ; elle n'est jamais adressée directement."""
    __tablename__ = "codex_universe_version"
    __table_args__ = (UniqueConstraint("base_id", "campaign_ref"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    base_id: str = Field(foreign_key="codex_universe.id", index=True, max_length=200)
    campaign_ref: str = Field(max_length=200)
    # Campagne dont la version a servi de point de départ ; None : repartie de l'univers de base (MC-13).
    source_campaign_ref: str | None = Field(default=None, max_length=200)
    created_by: str = Field(max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class VersionBaseline(SQLModel, table=True):
    """Contenu de la base pour un élément tel qu'une version l'a vu en dernier (copie, remontée, mise à jour acceptée
    ou refusée). Version ≠ référence : changement local à remonter ; base ≠ référence : mise à jour à proposer."""
    __tablename__ = "codex_version_baseline"
    __table_args__ = (CheckConstraint("kind IN ('entity','relation')", name="codex_version_baseline_kind"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe_version.universe_id", max_length=200)
    resource_id: str = Field(primary_key=True, max_length=200)
    kind: str
    content: dict = Field(sa_column=Column(JSON, nullable=False))


from pgvector.sqlalchemy import Vector
from sqlalchemy.types import TypeDecorator


class VectorValue(TypeDecorator):
    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(Vector() if dialect.name == "postgresql" else JSON())

    def process_result_value(self, value, dialect):
        return [float(number) for number in value] if value is not None else None


class DocumentSegment(SQLModel, table=True):
    __tablename__ = "codex_document_segment"
    __table_args__ = (CheckConstraint("revision >= 1"), CheckConstraint("embedding_dimension >= 0"),
                      CheckConstraint("lang IN ('en','fr','und')"))
    id: str = Field(primary_key=True, max_length=64)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True)
    resource_id: str = Field(index=True, max_length=200)
    field_path: str = Field(max_length=300)
    lang: str
    revision: int
    body_text: str
    embedding_model: str = Field(max_length=100)
    embedding_dimension: int
    embedding: list[float] | None = Field(default=None, sa_column=Column(VectorValue()))


class IndexJob(SQLModel, table=True):
    __tablename__ = "codex_index_job"
    __table_args__ = (UniqueConstraint("universe_id", "resource_id", "revision"),
                      CheckConstraint("operation IN ('upsert','delete')"),
                      CheckConstraint("state IN ('queued','done','stale','error')"))
    id: str = Field(primary_key=True, max_length=64)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True)
    resource_id: str = Field(index=True, max_length=200)
    revision: int
    operation: str = "upsert"
    state: str = "queued"
    attempts: int = 0
    error_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class EmbeddingConsent(SQLModel, table=True):
    __tablename__ = "codex_embedding_consent"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    external_allowed: bool = False
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


DocumentSegment.__table__.append_constraint(
    CheckConstraint("embedding IS NULL OR vector_dims(embedding) = embedding_dimension",
                    name="codex_embedding_dimension_allowed").ddl_if(dialect="postgresql")
)


class ArchiveExtension(SQLModel, table=True):
    __tablename__ = "codex_archive_extension"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    resource_key: str = Field(primary_key=True, max_length=400)
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
