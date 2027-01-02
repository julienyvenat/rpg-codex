"""Internal transactional storage. Never expose raw reads through a facade.

AccessService supplies the role/campaign policy in front of these operations.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime
import json
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from . import live
from .database import current_version, index_job_id
from .models import (Entity, HistoryEntry, StylePrecision, MapPlace, PlaceKnowledge, Relation, ReservedId, ScenarioPosition, SchemaVersion, DocumentSegment, IndexJob,
                     Provenance, TextOnlyWait, Universe, UniverseMap, UniverseVersion, WriteJournal, utc_now)
from .schemas import (DATA_SCHEMAS, TEXT_ONLY_EDITION, EntityCreate, EntityPatch, RelationCreate, RelationPatch, ReorderRequest,
                      UniverseCreate, UniversePatch, editions_issue, rules_system_issue)


PARENTS = {"act": ("scenario_id", "scenario"), "scene": ("act_id", "act"),
           "encounter": ("scene_id", "scene"), "clue": ("scene_id", "scene")}


def current_version_in_session(session):
    return max(session.exec(select(SchemaVersion.version)).all())


# Contenu éditable d'un élément, tel que le journal d'annulation et l'avant / après le conservent (univers par chat, lot 5).
UNIVERSE_FIELDS = ("id", "owner_sub", "edition_id", "name", "description", "rules_system", "editions", "genre", "cover")
ENTITY_FIELDS = tuple(EntityCreate.model_fields)
RELATION_FIELDS = tuple(RelationCreate.model_fields)


def resource_kind(resource):
    if isinstance(resource, UniverseMap):
        return "map"
    return "universe" if isinstance(resource, Universe) else "relation" if isinstance(resource, Relation) else "entity"


def json_value(value):
    return None if value is None else json.loads(json.dumps(value, default=str))


def snapshot(resource):
    fields = {"universe": UNIVERSE_FIELDS, "entity": ENTITY_FIELDS, "relation": RELATION_FIELDS}[resource_kind(resource)]
    return {**{name: deepcopy(getattr(resource, name)) for name in fields}, "revision": resource.revision}


def provenance_snapshot(row):
    if row is None:
        return None
    return {name: value.isoformat() if isinstance(value, datetime) else value
            for name, value in row.model_dump().items() if name not in ("universe_id", "resource_id")}


# Allowed (source types, target types) of each relation kind.
RELATION_TYPES = {
    "contains": ({"location"}, {"location"}),
    "member_of": ({"npc"}, {"faction"}),
    "located_in": ({"npc", "faction", "item"}, {"location"}),
    "knows": ({"npc"}, {"npc"}),
    "allied_with": ({"faction"}, {"faction"}),
    "opposed_to": ({"faction"}, {"faction"}),
    "related_to": ({"lore"}, set(DATA_SCHEMAS)),
}


class DomainError(Exception):
    """Business error. ``details`` are safe, caller-actionable hints (field path, issue, message) for the MCP write tools:
    they never contain stored lore nor a value supplied by the caller."""
    def __init__(self, code: str, details=None):
        self.code = code
        self.details = list(details or [])
        super().__init__(code)


def detail(path, issue, message, **extra):
    return {"path": path, "issue": issue, "message": message, **extra}


class Repository:
    def __init__(self, engine):
        if current_version(engine) not in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37):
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
                # Validée : les Studio ouverts sur l'univers l'apprennent (live.py) ; une transaction annulée ne dit rien.
                for universe_id, event in session.info.pop(self.LIVE, ()):
                    live.HUB.publish(universe_id, event)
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
            raise DomainError("conflict", [detail("id", "id_taken", "This id is already used (or was used by a deleted "
                "element) in this universe; ids are never reused. Choose another id.")])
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
            raise DomainError("conflict", [detail("expected_revision", "stale_revision",
                f"The element changed since you read it (current revision {resource.revision}). Read it again, "
                "merge your change into the current version, then retry with that revision.",
                current_revision=resource.revision)])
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
            if value.edition_id == TEXT_ONLY_EDITION and current_version_in_session(session) >= 29:
                session.add(TextOnlyWait(universe_id=value.id, since=resource.created_at))
            self._authored(session, value.id, value.id)
        return resource

    def update_universe(self, universe_id: str, patch: UniversePatch) -> Universe:
        patch = UniversePatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            resource = self._universe(session, universe_id)
            before = snapshot(resource)
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            if any(changes.get(field, "missing") is None for field in ("name", "edition_id", "editions")):
                raise DomainError("validation_error")
            if "editions" in changes and current_version_in_session(session) < 29:
                raise DomainError("schema_not_initialized")
            if changes.get("rules_system") is not None and current_version_in_session(session) < 13:
                raise DomainError("schema_not_initialized")
            if {"genre", "cover"} & set(changes) and current_version_in_session(session) < 32:
                raise DomainError("schema_not_initialized")
            # Leaving text-only (late attachment, UC-24) forgets the declared system unless the patch names one.
            if (patch.edition_id and patch.edition_id != TEXT_ONLY_EDITION and resource.edition_id == TEXT_ONLY_EDITION
                    and "rules_system" not in changes):
                changes["rules_system"] = None
            issue = rules_system_issue(changes.get("edition_id", resource.edition_id),
                                       changes.get("rules_system", resource.rules_system))
            if issue:
                raise DomainError("validation_error", [detail("rules_system", "rules_system_mismatch", issue)])
            # Changing the edition replaces it among the compatible systems (SR-6) unless the patch lists them.
            current = resource.editions or [resource.edition_id]
            if patch.edition_id and patch.edition_id != resource.edition_id and "editions" not in changes:
                changes["editions"] = list(dict.fromkeys(patch.edition_id if value == resource.edition_id else value
                                                         for value in current))
            issue = editions_issue(changes.get("edition_id", resource.edition_id), changes.get("editions", current))
            if issue:
                raise DomainError("validation_error", [detail("editions", "editions_mismatch", issue)])
            # Edition migration of referenced rules is delivered by ticket 05.
            if patch.edition_id and patch.edition_id != resource.edition_id:
                for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id)):
                    if (entity.type == "encounter" or entity.data.get("stat_block") or entity.data.get("rules_ref")
                            or any(pregen.get("class_ref") for pregen in entity.data.get("pregens", []))):
                        raise DomainError("conflict", [detail("edition_id", "rules_references", f"{entity.id} references "
                            "the rules of the current edition; remove its rules references before changing the edition.")])
            self._revision(resource, patch.expected_revision)
            if "edition_id" in changes and changes["edition_id"] != resource.edition_id \
                    and current_version_in_session(session) >= 29 and session.get(UniverseVersion, universe_id) is None:
                # Revenir au texte seul vaut refus du rattachement : seule une édition publiée ensuite le rattachera.
                wait = session.get(TextOnlyWait, universe_id)
                if changes["edition_id"] == TEXT_ONLY_EDITION:
                    session.add(TextOnlyWait(universe_id=universe_id, since=utc_now()) if wait is None else wait)
                    if wait is not None:
                        wait.since = utc_now()
                elif wait is not None:
                    session.delete(wait)
            for field, value in changes.items():
                setattr(resource, field, value)
            session.add(resource)
            self._journal(session, universe_id, resource, "update", before)
            self._authored(session, universe_id, universe_id)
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
            self._journal(session, value.universe_id, resource, "create")
            self._authored(session, value.universe_id, value.id)
        return resource

    def update_entity(self, universe_id: str, entity_id: str, patch: EntityPatch) -> Entity:
        patch = EntityPatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Entity, universe_id, entity_id)
            before = snapshot(resource)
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
            self._journal(session, universe_id, resource, "update", before)
            self._authored(session, universe_id, entity_id)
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
        if entity_type == "npc" and data.get("race_id"):
            references.append(data["race_id"])
        if entity_type == "race" and data.get("homeland_id"):
            references.append(data["homeland_id"])
        return references

    def _validate_entity(self, session, value, exclude_id=None, *, check_position=True):
        if value.type not in ("location", "npc", "faction", "item", "lore") and current_version_in_session(session) < 3:
            raise DomainError("schema_not_initialized")
        if value.type == "ability" and current_version_in_session(session) < 6:
            raise DomainError("schema_not_initialized")
        if value.type in ("race", "calendar") and current_version_in_session(session) < 10:
            raise DomainError("schema_not_initialized")

        def reference(resource_id, expected_type=None, path="data"):
            if resource_id == value.id:
                actual_type = value.type
            else:
                target = session.get(Entity, {"id": resource_id, "universe_id": value.universe_id})
                if target is None:
                    raise DomainError("not_found", [detail(path, "unknown_reference", "The referenced element does not "
                        "exist in this universe. Create it first, or fix the id.")])
                actual_type = target.type
            if expected_type is not None and actual_type != expected_type:
                raise DomainError("validation_error", [detail(path, "wrong_reference_type",
                    f"This field must reference a {expected_type} (an id starting with '{expected_type}/').")])

        if value.type in PARENTS:
            if current_version_in_session(session) < 3:
                raise DomainError("schema_not_initialized")
            parent_field, parent_type = PARENTS[value.type]
            reference(value.data[parent_field], parent_type, "data." + parent_field)
            if check_position:
                existing = session.exec(select(ScenarioPosition).where(
                    ScenarioPosition.universe_id == value.universe_id, ScenarioPosition.parent_id == value.data[parent_field],
                    ScenarioPosition.child_type == value.type, ScenarioPosition.position == value.data["position"])).first()
                if existing is not None and existing.entity_id != exclude_id:
                    raise DomainError("conflict", [detail("data.position", "position_taken", "Another "
                        f"{value.type} already uses this position under the same parent. Use the next free position, "
                        "or reorder the children.")])
        if value.type in ("npc", "item"):
            rules_ref = value.data.get("rules_ref") if value.type == "item" else value.data.get("stat_block", {}).get("base")
            if rules_ref is not None and rules_ref["edition_id"] != self._universe(session, value.universe_id).edition_id:
                raise DomainError("validation_error", [detail("data.rules_ref" if value.type == "item" else "data.stat_block.base",
                    "edition_mismatch", "The rules reference must use the edition_id of the universe.")])
        if value.type == "npc" and value.data.get("race_id"):
            reference(value.data["race_id"], "race", "data.race_id")
        if value.type == "race" and value.data.get("homeland_id"):
            reference(value.data["homeland_id"], "location", "data.homeland_id")
        if value.type == "scene":
            if value.data.get("location_id"):
                reference(value.data["location_id"], "location", "data.location_id")
            for index, resource_id in enumerate(value.data.get("npc_ids", [])):
                reference(resource_id, "npc", f"data.npc_ids.{index}")
            for index, issue in enumerate(value.data.get("issues", [])):
                if issue.get("next_scene_id"):
                    reference(issue["next_scene_id"], "scene", f"data.issues.{index}.next_scene_id")
        if value.type == "encounter":
            edition_id = self._universe(session, value.universe_id).edition_id
            for index, creature in enumerate(value.data["creatures"]):
                if creature["rules_ref"]["edition_id"] != edition_id:
                    raise DomainError("validation_error", [detail(f"data.creatures.{index}.rules_ref", "edition_mismatch",
                        "The rules reference must use the edition_id of the universe.")])
                if creature.get("npc_id"):
                    reference(creature["npc_id"], "npc", f"data.creatures.{index}.npc_id")
        if value.type == "clue":
            for index, resource_id in enumerate(value.data.get("target_entity_ids", [])):
                reference(resource_id, None, f"data.target_entity_ids.{index}")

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
            befores = {}
            for item in request.items:
                resource = self._resource(session, Entity, universe_id, item.id)
                befores[item.id] = snapshot(resource)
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
                self._journal(session, universe_id, resource, "update", befores[resource.id])
                self._authored(session, universe_id, resource.id, keep_manual=True)
            return [resource for resource, _ in sorted(resources, key=lambda pair: (pair[1].data["position"], pair[0].id))]

    def _validate_relation(self, session, value: RelationCreate, exclude_id=None):
        source = self._resource(session, Entity, value.universe_id, value.source_id)
        target = self._resource(session, Entity, value.universe_id, value.target_id)
        source_types, target_types = RELATION_TYPES[value.kind]
        if source.type not in source_types or target.type not in target_types:
            raise DomainError("validation_error", [detail("kind", "relation_types", f"A {value.kind} relation goes from "
                f"{' or '.join(sorted(source_types))} to {' or '.join(sorted(target_types))}.")])
        if value.kind in {"allied_with", "opposed_to"} and value.source_id > value.target_id:
            value.source_id, value.target_id = value.target_id, value.source_id
        if value.kind == "contains":
            edges = list(session.exec(select(Relation).where(
                Relation.universe_id == value.universe_id, Relation.kind == "contains")))
            edges = [edge for edge in edges if edge.id != exclude_id]
            if any(edge.target_id == value.target_id for edge in edges):
                raise DomainError("conflict", [detail("target_id", "already_contained", "This location is already "
                    "contained in another one; a location has a single parent.")])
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
                raise DomainError("conflict", [detail("source_id", "containment_cycle", "This contains relation would "
                    "create a cycle (a location inside itself).")])

    def create_relation(self, value: RelationCreate) -> Relation:
        value = RelationCreate.model_validate(value.model_dump())
        with self.transaction() as session:
            self._universe(session, value.universe_id)
            self._validate_relation(session, value)
            self._reserve(session, value.universe_id, value.id)
            resource = Relation(**value.model_dump())
            session.add(resource)
            session.flush()
            self._journal(session, value.universe_id, resource, "create")
            self._authored(session, value.universe_id, value.id)
        return resource

    def update_relation(self, universe_id: str, relation_id: str, patch: RelationPatch) -> Relation:
        patch = RelationPatch.model_validate(patch.model_dump(exclude_unset=True))
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Relation, universe_id, relation_id)
            before = snapshot(resource)
            original = {key: getattr(resource, key) for key in RelationCreate.model_fields}
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            validated = RelationCreate.model_validate({**original, **changes})
            self._validate_relation(session, validated, exclude_id=relation_id)
            self._revision(resource, patch.expected_revision)
            for field, value in validated.model_dump().items():
                setattr(resource, field, value)
            session.add(resource)
            self._journal(session, universe_id, resource, "update", before)
            self._authored(session, universe_id, relation_id)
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
                    raise DomainError("conflict", [detail("entity_id", "still_referenced", f"{candidate.id} still "
                        "references this element. Update or delete that element first.")])
            slot = session.get(ScenarioPosition, {"entity_id": entity_id, "universe_id": universe_id}) if current_version_in_session(session) >= 3 else None
            if slot is not None:
                session.delete(slot)
                session.flush()
            precision = session.get(StylePrecision, (universe_id, entity_id)) if current_version_in_session(session) >= 37 else None
            if precision is not None:  # la précision de style suit son élément (direction artistique, lot 3)
                session.delete(precision)
            before = snapshot(resource)
            self._revision(resource, expected_revision)
            self._unplace(session, universe_id, entity_id)
            self._reserved(session, universe_id, entity_id).deleted = True
            self._enqueue_index(session, resource, deleted=True)
            self._journal(session, universe_id, resource, "delete", before)
            self.forget_provenance(session, universe_id, entity_id)
            session.delete(resource)

    @staticmethod
    def _unplace(session, universe_id, location_id):
        """A deleted location leaves every map it was placed on, and the map areas it named; each such map gets a new
        revision. What campaigns knew of it (heard, visited) goes with it."""
        if current_version_in_session(session) < 23:  # table des cartes au modèle courant (niveaux et zones, migration 23)
            return
        changed = {}
        for place in session.exec(select(MapPlace).where(MapPlace.universe_id == universe_id, MapPlace.location_id == location_id)):
            changed[place.map_id] = session.get(UniverseMap, {"id": place.map_id, "universe_id": universe_id})
            session.delete(place)
        for card in session.exec(select(UniverseMap).where(UniverseMap.universe_id == universe_id)):
            if any(area.get("location_id") == location_id for area in card.areas):
                card.areas = [{**area, "location_id": None} if area.get("location_id") == location_id else area
                              for area in card.areas]
                changed[card.id] = card
        for card in changed.values():
            card.revision += 1
            card.updated_at = utc_now()
            session.add(card)
        for row in session.exec(select(PlaceKnowledge).where(PlaceKnowledge.universe_id == universe_id,
                                                             PlaceKnowledge.location_id == location_id)):
            session.delete(row)
        session.flush()

    def delete_relation(self, universe_id: str, relation_id: str, expected_revision: int):
        with self.transaction() as session:
            self._universe(session, universe_id)
            resource = self._resource(session, Relation, universe_id, relation_id)
            before = snapshot(resource)
            self._revision(resource, expected_revision)
            self._reserved(session, universe_id, relation_id).deleted = True
            self._journal(session, universe_id, resource, "delete", before)
            self.forget_provenance(session, universe_id, relation_id)
            session.delete(resource)

    # Provenance (UC-9) is written in the transaction of the write it describes, so it can never diverge from it.
    # The author is attached to the session by the access policy once it has authorized a write (AccessService.
    # _author); every repository write of that transaction (Studio, onboarding, versions, MCP) then records it.
    AUTHOR = "codex_author"

    def _authored(self, session, universe_id, resource_id, *, keep_manual=False):
        """`keep_manual` : un réordonnancement par l'IA ne touche que la position ; un élément corrigé à la main le reste
        (son contenu ne change pas, et l'avant / après doit continuer de le protéger, lot 5)."""
        author = session.info.get(self.AUTHOR)
        if keep_manual and author is not None and author[1] == "ai" and current_version_in_session(session) >= 10:
            row = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource_id})
            if row is None or row.updated_origin == "manual":
                return
        if author is not None:
            self.record_provenance(session, universe_id, resource_id, *author)

    @staticmethod
    def record_provenance(session, universe_id, resource_id, actor_sub, origin="manual", conversation_id=None):
        if origin not in ("ai", "manual") or current_version_in_session(session) < 10:
            return None
        now = utc_now()
        row = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource_id})
        if row is None:
            row = Provenance(universe_id=universe_id, resource_id=resource_id, created_origin=origin, created_by=actor_sub,
                             created_conversation=conversation_id, created_at=now, updated_origin=origin,
                             updated_by=actor_sub, updated_conversation=conversation_id, updated_at=now)
        else:
            row.updated_origin, row.updated_by, row.updated_conversation, row.updated_at = origin, actor_sub, conversation_id, now
        session.add(row)
        session.flush()
        return row

    # Journal d'annulation (UC-10) : seules les écritures de l'IA portant une conversation y entrent, dans la transaction
    # de l'écriture. Un appel d'outil = une transaction = un groupe, l'unité d'annulation.
    JOURNAL_OFF = "codex_journal_off"
    GROUP = "codex_journal_group"

    def _journal(self, session, universe_id, resource, operation, before=None):
        author = session.info.get(self.AUTHOR)
        if author is None or current_version_in_session(session) < 12 or session.get(UniverseVersion, universe_id) is not None:
            return
        self._history(session, universe_id, resource, operation, before, author)
        if author[1] != "ai" or not author[2] or session.info.get(self.JOURNAL_OFF):
            return
        group = session.info.setdefault(self.GROUP, uuid4().hex)
        previous = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource.id})
        session.add(WriteJournal(universe_id=universe_id, conversation_id=author[2], group_id=group, resource_id=resource.id,
                                 resource_kind=resource_kind(resource), operation=operation, before=before,
                                 before_provenance=provenance_snapshot(previous) if operation != "create" else None,
                                 after_revision=None if operation == "delete" else resource.revision, actor_sub=author[0]))
        session.flush()

    # Historique (co-création, lot 2 : PU-19) et édition simultanée (PU-18) : toute écriture signée de l'univers de base,
    # quels que soient son auteur et sa provenance, entre dans l'historique et sera annoncée aux Studio ouverts.
    AUTHOR_NAME = "codex_author_name"
    PROPOSED_BY = "codex_proposed_by"  # (sub, nom) du contributeur dont la proposition est appliquée
    RESTORED_FROM = "codex_restored_from"
    LIVE = "codex_live_events"

    def _history(self, session, universe_id, resource, operation, before, author):
        kind = resource_kind(resource)
        if current_version_in_session(session) < 30:
            return
        if kind == "map":  # sans l'image : l'historique dit qui a changé la carte, il ne la rétablit pas
            before = {key: value for key, value in before.items() if key != "image_base64"} if before else None
            after = None
        else:
            after = None if operation == "delete" else snapshot(resource)
        proposed = session.info.get(self.PROPOSED_BY) or (None, None)
        entry = HistoryEntry(universe_id=universe_id, resource_id=resource.id, resource_kind=kind, operation=operation,
                             before=json_value(before), after=json_value(after),
                             revision=None if operation == "delete" else resource.revision, actor_sub=author[0],
                             actor_name=session.info.get(self.AUTHOR_NAME), origin=author[1], proposed_by=proposed[0],
                             proposed_by_name=proposed[1], restored_from=session.info.get(self.RESTORED_FROM))
        session.add(entry)
        session.flush()
        session.info.setdefault(self.LIVE, []).append((universe_id, {
            "type": "change", "seq": entry.seq, "resource_id": resource.id, "resource_kind": kind, "operation": operation,
            "revision": entry.revision, "by": {"sub": entry.actor_sub, "name": entry.actor_name}}))

    @staticmethod
    def restore_provenance(session, universe_id, resource_id, value):
        """Remet la provenance telle qu'avant une écriture annulée (absente : supprimée)."""
        if current_version_in_session(session) < 10:
            return
        row = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource_id})
        if value is None:
            if row is not None:
                session.delete(row)
            return
        fields = {name: datetime.fromisoformat(child) if name.endswith("_at") and child else child for name, child in value.items()}
        if row is None:
            row = Provenance(universe_id=universe_id, resource_id=resource_id, **fields)
        else:
            for name, child in fields.items():
                setattr(row, name, child)
        session.add(row)
        session.flush()

    def restore(self, universe_id, value: dict, kind: str):
        """Recrée un élément supprimé par une écriture annulée, avec son id d'origine (jamais un autre élément)."""
        with self.transaction() as session:
            self._universe(session, universe_id)
            reserved = self._reserved(session, universe_id, value["id"])
            if reserved is None or not reserved.deleted:
                raise DomainError("conflict")
            fields = {key: child for key, child in value.items() if key != "revision"}
            if kind == "entity":
                validated = EntityCreate.model_validate(fields)
                self._validate_entity(session, validated)
                resource = Entity(**validated.model_dump(), revision=value["revision"] + 1)
            else:
                validated = RelationCreate.model_validate(fields)
                self._validate_relation(session, validated)
                resource = Relation(**validated.model_dump(), revision=value["revision"] + 1)
            reserved.deleted = False
            session.add(resource)
            session.flush()
            if kind == "entity":
                self._sync_position(session, resource)
                self._enqueue_index(session, resource)
            self._journal(session, universe_id, resource, "create")
            return resource

    @staticmethod
    def forget_provenance(session, universe_id, resource_id):
        if current_version_in_session(session) < 10:
            return
        row = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource_id})
        if row is not None:
            session.delete(row)

    @staticmethod
    def provenance(session, universe_id, resource_id):
        if current_version_in_session(session) < 10:
            return None
        row = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource_id})
        if row is None:
            return None
        return {stage: {"origin": getattr(row, stage + "_origin"), "by": getattr(row, stage + "_by"),
                        "conversation_id": getattr(row, stage + "_conversation"), "at": getattr(row, stage + "_at")}
                for stage in ("created", "updated")}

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
