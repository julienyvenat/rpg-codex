"""« Nouvel univers » : points de départ, vérification et « prêt à jouer ».

Every write goes through AccessService policy; the helpers below only batch
existing operations in one transaction so a review step is atomic.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
import re
import stat
import unicodedata
from zipfile import ZipFile

from pydantic import ValidationError
from sqlmodel import select
import yaml

from .archive import MAX_BYTES, MAX_FILES, SafeUniqueLoader
from .models import Entity, Relation, Revelation, ScenarioPosition
from .repository import DomainError, PARENTS
from .schemas import EntityCreate, EntityPatch, RelationCreate, RelationPatch, UniverseCreate
from .versions import routed

START_TAG = "lieu-de-depart"
IMPORT_TAG = "import-notes"
MAX_NOTE_BYTES = 1024 * 1024
MAX_NOTES = 500
REVIEW_TYPES = ("location", "npc", "faction", "lore", "scenario", "item", "ability", "race", "calendar")
CHILDREN = {"scenario": ("act",), "act": ("scene",), "scene": ("encounter", "clue")}

# Folder names and front matter values accepted for free Markdown / Obsidian notes.
ALIASES = {
    "location": ("lieu", "lieux", "location", "locations", "place", "places", "region", "regions", "ville", "villes"),
    "npc": ("pnj", "npc", "npcs", "personnage", "personnages", "character", "characters", "people"),
    "faction": ("faction", "factions", "organisation", "organisations", "organization", "organizations", "guilde", "guildes"),
    "lore": ("lore", "histoire", "background", "chronique", "chroniques", "notes", "monde", "world"),
    "item": ("objet", "objets", "item", "items", "tresor", "tresors"),
    "scenario": ("scenario", "scenarios", "aventure", "aventures", "quete", "quetes", "quest", "quests", "adventure", "adventures"),
}
ALIAS_TYPES = {alias: kind for kind, values in ALIASES.items() for alias in values}


def slugify(value, fallback="note"):
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:80].strip("-")
    return text or fallback


def _localized(text, lang):
    return {"en": text, "fr": None} if lang == "en" else {"en": None, "fr": text}


def _front_matter(text):
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    try:
        header = yaml.load(text[4:end], Loader=SafeUniqueLoader)
    except Exception:
        header = None
    rest = text[end + 4:]
    return (header if isinstance(header, dict) else {}), rest[1:] if rest.startswith("\n") else rest


def _note_type(path, header):
    declared = header.get("type") or header.get("codex_type") or header.get("categorie")
    if isinstance(declared, str) and slugify(declared, "") in ALIAS_TYPES:
        return ALIAS_TYPES[slugify(declared, "")]
    for part in reversed(path.parts[:-1]):
        if slugify(part, "") in ALIAS_TYPES:
            return ALIAS_TYPES[slugify(part, "")]
    return "lore"


def _note_name(path, header, body):
    for key in ("name", "nom", "title", "titre"):
        if isinstance(header.get(key), str) and header[key].strip():
            return header[key].strip()[:200], body
    match = re.match(r"\s*#\s+(.+?)\s*(?:\n|$)", body)
    if match:
        return match.group(1)[:200], body[match.end():]
    return path.stem.strip()[:200] or "Note", body


def read_notes(payload):
    """Parse a ZIP of free Markdown notes (Obsidian vault or plain folders)."""
    if not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
        raise DomainError("validation_error")
    notes, ignored = [], []
    try:
        with ZipFile(BytesIO(payload)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES:
                raise ValueError()
            size = 0
            for info in infos:
                name = info.filename
                path = PurePosixPath(name)
                if (not name or len(name) > 500 or "\x00" in info.orig_filename or "\\" in name or path.is_absolute()
                        or ".." in path.parts or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1):
                    raise ValueError()
                size += info.file_size
                if size > MAX_BYTES:
                    raise ValueError()
                if info.is_dir():
                    continue
                hidden = any(part.startswith((".", "_")) or part == "__MACOSX" for part in path.parts)
                if hidden or path.suffix.lower() != ".md" or info.file_size > MAX_NOTE_BYTES or len(notes) >= MAX_NOTES:
                    ignored.append(name)
                    continue
                content = archive.read(info)
                if len(content) != info.file_size:
                    raise ValueError()
                try:
                    text = content.decode("utf-8-sig").replace("\r\n", "\n")
                except UnicodeDecodeError:
                    ignored.append(name)
                    continue
                header, body = _front_matter(text)
                kind = _note_type(path, header)
                title, body = _note_name(path, header, body)
                tags = header.get("tags")
                tags = [tags] if isinstance(tags, str) else tags if isinstance(tags, list) else []
                start = kind == "location" and any(header.get(key) is True for key in ("depart", "départ", "start"))
                notes.append({"path": name, "type": kind, "name": title, "body": body.strip(),
                              "tags": [slugify(tag, "") for tag in tags if isinstance(tag, (str, int))][:20], "start": start,
                              "slug": slugify(header.get("id") if isinstance(header.get("id"), str) else path.stem)})
    except DomainError:
        raise
    except Exception:
        raise DomainError("validation_error") from None
    return notes, sorted(ignored)


EXAMPLE_ENTITIES = (
    ("location", "coast", "The coast", "La côte", {}, {"en": "Fishing boats follow the lanterns along the cliffs.", "fr": "Les pêcheurs suivent les lanternes le long des falaises."}),
    ("location", "harbor", "Quiet harbor", "Port tranquille", {"terrain": {"en": "Docks and narrow alleys", "fr": "Quais et ruelles étroites"}},
     {"en": "A small harbor where everyone knows the lighthouse keeper.", "fr": "Un petit port où chacun connaît la gardienne du phare."}),
    ("location", "lighthouse", "Old lighthouse", "Vieux phare", {}, {"en": "GM secret: the light was hidden under the cellar.", "fr": "Secret MJ : la lumière a été cachée sous la cave."}),
    ("faction", "keepers", "Lantern keepers", "Gardiens des lanternes", {"purpose": {"en": "Keep the coastal fires burning.", "fr": "Maintenir les feux du littoral."}}, None),
    ("npc", "mara", "Mara", "Mara", {"role": {"en": "Harbor guide", "fr": "Guide du port"}}, None),
    ("item", "copper-key", "Copper key", "Clé de cuivre", {"category": "key", "weight_kg": 0.1, "properties": {"en": "Opens the lighthouse door.", "fr": "Ouvre la porte du phare."}}, None),
    ("lore", "first-lantern", "The first lantern", "La première lanterne", {"summary": {"en": "Legend of the founding keepers.", "fr": "Légende des premiers gardiens."}}, None),
    ("scenario", "missing-light", "The missing light", "La lumière disparue",
     {"premise": {"en": "The lighthouse no longer lights up.", "fr": "Le phare ne s'allume plus."}, "objectives": [{"en": "Find the lantern.", "fr": "Retrouver la lanterne."}]}, None),
    ("act", "arrival", "Arrival", "Arrivée", {"scenario_id": "scenario/missing-light", "position": 0, "objective": {"en": "Understand the disappearance.", "fr": "Comprendre la disparition."}}, None),
    ("scene", "harbor", "Ask at the harbor", "Enquête au port", {"act_id": "act/arrival", "position": 0, "location_id": "location/harbor", "npc_ids": ["npc/mara"]}, None),
    ("scene", "lighthouse", "Reach the lighthouse", "Atteindre le phare", {"act_id": "act/arrival", "position": 1, "location_id": "location/lighthouse"}, None),
    ("clue", "burn-mark", "A burn mark", "Une trace de brûlure", {"scene_id": "scene/harbor", "position": 0, "text": {"en": "The rope bears a soot mark.", "fr": "La corde porte une trace de suie."},
     "discovery": {"en": "Look at the mooring.", "fr": "Observer l'amarre."}, "target_entity_ids": ["location/lighthouse"]}, None),
)
EXAMPLE_RELATIONS = (("coast-harbor", "location/coast", "location/harbor", "contains"),
                     ("coast-lighthouse", "location/coast", "location/lighthouse", "contains"),
                     ("mara-keepers", "npc/mara", "faction/keepers", "member_of"))


class OnboardingService:
    def __init__(self, access):
        self.access = access
        self.repository = access.repository

    def _editor(self, session, actor, universe_id, campaign_ref, operation="write"):
        universe, mode = self.access._context(session, actor, universe_id, campaign_ref, operation)
        if mode != "full":
            raise DomainError("forbidden")
        return universe

    def from_example(self, actor, value: UniverseCreate):
        """Création à partir de l'exemple : tout reste « MJ seul »."""
        self.access._actor(actor, "write")
        with self.repository.transaction():
            # One policy check; the example has no rules bindings, so entities go straight to storage.
            self.access.create_universe(actor, value)
            for kind, slug, en, fr, data, body in EXAMPLE_ENTITIES:
                # Identifiers are unique per universe (schema 7): the example keeps its own short ids.
                self.repository.create_entity(EntityCreate(
                    id=kind + "/" + slug, universe_id=value.id, type=kind, name={"en": en, "fr": fr}, body=body,
                    data=data, tags=[START_TAG] if kind + "/" + slug == "location/harbor" else []))
            for slug, source, target, kind in EXAMPLE_RELATIONS:
                self.repository.create_relation(RelationCreate(id="relation/" + slug, universe_id=value.id,
                                                                  source_id=source, target_id=target, kind=kind))
            return self.access.get_universe(actor, value.id, bilingual=True)

    @routed
    def import_notes(self, actor, universe_id, payload, *, lang="fr", campaign_ref=None):
        """Importe des notes Markdown libres en fiches « MJ seul » à vérifier."""
        self.access._actor(actor, "write")
        self.access._lang(lang)
        notes, ignored = read_notes(payload)
        created = []
        with self.repository.transaction() as session:
            self._editor(session, actor, universe_id, campaign_ref)
            taken = set()
            for note in notes:
                base = note["type"] + "/" + note["slug"]
                entity_id, index = base, 2
                # Identifiers are never reused inside their universe, even after deletion.
                while entity_id in taken or self.repository._reserved(session, universe_id, entity_id) is not None:
                    entity_id, index = f"{base}-{index}", index + 1
                tags = list(dict.fromkeys([IMPORT_TAG, *[tag for tag in note["tags"] if tag], *([START_TAG] if note["start"] else [])]))
                try:
                    value = EntityCreate(id=entity_id, universe_id=universe_id, type=note["type"], name=_localized(note["name"], lang),
                                         body=_localized(note["body"], lang) if note["body"] else None, tags=tags)
                except ValidationError:
                    ignored.append(note["path"])
                    continue
                # Notes never carry rules bindings: one policy check above covers the whole import.
                self.repository.create_entity(value)
                taken.add(entity_id)
                created.append(entity_id)
            if any(note["start"] for note in notes):
                starts = [row for row in self._entities(session, universe_id) if START_TAG in row.tags]
                for row in starts[1:]:
                    self._retag(row, [tag for tag in row.tags if tag != START_TAG])
        return {"created": created, "ignored": sorted(ignored)}

    def _entities(self, session, universe_id):
        return list(session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id)))

    def _retag(self, row, tags):
        self.repository.update_entity(row.universe_id, row.id, EntityPatch(expected_revision=row.revision, tags=tags))

    @staticmethod
    def _suggested_start(rows):
        locations = [row for row in rows if row.type == "location"]
        acts = {row.id: row for row in rows if row.type == "act"}
        scenes = sorted((row for row in rows if row.type == "scene" and row.data.get("location_id") and row.data["act_id"] in acts),
                        key=lambda row: (acts[row.data["act_id"]].data["scenario_id"], acts[row.data["act_id"]].data["position"],
                                         row.data["position"], row.id))
        if scenes:
            return scenes[0].data["location_id"]
        return locations[0].id if len(locations) == 1 else None

    @routed
    def readiness(self, actor, universe_id, *, campaign_ref=None, lang="en"):
        """Minimum jouable : nom, système de règles, lieu de départ et un scénario."""
        self.access._actor(actor, "read")
        self.access._lang(lang)
        with self.repository.transaction() as session:
            universe = self._editor(session, actor, universe_id, campaign_ref, "read")
            rows = self._entities(session, universe_id)
            starts = [row for row in rows if row.type == "location" and START_TAG in row.tags]
            scenarios = [row for row in rows if row.type == "scenario"]
            name = (universe.name or {}).get(lang) or (universe.name or {}).get("en") or (universe.name or {}).get("fr")
            items = [
                {"key": "name", "done": bool(name), "value": name},
                {"key": "rules", "done": bool(universe.edition_id), "value": universe.edition_id},
                {"key": "start_location", "done": bool(starts), "value": starts[0].id if starts else None},
                {"key": "scenario", "done": bool(scenarios), "value": scenarios[0].id if scenarios else None},
            ]
            counts = {}
            for row in rows:
                counts[row.type] = counts.get(row.type, 0) + 1
            done = sum(item["done"] for item in items)
            return {"universe_id": universe_id, "items": items, "done": done, "total": len(items), "ready": done == len(items),
                    "suggested_start_location_id": None if starts else self._suggested_start(rows),
                    "counts": counts, "players_visible": sum(row.visibility == "players" for row in rows)}

    @routed
    def set_start_location(self, actor, universe_id, location_id, *, campaign_ref=None):
        self.access._actor(actor, "write")
        with self.repository.transaction() as session:
            self._editor(session, actor, universe_id, campaign_ref)
            target = self.repository._resource(session, Entity, universe_id, location_id)
            if target.type != "location":
                raise DomainError("validation_error")
            for row in self._entities(session, universe_id):
                if row.id != location_id and START_TAG in row.tags:
                    self._retag(row, [tag for tag in row.tags if tag != START_TAG])
            if START_TAG not in target.tags:
                self._retag(target, [*target.tags, START_TAG])
        return self.readiness(actor, universe_id, campaign_ref=campaign_ref)

    @routed
    def all_gm_only(self, actor, universe_id, *, campaign_ref=None):
        """« Tout passer en MJ seul » : fiches et relations, révélations conservées mais inactives."""
        self.access._actor(actor, "write")
        updated = []
        with self.repository.transaction() as session:
            self._editor(session, actor, universe_id, campaign_ref)
            for row in self._entities(session, universe_id):
                if row.visibility != "gm" or row.field_visibility:
                    self.repository.update_entity(universe_id, row.id, EntityPatch(expected_revision=row.revision, visibility="gm", field_visibility={}))
                    updated.append(row.id)
            for row in session.exec(select(Relation).where(Relation.universe_id == universe_id).order_by(Relation.id)):
                if row.visibility != "gm" or row.field_visibility:
                    self.repository.update_relation(universe_id, row.id, RelationPatch(expected_revision=row.revision, visibility="gm", field_visibility={}))
                    updated.append(row.id)
        return {"updated": updated}

    @routed
    def remove(self, actor, universe_id, items, *, campaign_ref=None):
        """Retire des fiches, leur arborescence de scénario et les références qui les visent."""
        self.access._actor(actor, "write")
        with self.repository.transaction() as session:
            self._editor(session, actor, universe_id, campaign_ref)
            rows = {row.id: row for row in self._entities(session, universe_id)}
            removed = set()
            for item in items:
                row = rows.get(item["id"])
                if row is None:
                    raise DomainError("not_found")
                if row.revision != item["expected_revision"]:
                    raise DomainError("conflict")
                removed.add(row.id)
            pending = list(removed)
            while pending:
                parent = rows[pending.pop()]
                for child_type in CHILDREN.get(parent.type, ()):
                    field = PARENTS[child_type][0]
                    for row in rows.values():
                        if row.type == child_type and row.data.get(field) == parent.id and row.id not in removed:
                            removed.add(row.id)
                            pending.append(row.id)
            updated = []
            for row in rows.values():
                if row.id in removed:
                    continue
                data = self._without(row.type, row.data, removed)
                if data != row.data:
                    self.repository.update_entity(universe_id, row.id, EntityPatch(expected_revision=row.revision, data=data))
                    updated.append(row.id)
            for relation in session.exec(select(Relation).where(Relation.universe_id == universe_id)):
                if relation.source_id in removed or relation.target_id in removed:
                    for revelation in session.exec(select(Revelation).where(
                            Revelation.universe_id == universe_id, Revelation.resource_id == relation.id)):
                        self.access._delete_revelation(session, revelation)
                    self.repository.delete_relation(universe_id, relation.id, relation.revision)
            # Scenario slots reference their parent entity: drop them all before any entity.
            for entity_id in removed:
                slot = session.get(ScenarioPosition, {"entity_id": entity_id, "universe_id": universe_id})
                if slot is not None:
                    session.delete(slot)
            session.flush()
            for entity_id in sorted(removed):
                row = rows[entity_id]
                for revelation in session.exec(select(Revelation).where(
                        Revelation.universe_id == universe_id, Revelation.resource_id == entity_id)):
                    self.access._delete_revelation(session, revelation)
                row.revision += 1
                self.repository._reserved(session, universe_id, entity_id).deleted = True
                self.repository._enqueue_index(session, row, deleted=True)
                self.repository.forget_provenance(session, universe_id, entity_id)
                session.delete(row)
            session.flush()
        return {"removed": sorted(removed), "updated": sorted(updated)}

    @staticmethod
    def _without(entity_type, data, removed):
        data = dict(data)
        if entity_type == "scene":
            if data.get("location_id") in removed:
                data.pop("location_id")
            if "npc_ids" in data:
                data["npc_ids"] = [value for value in data["npc_ids"] if value not in removed]
            if "issues" in data:
                data["issues"] = [{key: value for key, value in issue.items() if not (key == "next_scene_id" and value in removed)}
                                  for issue in data["issues"]]
        if entity_type == "encounter":
            data["creatures"] = [{key: value for key, value in creature.items() if not (key == "npc_id" and value in removed)}
                                 for creature in data["creatures"]]
        if entity_type == "clue" and "target_entity_ids" in data:
            data["target_entity_ids"] = [value for value in data["target_entity_ids"] if value not in removed]
        for key in ("race_id", "homeland_id"):
            if data.get(key) in removed:
                data.pop(key)
        return data
