"""Internal transactional storage. Never expose raw reads through a facade.

AccessService supplies the role/campaign policy in front of these operations.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .database import current_version
from .models import Entity, Relation, ReservedId, Universe, utc_now
from .schemas import EntityCreate, EntityPatch, RelationCreate, RelationPatch, UniverseCreate, UniversePatch


class DomainError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Repository:
    def __init__(self, engine):
        if current_version(engine) not in (1, 2):
            raise DomainError("schema_not_initialized")
        self.engine = engine
        self._session = ContextVar(f"codex_session_{id(self)}", default=None)

    @contextmanager
    def transaction(self):
        active = self._session.get()
        if active is not None:
            yield active
            return
        try:
            with Session(self.engine, expire_on_commit=False) as session:
                with session.begin():
                    token = self._session.set(session)
                    try:
                        yield session
                    finally:
                        self._session.reset(token)
        except IntegrityError:
            raise DomainError("conflict") from None

    def _universe(self, session, universe_id: str) -> Universe:
        # All mutations of a universe acquire this lock before checking the graph.
        universe = session.exec(select(Universe).where(Universe.id == universe_id).with_for_update()).first()
        if universe is None:
            raise DomainError("not_found")
        return universe

    @staticmethod
    def _reserve(session, resource_id):
        if session.get(ReservedId, resource_id) is not None:
            raise DomainError("conflict")
        session.add(ReservedId(id=resource_id))
        session.flush()

    @staticmethod
    def _revision(resource, expected):
        if type(expected) is not int or expected < 1:
            raise DomainError("validation_error")
        if resource.revision != expected:
            raise DomainError("conflict")
        resource.revision += 1
        resource.updated_at = utc_now()

    @staticmethod
    def _resource(session, model, universe_id, resource_id):
        resource = session.get(model, resource_id)
        if resource is None or resource.universe_id != universe_id:
            raise DomainError("not_found")
        return resource

    def create_universe(self, value: UniverseCreate) -> Universe:
        value = UniverseCreate.model_validate(value.model_dump())
        with self.transaction() as session:
            self._reserve(session, value.id)
            resource = Universe(**value.model_dump())
            session.add(resource)
            session.flush()
        return resource

    def update_universe(self, universe_id: str, patch: UniversePatch) -> Universe:
        patch = UniversePatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            resource = self._universe(session, universe_id)
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            if any(changes.get(field, "missing") is None for field in ("name", "edition_id")):
                raise DomainError("validation_error")
            # Edition migration of referenced rules is delivered by ticket 05.
            if patch.edition_id and patch.edition_id != resource.edition_id:
                for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id)):
                    if entity.data.get("stat_block") or entity.data.get("rules_ref"):
                        raise DomainError("conflict")
            self._revision(resource, patch.expected_revision)
            for field, value in changes.items():
                setattr(resource, field, value)
            session.add(resource)
        return resource

    def create_entity(self, value: EntityCreate) -> Entity:
        value = EntityCreate.model_validate(value.model_dump())
        with self.transaction() as session:
            self._universe(session, value.universe_id)
            self._reserve(session, value.id)
            resource = Entity(**value.model_dump())
            session.add(resource)
            session.flush()
        return resource

    def update_entity(self, universe_id: str, entity_id: str, patch: EntityPatch) -> Entity:
        patch = EntityPatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Entity, universe_id, entity_id)
            original = {key: getattr(resource, key) for key in EntityCreate.model_fields}
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            validated = EntityCreate.model_validate({**original, **changes})
            self._revision(resource, patch.expected_revision)
            # Nested models must remain JSON-compatible rather than BaseModel instances.
            dumped = validated.model_dump()
            for field in changes:
                setattr(resource, field, dumped[field])
            session.add(resource)
        return resource

    def _validate_relation(self, session, value: RelationCreate, exclude_id=None):
        source = self._resource(session, Entity, value.universe_id, value.source_id)
        target = self._resource(session, Entity, value.universe_id, value.target_id)
        allowed = {
            "contains": ({"location"}, {"location"}),
            "member_of": ({"npc"}, {"faction"}),
            "located_in": ({"npc", "faction", "item"}, {"location"}),
            "knows": ({"npc"}, {"npc"}),
            "allied_with": ({"faction"}, {"faction"}),
            "opposed_to": ({"faction"}, {"faction"}),
            "related_to": ({"lore"}, {"location", "npc", "faction", "item", "lore"}),
        }
        source_types, target_types = allowed[value.kind]
        if source.type not in source_types or target.type not in target_types:
            raise DomainError("validation_error")
        if value.kind in {"allied_with", "opposed_to"} and value.source_id > value.target_id:
            value.source_id, value.target_id = value.target_id, value.source_id
        if value.kind == "contains":
            edges = list(session.exec(select(Relation).where(
                Relation.universe_id == value.universe_id, Relation.kind == "contains")))
            edges = [edge for edge in edges if edge.id != exclude_id]
            if any(edge.target_id == value.target_id for edge in edges):
                raise DomainError("conflict")
            descendants = {value.target_id}
            pending = [value.target_id]
            adjacency = {}
            for edge in edges:
                adjacency.setdefault(edge.source_id, []).append(edge.target_id)
            while pending:
                for child in adjacency.get(pending.pop(), []):
                    if child not in descendants:
                        descendants.add(child)
                        pending.append(child)
            if value.source_id in descendants:
                raise DomainError("conflict")

    def create_relation(self, value: RelationCreate) -> Relation:
        value = RelationCreate.model_validate(value.model_dump())
        with self.transaction() as session:
            self._universe(session, value.universe_id)
            self._validate_relation(session, value)
            self._reserve(session, value.id)
            resource = Relation(**value.model_dump())
            session.add(resource)
            session.flush()
        return resource

    def update_relation(self, universe_id: str, relation_id: str, patch: RelationPatch) -> Relation:
        patch = RelationPatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Relation, universe_id, relation_id)
            original = {key: getattr(resource, key) for key in RelationCreate.model_fields}
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            validated = RelationCreate.model_validate({**original, **changes})
            self._validate_relation(session, validated, exclude_id=relation_id)
            self._revision(resource, patch.expected_revision)
            for field, value in validated.model_dump().items():
                setattr(resource, field, value)
            session.add(resource)
        return resource

    def delete_entity(self, universe_id: str, entity_id: str, expected_revision: int):
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Entity, universe_id, entity_id)
            if session.exec(select(Relation).where(
                    (Relation.source_id == entity_id) | (Relation.target_id == entity_id))).first():
                raise DomainError("conflict")
            self._revision(resource, expected_revision)
            session.get(ReservedId, entity_id).deleted = True
            session.delete(resource)

    def delete_relation(self, universe_id: str, relation_id: str, expected_revision: int):
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Relation, universe_id, relation_id)
            self._revision(resource, expected_revision)
            session.get(ReservedId, relation_id).deleted = True
            session.delete(resource)

    def raw_get_universe(self, universe_id: str):
        with Session(self.engine) as session:
            resource = session.get(Universe, universe_id)
            if resource is None:
                raise DomainError("not_found")
            return resource

    def raw_get_entity(self, universe_id: str, entity_id: str):
        with Session(self.engine) as session:
            return self._resource(session, Entity, universe_id, entity_id)

    def raw_list_entities(self, universe_id: str):
        with Session(self.engine) as session:
            return list(session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id)))

    def raw_list_relations(self, universe_id: str):
        with Session(self.engine) as session:
            return list(session.exec(select(Relation).where(Relation.universe_id == universe_id).order_by(Relation.id)))
