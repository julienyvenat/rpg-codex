"""Internal transactional storage. Never expose raw reads through a facade.

AccessService supplies the role/campaign policy in front of these operations.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .database import current_version, index_job_id
from .models import Entity, Relation, ReservedId, ScenarioPosition, SchemaVersion, DocumentSegment, IndexJob, Universe, utc_now
from .schemas import DATA_SCHEMAS, EntityCreate, EntityPatch, RelationCreate, RelationPatch, ReorderRequest, UniverseCreate, UniversePatch


PARENTS = {"act": ("scenario_id", "scenario"), "scene": ("act_id", "act"),
           "encounter": ("scene_id", "scene"), "clue": ("scene_id", "scene")}


def current_version_in_session(session):
    return max(session.exec(select(SchemaVersion.version)).all())


class DomainError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Repository:
    def __init__(self, engine):
        if current_version(engine) not in (1, 2, 3, 4, 5, 6, 7, 8, 9):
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
    def _reserve(session, universe_id, resource_id):
        """Reserve an id inside one universe; a clash can only reveal what is already inside that universe."""
        if current_version_in_session(session) < 7:
            raise DomainError("schema_not_initialized")  # per-universe identity needs migration 7
        if session.get(ReservedId, {"id": resource_id, "universe_id": universe_id}) is not None:
            raise DomainError("conflict")
        session.add(ReservedId(id=resource_id, universe_id=universe_id))
        session.flush()

    @staticmethod
    def _reserved(session, universe_id, resource_id):
        return session.get(ReservedId, {"id": resource_id, "universe_id": universe_id})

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
        resource = session.get(model, {"id": resource_id, "universe_id": universe_id})
        if resource is None:
            raise DomainError("not_found")
        return resource

    def create_universe(self, value: UniverseCreate) -> Universe:
        value = UniverseCreate.model_validate(value.model_dump())
        with self.transaction() as session:
            self._reserve(session, value.id, value.id)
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
                    if (entity.type == "encounter" or entity.data.get("stat_block") or entity.data.get("rules_ref")
                            or any(pregen.get("class_ref") for pregen in entity.data.get("pregens", []))):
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
            self._validate_entity(session, value)
            self._reserve(session, value.universe_id, value.id)
            resource = Entity(**value.model_dump())
            session.add(resource)
            session.flush()
            self._sync_position(session, resource)
            self._enqueue_index(session, resource)
        return resource

    def update_entity(self, universe_id: str, entity_id: str, patch: EntityPatch) -> Entity:
        patch = EntityPatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Entity, universe_id, entity_id)
            original = {key: getattr(resource, key) for key in EntityCreate.model_fields}
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            validated = EntityCreate.model_validate({**original, **changes})
            self._validate_entity(session, validated, exclude_id=entity_id)
            self._revision(resource, patch.expected_revision)
            # Nested models must remain JSON-compatible rather than BaseModel instances.
            dumped = validated.model_dump()
            for field in changes:
                setattr(resource, field, dumped[field])
            session.add(resource)
            self._sync_position(session, resource)
            self._enqueue_index(session, resource)
        return resource

    @staticmethod
    def _enqueue_index(session, resource, *, deleted=False):
        if current_version_in_session(session) < 4:
            return
        from .search import segments
        current_fragments = set(segments(resource.model_dump())) if not deleted else set()
        for segment in session.exec(select(DocumentSegment).where(
                DocumentSegment.universe_id == resource.universe_id, DocumentSegment.resource_id == resource.id)):
            if (segment.field_path, segment.lang, segment.body_text) in current_fragments:
                # Preserve every model generation of an unchanged fragment. A private
                # edit must not invalidate public scores or reveal a pending update.
                segment.revision = resource.revision
                session.add(segment)
            else:
                session.delete(segment)
        session.flush()
        job_id = index_job_id(resource.universe_id, resource.id, resource.revision)
        job = session.get(IndexJob, job_id)
        if job is None:
            job = IndexJob(id=job_id, universe_id=resource.universe_id, resource_id=resource.id,
                           revision=resource.revision, operation="delete" if deleted else "upsert")
        job.state, job.error_code = "queued", None
        session.add(job)

    @staticmethod
    def _entity_references(entity_type, data):
        references = []
        if entity_type in PARENTS:
            references.append(data[PARENTS[entity_type][0]])
        if entity_type == "scene":
            if data.get("location_id"):
                references.append(data["location_id"])
            references.extend(data.get("npc_ids", []))
            references.extend(issue["next_scene_id"] for issue in data.get("issues", []) if issue.get("next_scene_id"))
        if entity_type == "encounter":
            references.extend(creature["npc_id"] for creature in data["creatures"] if creature.get("npc_id"))
        if entity_type == "clue":
            references.extend(data.get("target_entity_ids", []))
        return references

    def _validate_entity(self, session, value, exclude_id=None, *, check_position=True):
        if value.type not in ("location", "npc", "faction", "item", "lore") and current_version_in_session(session) < 3:
            raise DomainError("schema_not_initialized")
        if value.type == "ability" and current_version_in_session(session) < 6:
            raise DomainError("schema_not_initialized")

        def reference(resource_id, expected_type=None):
            if resource_id == value.id:
                actual_type = value.type
            else:
                actual_type = self._resource(session, Entity, value.universe_id, resource_id).type
            if expected_type is not None and actual_type != expected_type:
                raise DomainError("validation_error")

        if value.type in PARENTS:
            if current_version_in_session(session) < 3:
                raise DomainError("schema_not_initialized")
            parent_field, parent_type = PARENTS[value.type]
            reference(value.data[parent_field], parent_type)
            if check_position:
                existing = session.exec(select(ScenarioPosition).where(
                    ScenarioPosition.universe_id == value.universe_id, ScenarioPosition.parent_id == value.data[parent_field],
                    ScenarioPosition.child_type == value.type, ScenarioPosition.position == value.data["position"])).first()
                if existing is not None and existing.entity_id != exclude_id:
                    raise DomainError("conflict")
        if value.type in ("npc", "item"):
            reference = value.data.get("rules_ref") if value.type == "item" else value.data.get("stat_block", {}).get("base")
            if reference is not None and reference["edition_id"] != self._universe(session, value.universe_id).edition_id:
                raise DomainError("validation_error")
        if value.type == "scene":
            if value.data.get("location_id"):
                reference(value.data["location_id"], "location")
            for resource_id in value.data.get("npc_ids", []):
                reference(resource_id, "npc")
            for issue in value.data.get("issues", []):
                if issue.get("next_scene_id"):
                    reference(issue["next_scene_id"], "scene")
        if value.type == "encounter":
            edition_id = self._universe(session, value.universe_id).edition_id
            for creature in value.data["creatures"]:
                if creature["rules_ref"]["edition_id"] != edition_id:
                    raise DomainError("validation_error")
                if creature.get("npc_id"):
                    reference(creature["npc_id"], "npc")
        if value.type == "clue":
            for resource_id in value.data.get("target_entity_ids", []):
                reference(resource_id)

    @staticmethod
    def _sync_position(session, resource):
        if resource.type not in PARENTS:
            return
        slot = session.get(ScenarioPosition, {"entity_id": resource.id, "universe_id": resource.universe_id})
        if slot is None:
            slot = ScenarioPosition(entity_id=resource.id, universe_id=resource.universe_id,
                                    parent_id=resource.data[PARENTS[resource.type][0]],
                                    child_type=resource.type, position=resource.data["position"])
        slot.parent_id = resource.data[PARENTS[resource.type][0]]
        slot.position = resource.data["position"]
        session.add(slot)
        session.flush()

    def reorder(self, universe_id: str, request: ReorderRequest):
        request = ReorderRequest.model_validate(request.model_dump())
        with self.transaction() as session:
            self._universe(session, universe_id)
            if current_version_in_session(session) < 3:
                raise DomainError("schema_not_initialized")
            parent = self._resource(session, Entity, universe_id, request.parent_id)
            if parent.type != PARENTS[request.child_type][1]:
                raise DomainError("validation_error")
            slots = list(session.exec(select(ScenarioPosition).where(
                ScenarioPosition.universe_id == universe_id, ScenarioPosition.parent_id == request.parent_id,
                ScenarioPosition.child_type == request.child_type)))
            if {slot.entity_id for slot in slots} != {item.id for item in request.items}:
                raise DomainError("validation_error")
            resources = []
            for item in request.items:
                resource = self._resource(session, Entity, universe_id, item.id)
                self._revision(resource, item.expected_revision)
                data = {**resource.data, "position": item.position}
                validated = EntityCreate.model_validate({**{key: getattr(resource, key) for key in EntityCreate.model_fields}, "data": data})
                self._validate_entity(session, validated, exclude_id=item.id, check_position=False)
                resources.append((resource, validated))
            for slot in slots:
                session.delete(slot)
            session.flush()
            for resource, value in resources:
                resource.data = value.data
                session.add(resource)
                self._sync_position(session, resource)
                self._enqueue_index(session, resource)
            return [resource for resource, _ in sorted(resources, key=lambda pair: (pair[1].data["position"], pair[0].id))]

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
            "related_to": ({"lore"}, set(DATA_SCHEMAS)),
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
            self._reserve(session, value.universe_id, value.id)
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
            if session.exec(select(Relation).where(Relation.universe_id == universe_id).where(
                    (Relation.source_id == entity_id) | (Relation.target_id == entity_id))).first():
                raise DomainError("conflict")
            for candidate in session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.id != entity_id)):
                if entity_id in self._entity_references(candidate.type, candidate.data):
                    raise DomainError("conflict")
            slot = session.get(ScenarioPosition, {"entity_id": entity_id, "universe_id": universe_id}) if current_version_in_session(session) >= 3 else None
            if slot is not None:
                session.delete(slot)
                session.flush()
            self._revision(resource, expected_revision)
            self._reserved(session, universe_id, entity_id).deleted = True
            self._enqueue_index(session, resource, deleted=True)
            session.delete(resource)

    def delete_relation(self, universe_id: str, relation_id: str, expected_revision: int):
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Relation, universe_id, relation_id)
            self._revision(resource, expected_revision)
            self._reserved(session, universe_id, relation_id).deleted = True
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
