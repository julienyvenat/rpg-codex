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
    __tablename__ = "codex_reserved_id"
    id: str = Field(primary_key=True, max_length=200)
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
        CheckConstraint("type IN ('location','npc','faction','item','lore','scenario','act','scene','encounter','clue')", name="codex_entity_type_allowed"),
        CheckConstraint("visibility IN ('gm','players')"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True)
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
        Index("codex_one_location_parent", "target_id", unique=True,
              sqlite_where=text("kind = 'contains'"), postgresql_where=text("kind = 'contains'")),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True)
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
    universe_id: str = Field(index=True)
    parent_id: str = Field(index=True, max_length=200)
    child_type: str
    position: int
