from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SLUG = r"[a-z0-9]+(?:[_-][a-z0-9]+)*"
LocalId = Annotated[str, StringConstraints(pattern=rf"^{SLUG}/{SLUG}$", max_length=200)]
UserSub = Annotated[str, StringConstraints(pattern=rf"^user/{SLUG}$", max_length=200)]
EditionId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:[_.-][a-z0-9]+)*$", max_length=100)]
Visibility = Literal["gm", "players"]
EntityType = Literal["location", "npc", "faction", "item", "lore"]
RelationKind = Literal["contains", "member_of", "located_in", "knows", "allied_with", "opposed_to", "related_to"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Localized(StrictModel):
    en: str | None = None
    fr: str | None = None

    @model_validator(mode="after")
    def has_text(self):
        if self.en is None and self.fr is None:
            raise ValueError("At least one source language is required")
        return self


class Source(StrictModel):
    ref: str = Field(min_length=1, max_length=300)
    license: str = Field(min_length=1)
    attribution: str = Field(min_length=1)
    modifications: str | None = None
    field_path: str | None = None


class LocationData(StrictModel):
    terrain: Localized | None = None
    population: int | None = Field(default=None, ge=0)


class NPCData(StrictModel):
    role: Localized | None = None
    appearance: Localized | None = None


class FactionData(StrictModel):
    purpose: Localized | None = None


class ItemData(StrictModel):
    category: str = Field(default="other", min_length=1, max_length=100)
    weight_kg: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    value: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    value_unit: str | None = None
    properties: Localized | None = None

    @model_validator(mode="after")
    def unit(self):
        if self.value is not None and not self.value_unit:
            raise ValueError("A value requires its unit")
        return self


class LoreData(StrictModel):
    summary: Localized | None = None


DATA_SCHEMAS = {
    "location": LocationData, "npc": NPCData, "faction": FactionData,
    "item": ItemData, "lore": LoreData,
}


class UniverseCreate(StrictModel):
    id: LocalId
    owner_sub: UserSub
    edition_id: EditionId
    name: Localized
    description: Localized | None = None

    @model_validator(mode="after")
    def universe_id(self):
        if not self.id.startswith("universe/"):
            raise ValueError("Expected a universe id")
        return self


class UniversePatch(StrictModel):
    expected_revision: int = Field(ge=1)
    name: Localized | None = None
    description: Localized | None = None
    edition_id: EditionId | None = None


class EntityCreate(StrictModel):
    id: LocalId
    universe_id: LocalId
    type: EntityType
    name: Localized
    body: Localized | None = None
    visibility: Visibility = "gm"
    field_visibility: dict[str, Visibility] = Field(default_factory=dict)
    data: dict = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_entity(self):
        if not self.id.startswith(self.type + "/") or not self.universe_id.startswith("universe/"):
            raise ValueError("Id type mismatch")
        validated = DATA_SCHEMAS[self.type].model_validate(self.data)
        self.data = {key: value for key, value in validated.model_dump().items() if value is not None}
        allowed = {"name", "body", "tags", "sources", "data"}
        allowed.update("data." + path for path in type(validated).model_fields)
        for path in self.field_visibility:
            if path not in allowed:
                raise ValueError("Unknown visibility field")
        if any(not tag or len(tag) > 100 for tag in self.tags):
            raise ValueError("Invalid tag")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("Duplicate tag")
        return self


class EntityPatch(StrictModel):
    expected_revision: int = Field(ge=1)
    name: Localized | None = None
    body: Localized | None = None
    visibility: Visibility | None = None
    field_visibility: dict[str, Visibility] | None = None
    data: dict | None = None
    tags: list[str] | None = None
    sources: list[Source] | None = None


class RelationCreate(StrictModel):
    id: LocalId
    universe_id: LocalId
    source_id: LocalId
    target_id: LocalId
    kind: RelationKind
    visibility: Visibility = "gm"
    field_visibility: dict[str, Visibility] = Field(default_factory=dict)

    @model_validator(mode="after")
    def relation_id(self):
        if not self.id.startswith("relation/") or not self.universe_id.startswith("universe/"):
            raise ValueError("Id type mismatch")
        if self.source_id == self.target_id:
            raise ValueError("Self relations are not supported")
        if any(path not in {"source_id", "target_id", "kind"} for path in self.field_visibility):
            raise ValueError("Unknown visibility field")
        return self


class RelationPatch(StrictModel):
    expected_revision: int = Field(ge=1)
    source_id: LocalId | None = None
    target_id: LocalId | None = None
    kind: RelationKind | None = None
    visibility: Visibility | None = None
    field_visibility: dict[str, Visibility] | None = None
