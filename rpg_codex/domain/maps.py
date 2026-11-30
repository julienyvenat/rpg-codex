"""Cartes d'univers (CDC « Créer un univers par chat », lot 6, UC-19 à UC-21 et UC-25).

Trois sources : une image **générée** par rpg-media à partir de la discussion, un **PNG** (ou JPEG/WebP) importé, une
**scène Foundry VTT** exportée (JSON de la scène + son image de fond ; seul outil externe de la v1). Les lieux de
l'univers sont placés en fraction de la largeur et de la hauteur de l'image (0 à 1), par l'IA ou dans le Studio.

- Écrire : ceux qui écrivent dans l'univers (créateur, co-créateurs), mêmes contrôles que les entités ; une écriture =
  une carte, dans une transaction ; ``expected_revision`` à chaque modification ; provenance ``ai``/``manual``.
- Lire : la vue complète pour qui lit tout l'univers ; un joueur ne voit qu'une carte ``visibility: players`` et, dessus,
  les seuls lieux qui lui sont révélés dans sa campagne. Une carte au plus est la carte du monde (``world``) de la table.
- Image : décodée puis réencodée (format conservé, métadonnées retirées), 16 Mio, 8192 px de côté, 40 Mpx au plus.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import math
import re
import unicodedata
from typing import Annotated, Any

from pydantic import Field, StringConstraints, model_validator
from sqlmodel import select

from .models import Entity, MapPlace, UniverseMap, utc_now
from .repository import DomainError, current_version_in_session, detail
from .schemas import SLUG, LocalId, Localized, StrictModel, Visibility

MapId = Annotated[str, StringConstraints(pattern=rf"^map/{SLUG}$", max_length=200)]
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_SIDE = 8192
MAX_PIXELS = 40_000_000
MAX_PLACES = 500
MAX_NOTES = 500
FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
Base64Image = Annotated[str, StringConstraints(min_length=8, max_length=(MAX_IMAGE_BYTES * 4) // 3 + 8)]
Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class PlaceInput(StrictModel):
    location_id: LocalId
    x: Fraction
    y: Fraction

    @model_validator(mode="before")
    @classmethod
    def numbers(cls, value):
        # Integers 0 and 1 are valid fractions in strict mode too.
        if isinstance(value, dict):
            value = {**value, **{key: float(value[key]) for key in ("x", "y")
                                 if type(value.get(key)) is int}}
        return value


class MapFields(StrictModel):
    id: MapId
    name: Localized
    visibility: Visibility = "gm"
    world: bool = False
    places: list[PlaceInput] = Field(default_factory=list, max_length=MAX_PLACES)


class MapImport(MapFields):
    """Import d'une image (PNG, JPEG ou WebP) encodée en base64."""
    image_base64: Base64Image
    filename: Annotated[str, StringConstraints(max_length=200)] | None = None


class FoundryImport(StrictModel):
    """Scène Foundry VTT (« Export Data » d'une scène, v10 à v13) et son image de fond, qui n'est pas dans l'export."""
    id: MapId
    name: Localized | None = None
    visibility: Visibility = "gm"
    world: bool = False
    scene: dict[str, Any]
    image_base64: Base64Image
    places: list[PlaceInput] = Field(default_factory=list, max_length=MAX_PLACES)


class MapGenerate(MapFields):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    width: int = Field(default=1536, ge=256, le=2048)
    height: int = Field(default=1024, ge=256, le=2048)
    lang: Annotated[str, StringConstraints(pattern=r"^(en|fr)$")] = "en"


class MapPatch(StrictModel):
    expected_revision: int = Field(ge=1)
    name: Localized | None = None
    visibility: Visibility | None = None
    world: bool | None = None


class PlacesUpdate(StrictModel):
    """Place ou déplace les lieux listés, retire ceux de ``remove`` ; les autres lieux de la carte ne bougent pas."""
    expected_revision: int = Field(ge=1)
    places: list[PlaceInput] = Field(default_factory=list, max_length=MAX_PLACES)
    remove: list[LocalId] = Field(default_factory=list, max_length=MAX_PLACES)


def invalid(path, issue, message):
    return DomainError("map_image_invalid", [detail(path, issue, message)])


def decode_base64(value, path="image_base64"):
    value = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise invalid(path, "base64", "The image must be base64 encoded (optionally as a data: URL).") from None
    if len(raw) > MAX_IMAGE_BYTES:
        raise DomainError("map_too_large")
    return raw


def normalize_image(raw, path="image_base64"):
    """Décode, borne et réencode une image ; rend (contenu, type MIME, largeur, hauteur)."""
    from PIL import Image, UnidentifiedImageError
    if len(raw) > MAX_IMAGE_BYTES:
        raise DomainError("map_too_large")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            kind, (width, height) = probe.format, probe.size
            probe.verify()
        if kind not in FORMATS:
            raise invalid(path, "format", "Use a PNG, JPEG or WebP image.")
        if width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
            raise DomainError("map_too_large")
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            if kind == "JPEG" and image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            elif kind != "JPEG" and image.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                image = image.convert("RGBA")
            out = io.BytesIO()
            options = {"PNG": {}, "JPEG": {"quality": 90}, "WEBP": {"quality": 90}}[kind]
            image.save(out, format=kind, **options)
    except DomainError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise DomainError("map_too_large") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise invalid(path, "unreadable", "The image could not be decoded.") from None
    content = out.getvalue()
    if len(content) > MAX_IMAGE_BYTES:
        raise DomainError("map_too_large")
    return content, FORMATS[kind], width, height


def number(value, path, *, minimum=None, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or integer and value != int(value):
        raise invalid(path, "number", "Expected a finite number in the Foundry scene.")
    if minimum is not None and value < minimum:
        raise invalid(path, "number", f"Expected a number >= {minimum} in the Foundry scene.")
    return value


def foundry_scene(scene):
    """Lit une scène Foundry VTT : dimensions, grille, marge et notes de carte ramenées en fractions de la scène.

    Foundry ajoute autour de la scène une marge ``padding`` (fraction des dimensions, arrondie au pas de la grille) :
    les notes sont en coordonnées du canevas, on retire la marge puis on divise par la taille de la scène."""
    width = number(scene.get("width"), "scene.width", minimum=1, integer=True)
    height = number(scene.get("height"), "scene.height", minimum=1, integer=True)
    grid = scene.get("grid", 100)
    if isinstance(grid, dict):  # v12+: {"type", "size", "distance", "units"}
        size, grid_type = grid.get("size", 100), grid.get("type", 1)
        distance, units = grid.get("distance"), grid.get("units")
    else:  # v10/v11: grid (size), gridType, gridDistance, gridUnits
        size, grid_type = grid, scene.get("gridType", 1)
        distance, units = scene.get("gridDistance"), scene.get("gridUnits")
    size = number(size, "scene.grid.size", minimum=1)
    padding = number(scene.get("padding", 0.25), "scene.padding", minimum=0)
    if padding > 0.5:
        raise invalid("scene.padding", "number", "Foundry scene padding is at most 0.5.")
    pad_x = math.ceil(width * padding / size) * size
    pad_y = math.ceil(height * padding / size) * size
    background = scene.get("background") if isinstance(scene.get("background"), dict) else {}
    source = background.get("src") or scene.get("img")
    notes, raw_notes = [], scene.get("notes", [])
    if not isinstance(raw_notes, list) or len(raw_notes) > MAX_NOTES:
        raise invalid("scene.notes", "notes", f"Expected at most {MAX_NOTES} map notes.")
    for index, note in enumerate(raw_notes):
        if not isinstance(note, dict):
            raise invalid(f"scene.notes.{index}", "note", "Each map note must be an object.")
        x = (number(note.get("x"), f"scene.notes.{index}.x") - pad_x) / width
        y = (number(note.get("y"), f"scene.notes.{index}.y") - pad_y) / height
        label = next((note[key] for key in ("text", "label", "name") if isinstance(note.get(key), str) and note[key].strip()), "")
        if 0 <= x <= 1 and 0 <= y <= 1:
            notes.append({"label": label.strip()[:200], "x": round(x, 6), "y": round(y, 6)})
    name = scene.get("name") if isinstance(scene.get("name"), str) and scene["name"].strip() else None
    return {"name": name[:200] if name else None, "width": int(width), "height": int(height), "padding": padding,
            "grid": {"size": size, "type": grid_type if isinstance(grid_type, int) else None,
                     "distance": distance if isinstance(distance, (int, float)) and not isinstance(distance, bool) else None,
                     "units": units[:20] if isinstance(units, str) else None},
            "background": source[:300] if isinstance(source, str) else None, "notes": notes}


def folded(text):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))
                    .casefold().replace("’", "'").split())


def match_notes(notes, locations):
    """Associe les notes Foundry aux lieux par nom (FR ou EN, sans accents ni casse) ou par slug ; un lieu une fois."""
    index = {}
    for location in locations:
        names = [value for value in (location.name or {}).values() if isinstance(value, str)]
        for key in {folded(value) for value in names} | {folded(location.id.split("/", 1)[1].replace("-", " "))}:
            index.setdefault(key, []).append(location.id)
    placed, unplaced, used = [], [], set()
    for note in notes:
        candidates = [value for value in index.get(folded(note["label"]), []) if value not in used]
        if note["label"] and len(set(candidates)) == 1:
            used.add(candidates[0])
            placed.append({"location_id": candidates[0], "x": note["x"], "y": note["y"]})
        else:
            unplaced.append(note)
    return placed, unplaced


def iso(value):
    from .house_rules import iso as house_iso
    return house_iso(value)


class MapsMixin:
    """Méthodes de l'AccessService pour les cartes (mêmes contrôles d'acteur et de contexte que les entités)."""

    def _maps_ready(self, session):
        if current_version_in_session(session) < 13:
            raise DomainError("schema_not_initialized")

    def _map(self, session, universe_id, map_id):
        if not isinstance(map_id, str) or not re.fullmatch(rf"map/{SLUG}", map_id):
            raise DomainError("validation_error")
        card = session.get(UniverseMap, {"id": map_id, "universe_id": universe_id})
        if card is None:
            raise DomainError("not_found")
        return card

    def _map_writer(self, session, actor, universe_id, campaign_ref):
        universe, mode = self._context(session, actor, universe_id, campaign_ref, "write")
        if mode != "full":
            raise DomainError("forbidden")
        self._maps_ready(session)
        return universe

    def _map_view(self, session, card, mode, campaign_ref, lang):
        places = session.exec(select(MapPlace).where(MapPlace.universe_id == card.universe_id, MapPlace.map_id == card.id)
                              .order_by(MapPlace.location_id)).all()
        # La carte vit dans l'univers de base ; un joueur voit ses lieux tels que la version de sa campagne les montre
        # (visibilité et révélations de la version), comme pour les entités.
        source = card.universe_id if mode == "full" else self._route(card.universe_id, campaign_ref)
        if mode != "full":
            if card.visibility != "players":
                return None
            visible = []
            for place in places:
                location = session.get(Entity, {"id": place.location_id, "universe_id": source})
                if location is not None and self._revealed(session, source, campaign_ref, location) is not None:
                    visible.append(place)
            places = visible
        names = {}
        for place in places:
            location = session.get(Entity, {"id": place.location_id, "universe_id": source})
            names[place.location_id] = location.name if mode == "full" else self._fields(
                session, location, self._revealed(session, source, campaign_ref, location), campaign_ref).get("name")
        slug = card.universe_id.split("/", 1)[1], card.id.split("/", 1)[1]
        view = {"id": card.id, "universe_id": card.universe_id, "name": card.name, "source": card.source,
                "visibility": card.visibility, "world": card.world, "mime": card.mime, "width": card.width,
                "height": card.height, "sha256": card.sha256, "revision": card.revision,
                "image_url": "/api/v1/universes/%s/maps/%s/image" % slug,
                "places": [{"location_id": place.location_id, "x": place.x, "y": place.y, "name": names[place.location_id]}
                           for place in places],
                "created_at": iso(card.created_at), "updated_at": iso(card.updated_at)}
        if mode == "full":
            view["origin"] = card.origin  # prompt, fichier et notes non placées : vue créateur/MJ seulement
        return {**self._localize(view, lang), "lang": lang}

    @staticmethod
    def _map_state(session, card, *, image=False):
        """Contenu d'une carte pour l'avant / après et l'annulation (l'image seulement pour rétablir une suppression)."""
        places = session.exec(select(MapPlace).where(MapPlace.universe_id == card.universe_id, MapPlace.map_id == card.id)
                              .order_by(MapPlace.location_id)).all()
        state = {"id": card.id, "universe_id": card.universe_id, "name": card.name, "source": card.source,
                 "visibility": card.visibility, "world": card.world, "mime": card.mime, "width": card.width,
                 "height": card.height, "sha256": card.sha256, "origin": card.origin, "revision": card.revision,
                 "places": [{"location_id": place.location_id, "x": place.x, "y": place.y} for place in places]}
        if image:
            state["image_base64"] = base64.b64encode(card.image).decode()
        return state

    def _restore_places(self, session, card, places):
        for row in session.exec(select(MapPlace).where(MapPlace.universe_id == card.universe_id, MapPlace.map_id == card.id)):
            session.delete(row)
        session.flush()
        for place in places:  # un lieu supprimé depuis ne revient pas sur la carte
            if session.get(Entity, {"id": place["location_id"], "universe_id": card.universe_id}) is not None:
                session.add(MapPlace(universe_id=card.universe_id, map_id=card.id, **place))
        session.flush()

    def _revert_map(self, session, direct, actor, universe_id, entry, current, expected, changed, campaign_ref):
        """Annulation (lot 5, UC-10) d'une écriture de carte par l'IA ; rend la révision rétablie."""
        if entry.operation == "create":
            if current is None:
                return None
            if current.revision != expected:
                raise changed
            direct.delete_map(actor, universe_id, entry.resource_id, current.revision, campaign_ref=campaign_ref)
            return None
        before = entry.before
        if entry.operation == "update":
            if current is None or current.revision != expected:
                raise changed
            current.name, current.visibility, current.world = before["name"], before["visibility"], before["world"]
            current.origin, current.revision, current.updated_at = before["origin"], current.revision + 1, utc_now()
        else:
            if current is not None:
                raise changed
            reserved = self.repository._reserved(session, universe_id, entry.resource_id)
            if reserved is None or not reserved.deleted:
                raise DomainError("conflict")
            reserved.deleted = False
            current = UniverseMap(**{key: before[key] for key in ("id", "universe_id", "name", "source", "visibility", "world",
                                                                    "mime", "width", "height", "sha256", "origin")},
                                  image=base64.b64decode(before["image_base64"]), revision=before["revision"] + 1)
        session.add(current)
        session.flush()
        self._restore_places(session, current, before["places"])
        self._world(session, current)
        return current.revision

    def _apply_places(self, session, card, places, remove=()):
        seen = set()
        for index, place in enumerate(places):
            if place.location_id in seen:
                raise DomainError("validation_error", [detail(f"places.{index}.location_id", "duplicate_place",
                    "A location is placed at most once on a map.")])
            seen.add(place.location_id)
            location = session.get(Entity, {"id": place.location_id, "universe_id": card.universe_id})
            if location is None or location.type != "location":
                raise DomainError("not_found", [detail(f"places.{index}.location_id", "unknown_location",
                    "Place only existing locations (location/...) of this universe; create the location first.")])
        for index, location_id in enumerate(remove):
            if location_id in seen:
                raise DomainError("validation_error", [detail(f"remove.{index}", "duplicate_place",
                    "A location cannot be both placed and removed in the same call.")])
            existing = session.get(MapPlace, {"universe_id": card.universe_id, "map_id": card.id, "location_id": location_id})
            if existing is not None:
                session.delete(existing)
        for place in places:
            row = session.get(MapPlace, {"universe_id": card.universe_id, "map_id": card.id, "location_id": place.location_id})
            row = row or MapPlace(universe_id=card.universe_id, map_id=card.id, location_id=place.location_id, x=0, y=0)
            row.x, row.y = place.x, place.y
            session.add(row)
        session.flush()

    def _world(self, session, card):
        """Une seule carte du monde par univers."""
        if not card.world:
            return
        for other in session.exec(select(UniverseMap).where(UniverseMap.universe_id == card.universe_id,
                                                            UniverseMap.id != card.id, UniverseMap.world == True)):  # noqa: E712
            other.world, other.revision, other.updated_at = False, other.revision + 1, utc_now()
            session.add(other)

    def _store_map(self, session, universe_id, value, *, source, content, mime, width, height, origin, places):
        self.repository._reserve(session, universe_id, value.id)
        card = UniverseMap(id=value.id, universe_id=universe_id, name=value.name.model_dump(), source=source,
                           visibility=value.visibility, world=value.world, mime=mime, width=width, height=height,
                           sha256=hashlib.sha256(content).hexdigest(), image=content, origin=origin)
        session.add(card)
        session.flush()
        self._world(session, card)
        self._apply_places(session, card, places)
        self.repository._journal(session, universe_id, card, "create")
        self.repository._authored(session, universe_id, value.id)
        return card

    # ---- Lecture ----

    def list_maps(self, actor, universe_id, *, campaign_ref=None, lang="en", limit=50, offset=0):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            self._maps_ready(session)
            cards = session.exec(select(UniverseMap).where(UniverseMap.universe_id == universe_id).order_by(UniverseMap.id))
            values = [view for card in cards if (view := self._map_view(session, card, mode, campaign_ref, lang)) is not None]
            return self._page(values, limit, offset, lang)

    def get_map(self, actor, universe_id, map_id, *, campaign_ref=None, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            self._maps_ready(session)
            view = self._map_view(session, self._map(session, universe_id, map_id), mode, campaign_ref, lang)
            if view is None:
                raise DomainError("not_found")
            return view

    def map_image(self, actor, universe_id, map_id, *, campaign_ref=None):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            self._maps_ready(session)
            card = self._map(session, universe_id, map_id)
            if mode != "full" and card.visibility != "players":
                raise DomainError("not_found")
            return card.image, card.mime, card.sha256

    # ---- Écriture ----

    def import_map(self, actor, universe_id, value: MapImport, *, campaign_ref=None, lang="en"):
        self._actor(actor, "write")
        content, mime, width, height = normalize_image(decode_base64(value.image_base64))
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._store_map(session, universe_id, value, source="png", content=content, mime=mime, width=width,
                                   height=height, origin={"filename": value.filename}, places=value.places)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def import_foundry_scene(self, actor, universe_id, value: FoundryImport, *, campaign_ref=None, lang="en"):
        self._actor(actor, "write")
        scene = foundry_scene(value.scene)
        content, mime, width, height = normalize_image(decode_base64(value.image_base64))
        if abs(width / height - scene["width"] / scene["height"]) > 0.02:
            raise invalid("image_base64", "aspect_ratio", "The image does not have the proportions of the Foundry scene "
                          f"({scene['width']}x{scene['height']}); send the scene background image.")
        name = value.name or (Localized(en=scene["name"], fr=scene["name"]) if scene["name"] else None)
        if name is None:
            raise DomainError("validation_error", [detail("name", "missing", "Name the map: the Foundry scene has no name.")])
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            locations = session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type == "location")
                                     .order_by(Entity.id)).all()
            explicit = {place.location_id for place in value.places}
            matched, unplaced = match_notes(scene["notes"], [row for row in locations if row.id not in explicit])
            places = list(value.places) + [PlaceInput.model_validate(place) for place in matched]
            origin = {"tool": "foundry-vtt", "scene": scene["name"], "background": scene["background"],
                      "scene_size": [scene["width"], scene["height"]], "padding": scene["padding"], "grid": scene["grid"],
                      "notes": len(scene["notes"]), "unplaced_notes": unplaced}
            fields = MapFields(id=value.id, name=name, visibility=value.visibility, world=value.world)
            card = self._store_map(session, universe_id, fields, source="foundry", content=content, mime=mime,
                                   width=width, height=height, origin=origin, places=places)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def generate_map(self, actor, universe_id, value: MapGenerate, *, campaign_ref=None, lang="en"):
        """Génère l'image par rpg-media (jamais sous verrou : la génération peut durer), puis l'enregistre."""
        self._actor(actor, "write")
        if actor.token_use != "user":
            raise DomainError("forbidden")  # l'image appartient au membre, côté rpg-media
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            if self.repository._reserved(session, universe_id, value.id) is not None:
                raise DomainError("conflict", [detail("id", "id_taken", "This id is already used (or was used by a "
                    "deleted element) in this universe; ids are never reused. Choose another id.")])
        generated = self.media.generate_map(actor.sub, universe_id, value.prompt, width=value.width, height=value.height,
                                            lang=value.lang)
        content, mime, width, height = normalize_image(generated["content"], "generated")
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            origin = {"prompt": value.prompt, "asset_ref": generated["asset_ref"], "job_ref": generated["job_ref"],
                      "provider": generated.get("provider"), "model": generated.get("model")}
            card = self._store_map(session, universe_id, value, source="generated", content=content, mime=mime,
                                   width=width, height=height, origin=origin, places=value.places)
            return self._map_view(session, card, "full", campaign_ref, lang)

    # Modifier ou supprimer une carte corrigée à la main : comme pour les éléments, l'écriture de l'IA attend le créateur
    # (avant / après, lot 5, UC-8) ; chaque écriture de l'IA d'une conversation est journalisée pour l'annulation (UC-10).
    def update_map(self, actor, universe_id, map_id, patch: MapPatch, *, campaign_ref=None, lang="en"):
        self._actor(actor, "write")
        return self._with_pending(*self._guard(actor, "map", universe_id, map_id, campaign_ref, "update",
            lambda: self._update_map(actor, universe_id, map_id, patch, campaign_ref, lang),
            patch.model_dump(mode="json", exclude_unset=True, exclude={"expected_revision"})))

    def set_map_places(self, actor, universe_id, map_id, update: PlacesUpdate, *, campaign_ref=None, lang="en"):
        self._actor(actor, "write")
        return self._with_pending(*self._guard(actor, "map", universe_id, map_id, campaign_ref, "update",
            lambda: self._set_map_places(actor, universe_id, map_id, update, campaign_ref, lang),
            update.model_dump(mode="json", exclude={"expected_revision"})))

    def delete_map(self, actor, universe_id, map_id, expected_revision, *, campaign_ref=None):
        self._actor(actor, "write")
        return self._with_pending(*self._guard(actor, "map", universe_id, map_id, campaign_ref, "delete",
            lambda: self._delete_map(actor, universe_id, map_id, expected_revision, campaign_ref)))

    def _update_map(self, actor, universe_id, map_id, patch, campaign_ref, lang):
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._map(session, universe_id, map_id)
            before = self._map_state(session, card)
            self.repository._revision(card, patch.expected_revision)
            if patch.name is not None:
                card.name = patch.name.model_dump()
            for field in ("visibility", "world"):
                if getattr(patch, field) is not None:
                    setattr(card, field, getattr(patch, field))
            session.add(card)
            session.flush()
            self._world(session, card)
            self.repository._journal(session, universe_id, card, "update", before)
            self.repository._authored(session, universe_id, map_id)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def _set_map_places(self, actor, universe_id, map_id, update, campaign_ref, lang):
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._map(session, universe_id, map_id)
            before = self._map_state(session, card)
            self.repository._revision(card, update.expected_revision)
            self._apply_places(session, card, update.places, update.remove)
            if update.places or update.remove:
                # Une note Foundry dont le lieu vient d'être placé n'est plus « à placer ».
                labels = {folded(place.location_id.split("/", 1)[1].replace("-", " ")) for place in update.places}
                for place in update.places:
                    location = session.get(Entity, {"id": place.location_id, "universe_id": universe_id})
                    labels |= {folded(value) for value in (location.name or {}).values() if isinstance(value, str)}
                notes = card.origin.get("unplaced_notes")
                if isinstance(notes, list):
                    card.origin = {**card.origin, "unplaced_notes": [note for note in notes if folded(note.get("label")) not in labels]}
            session.add(card)
            session.flush()
            self.repository._journal(session, universe_id, card, "update", before)
            self.repository._authored(session, universe_id, map_id)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def _delete_map(self, actor, universe_id, map_id, expected_revision, campaign_ref):
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._map(session, universe_id, map_id)
            before = self._map_state(session, card, image=True)
            self.repository._revision(card, expected_revision)
            for place in session.exec(select(MapPlace).where(MapPlace.universe_id == universe_id, MapPlace.map_id == map_id)):
                session.delete(place)
            session.flush()
            self.repository._reserved(session, universe_id, map_id).deleted = True
            self.repository._journal(session, universe_id, card, "delete", before)
            self.repository.forget_provenance(session, universe_id, map_id)
            session.delete(card)
