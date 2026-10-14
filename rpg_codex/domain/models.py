from __future__ import annotations

from datetime import datetime, timezone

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
        CheckConstraint("type IN ('location','npc','faction','item','lore')"),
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
