"""Cartes d'univers (CDC « Créer un univers par chat », lot 6, UC-19 à UC-21 et UC-25) et leurs murs, portes, fenêtres et
lumières (CDC « Murs, portes, vision et éclairage », lot 0, MV-1 et MV-4).

Trois sources : une image **générée** par rpg-media à partir de la discussion, un **PNG** (ou JPEG/WebP) importé, une
**scène Foundry VTT** exportée (JSON de la scène + son image de fond ; seul outil externe de la v1). Les lieux de
l'univers sont placés en fraction de la largeur et de la hauteur de l'image (0 à 1), par l'IA ou dans le Studio.

- Écrire : ceux qui écrivent dans l'univers (créateur, co-créateurs), mêmes contrôles que les entités ; une écriture =
  une carte, dans une transaction ; ``expected_revision`` à chaque modification ; provenance ``ai``/``manual``.
- Lire : la vue complète pour qui lit tout l'univers ; un joueur ne voit qu'une carte ``visibility: players`` et, dessus,
  les seuls lieux qui lui sont révélés dans sa campagne. Une carte au plus est la carte du monde (``world``) de la table.
- Image : décodée puis réencodée (format conservé, métadonnées retirées), 16 Mio, 8192 px de côté, 40 Mpx au plus.
- Murs et lumières : segments et positions en fractions de l'image, rayons de lumière en pieds ; importés d'une scène
  Foundry VTT ou d'un fichier Universal VTT (import tolérant : les éléments non pris en charge sont rapportés), ou
  dessinés dans le Studio. Un joueur ne les reçoit jamais du codex : la table calcule ce que voit son personnage.

Carte du monde et voyages, lot 0 (MO-1 à MO-3, MO-5, MO-12, MO-13) : chaque carte a un niveau (monde, région, lieu) ; ses
zones (contours) peuvent ouvrir une carte plus détaillée et être des terres connues de tous dès le départ ; un lieu placé
peut être connu au départ, entendu (nom et emplacement approximatif) ou visité dans une campagne. Un joueur ne reçoit ni
les terres inconnues (zones absentes, image voilée hors des terres connues) ni les lieux secrets (ni nom, ni position, ni
lien).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import math
import re
import threading
import unicodedata
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import delete
from sqlmodel import select

from .models import DEFAULT_WALL_HEIGHT, Entity, MapFile, MapPlace, PlaceKnowledge, UniverseMap, UniverseServiceGrant, utc_now
from .repository import DomainError, current_version_in_session, detail
from .schemas import SLUG, LocalId, Localized, StrictModel, Visibility

MapId = Annotated[str, StringConstraints(pattern=rf"^map/{SLUG}$", max_length=200)]
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_SIDE = 8192
MAX_PIXELS = 40_000_000
MAX_PLACES = 500
MAX_NOTES = 500
MAX_WALLS = 5000
MAX_LIGHTS = 500
MAX_TERRAIN = 500  # zones de terrain difficile par carte
MAX_TERRAIN_POINTS = 100
MAX_ELEVATION = 500  # zones d'altitude par carte
MAX_RAW = 50_000  # éléments lus au plus dans un fichier importé (les suivants rendent le fichier invalide)
MAX_IGNORED = 200  # lignes détaillées du rapport d'import ; le total reste compté
FEET_PER_CELL = 5  # une case = 5 ft (SRD) ; les rayons importés sont ramenés en pieds
FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
Base64Image = Annotated[str, StringConstraints(min_length=8, max_length=(MAX_IMAGE_BYTES * 4) // 3 + 8)]
Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Level = Literal["world", "region", "place"]
RANK = {"world": 0, "region": 1, "place": 2}  # une zone n'ouvre qu'une carte de rang supérieur (monde → région → lieu)
MAX_AREAS = 200
HEARD_GRID = 10  # lieu entendu : position ramenée au centre d'une case de 1/10 de l'image (MO-13)
MAP_STYLES = {"world": "style/world-map", "region": "style/region-map", "place": "style/place-map"}  # rpg-media
IMAGE_SIZES = (512, 1024, 2048)  # côté le plus long des images réduites (téléphone)
FOG = (214, 219, 226)  # voile des terres inconnues


class PlaceInput(StrictModel):
    location_id: LocalId
    x: Fraction
    y: Fraction
    known: bool | None = None  # connu de tous dès le départ (MO-1) ; absent : inchangé (faux pour un nouveau lieu)

    @model_validator(mode="before")
    @classmethod
    def numbers(cls, value):
        # Integers 0 and 1 are valid fractions in strict mode too.
        if isinstance(value, dict):
            value = {**value, **{key: float(value[key]) for key in ("x", "y")
                                 if type(value.get(key)) is int}}
        return value


def floats(value, keys):
    # Les entiers 0 et 1 sont des fractions valides, en mode strict aussi.
    if isinstance(value, dict):
        value = {**value, **{key: float(value[key]) for key in keys if type(value.get(key)) is int}}
        if isinstance(value.get("c"), list):
            value["c"] = [float(item) if type(item) is int else item for item in value["c"]]
    return value


ElementId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]
Feet = Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)]
Meters = Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)]


class Wall(StrictModel):
    """Segment d'une carte : un mur bloque la vue et le passage, une fenêtre le passage seulement (MV-4) ; une porte
    ouverte ne bloque rien, fermée ou verrouillée elle bloque les deux. ``secret``, ``dc`` et ``discovered`` : MJ seul."""
    id: ElementId
    kind: Literal["wall", "window", "door"] = "wall"
    c: Annotated[list[Fraction], Field(min_length=4, max_length=4)]
    door: Literal["open", "closed", "locked"] | None = None
    secret: bool = False
    dc: int | None = Field(default=None, ge=1, le=40)
    discovered: bool = False
    height: Meters | None = None  # mètres ; absent = hauteur par défaut de la carte (HA-7)

    _numbers = model_validator(mode="before")(classmethod(lambda cls, value: floats(value, ())))

    @model_validator(mode="after")
    def closed_by_default(self):
        if self.kind == "door" and self.door is None:
            self.door = "closed"
        return self


class Light(StrictModel):
    """Source de lumière posée sur la carte : rayon de lumière vive et rayon extérieur de pénombre, en pieds."""
    id: ElementId
    x: Fraction
    y: Fraction
    bright: Feet = 0
    dim: Feet = 0
    color: Annotated[str, StringConstraints(pattern=r"^#[0-9a-f]{6}$")] | None = None
    on: bool = True

    _numbers = model_validator(mode="before")(classmethod(lambda cls, value: floats(value, ("x", "y", "bright", "dim"))))

class DifficultTerrain(StrictModel):
    """Zone de terrain difficile (boue, éboulis…, MD-15) : contour fermé ``[x0, y0, x1, y1, …]`` de 3 points au moins, en
    fractions de l'image. Son coût est celui des règles de l'univers (règle maison ``distances-difficult-terrain-multiplier``)."""
    id: ElementId
    c: Annotated[list[Fraction], Field(min_length=6, max_length=2 * MAX_TERRAIN_POINTS)]

    _numbers = model_validator(mode="before")(classmethod(lambda cls, value: floats(value, ())))


class ElevationZone(StrictModel):
    """Zone d'altitude (falaise, estrade, balcon, toit…, HA-5) : contour fermé comme le terrain difficile et hauteur du sol
    de la zone au-dessus du niveau 0 de la carte, en mètres (1 case = 1,5 m)."""
    id: ElementId
    c: Annotated[list[Fraction], Field(min_length=6, max_length=2 * MAX_TERRAIN_POINTS)]
    height: Meters

    _numbers = model_validator(mode="before")(classmethod(lambda cls, value: floats(value, ())))


class Area(StrictModel):
    """Zone d'une carte (MO-1 à MO-3) : contour fermé ``[x0, y0, x1, y1, …]`` en fractions de l'image, nom, lieu de l'univers
    qu'elle représente (une région, un royaume…), carte plus détaillée qu'elle ouvre d'un clic et terre connue de tous dès
    le départ (``known``) ; une zone inconnue est voilée et absente pour les joueurs tant que le groupe ne la connaît pas."""
    id: ElementId
    c: Annotated[list[Fraction], Field(min_length=6, max_length=2 * MAX_TERRAIN_POINTS)]
    name: Localized | None = None
    location_id: LocalId | None = None
    map_id: MapId | None = None
    known: bool = False

    _numbers = model_validator(mode="before")(classmethod(lambda cls, value: floats(value, ())))


def player_image(card):
    """Le codex peut-il servir l'image à un joueur ? Jamais celle d'une carte de combat (niveau « place »), en 2D comme en
    3D : elle montre le non-exploré et la pièce derrière une porte secrète, seule la table qui tient le brouillard la sert
    (YVE-563, YVE-564). Celle d'une carte 3D du monde ou de région, seulement voilée par ses zones."""
    return card.level != "place" and (not card.scene3d or bool(card.areas))


class AreasUpdate(StrictModel):
    """Remplace les zones d'une carte d'un bloc."""
    expected_revision: int = Field(ge=1)
    areas: list[Area] = Field(max_length=MAX_AREAS)


class KnowledgeSet(StrictModel):
    """Ce que le groupe d'une campagne sait d'un lieu (MO-9, MO-13) : ``heard`` (entendu), ``visited`` (visité) ou
    ``none`` (oublie l'état ; reste connu un lieu connu au départ ou révélé)."""
    state: Literal["heard", "visited", "none"]


class WallsUpdate(StrictModel):
    """Remplace les murs, les lumières et/ou le terrain difficile d'une carte (le Studio enregistre son dessin d'un bloc) ;
    un champ omis ne change pas."""
    expected_revision: int = Field(ge=1)
    walls: list[Wall] | None = Field(default=None, max_length=MAX_WALLS)
    lights: list[Light] | None = Field(default=None, max_length=MAX_LIGHTS)
    difficult_terrain: list[DifficultTerrain] | None = Field(default=None, max_length=MAX_TERRAIN)
    elevation_zones: list[ElevationZone] | None = Field(default=None, max_length=MAX_ELEVATION)
    wall_height: Meters | None = None


def area(c):
    """Aire (formule du lacet) d'un contour ``[x0, y0, x1, y1, …]``."""
    points = list(zip(c[::2], c[1::2]))
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]))) / 2


def check_elements(walls, lights, terrain=None, elevation=None, wall_height=None):
    """Règles qui lient plusieurs champs, avec un chemin exploitable : ids uniques (une porte se désigne par son id à la
    table), deux extrémités distinctes, état réservé aux portes, pénombre au moins égale à la lumière vive, contour de
    terrain fait de points (x, y) et d'une surface non nulle."""
    def fail(path, issue, message):
        raise DomainError("validation_error", [detail(path, issue, message)])
    if all(value is None for value in (walls, lights, terrain, elevation, wall_height)):
        fail("walls", "missing", "Send walls, lights, difficult_terrain, elevation_zones, wall_height or several of them.")
    for name, items in (("walls", walls or ()), ("lights", lights or ()), ("difficult_terrain", terrain or ()),
                        ("elevation_zones", elevation or ())):
        seen = set()
        for index, item in enumerate(items):
            if item.id in seen:
                fail(f"{name}.{index}.id", "duplicate_id", "Each wall or light id is used once on a map.")
            seen.add(item.id)
    for index, wall in enumerate(walls or ()):
        if wall.c[0] == wall.c[2] and wall.c[1] == wall.c[3]:
            fail(f"walls.{index}.c", "degenerate", "A wall needs two distinct ends.")
        if wall.kind != "door" and wall.door is not None:
            fail(f"walls.{index}.door", "not_a_door", "Only a door is open, closed or locked.")
    for index, light in enumerate(lights or ()):
        if light.dim < light.bright or light.dim == 0:
            fail(f"lights.{index}.dim", "radius", "dim is the outer radius: above 0 and at least bright.")
    for name, zones in (("difficult_terrain", terrain), ("elevation_zones", elevation)):
        for index, zone in enumerate(zones or ()):
            if len(zone.c) % 2:
                fail(f"{name}.{index}.c", "odd", "A contour is a list of x, y pairs.")
            if area(zone.c) < 1e-6:
                fail(f"{name}.{index}.c", "degenerate", "A contour needs three points that are not aligned.")


class MapFields(StrictModel):
    id: MapId
    name: Localized
    visibility: Visibility = "gm"
    world: bool = False
    level: Level | None = None  # absent : « world » pour la carte du monde, sinon « place »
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
    level: Level | None = None
    scene: dict[str, Any]
    image_base64: Base64Image
    places: list[PlaceInput] = Field(default_factory=list, max_length=MAX_PLACES)


class UvttImport(StrictModel):
    """Fichier Universal VTT (.dd2vtt, .df2vtt, .uvtt : Dungeondraft, Dungeon Alchemist) ; son image est dans le fichier,
    ou dans image_base64 quand il n'en contient pas (image_base64 l'emporte si les deux sont fournis)."""
    id: MapId
    name: Localized
    visibility: Visibility = "gm"
    world: bool = False
    level: Level | None = None
    uvtt: dict[str, Any]
    image_base64: Base64Image | None = None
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
    level: Level | None = None


class PlacesUpdate(StrictModel):
    """Place ou déplace les lieux listés, retire ceux de ``remove`` ; les autres lieux de la carte ne bougent pas."""
    expected_revision: int = Field(ge=1)
    places: list[PlaceInput] = Field(default_factory=list, max_length=MAX_PLACES)
    remove: list[LocalId] = Field(default_factory=list, max_length=MAX_PLACES)


def map_level(level, world):
    """Niveau d'une nouvelle carte : ``world: true`` est le niveau « world » (une seule carte du monde par univers)."""
    level = level or ("world" if world else "place")
    if world and level != "world":
        raise DomainError("validation_error", [detail("level", "world_level", "The world map (world: true) has level world.")])
    return level


def heard_position(value):
    """Emplacement approximatif d'un lieu entendu (MO-13) : centre de sa case de 1/HEARD_GRID de l'image."""
    return round((min(math.floor(value * HEARD_GRID), HEARD_GRID - 1) + 0.5) / HEARD_GRID, 6)


def render_image(content, *, clear=None, max_side=None):
    """Image servie : réduite (``max_side``) et/ou voilée hors des contours ``clear`` (terres inconnues, MO-2) : le détail
    y est détruit côté serveur, jamais seulement masqué par le client. Rend (contenu, type MIME)."""
    from PIL import Image, ImageDraw
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    with Image.open(io.BytesIO(content)) as image:
        kind = image.format
        image.load()
        if max_side and max(image.size) > max_side:
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        if clear is not None:
            image = image.convert("RGB")
            width, height = image.size
            mask = Image.new("L", image.size, 0)
            draw = ImageDraw.Draw(mask)
            for c in clear:
                draw.polygon([(x * width, y * height) for x, y in zip(c[::2], c[1::2])], fill=255)
            small = image.resize((max(1, width // 128), max(1, height // 128)), Image.Resampling.BOX)
            fog = Image.blend(small.resize(image.size, Image.Resampling.BILINEAR), Image.new("RGB", image.size, FOG), 0.75)
            image = Image.composite(image, fog, mask)
        elif kind == "JPEG" and image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        out = io.BytesIO()
        image.save(out, format=kind, **{"PNG": {}, "JPEG": {"quality": 85}, "WEBP": {"quality": 85}}[kind])
    return out.getvalue(), FORMATS[kind]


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
            "offset": (pad_x, pad_y),
            "grid": {"size": size, "type": grid_type if isinstance(grid_type, int) else None,
                     "distance": distance if isinstance(distance, (int, float)) and not isinstance(distance, bool) else None,
                     "units": units[:20] if isinstance(units, str) else None},
            "background": source[:300] if isinstance(source, str) else None, "notes": notes}


# ---- Murs et lumières importés (MV-1) : import tolérant, chaque élément écarté est rapporté avec sa raison ----

class ImportReport:
    def __init__(self):
        self.walls, self.lights, self.ignored, self.total = [], [], [], 0

    def skip(self, element, index, reason):
        self.total += 1
        if len(self.ignored) < MAX_IGNORED:
            self.ignored.append({"element": element, "index": index, "reason": reason})

    def wall(self, element, index, c, kind="wall", **values):
        if c is None or isinstance(c, str):
            return self.skip(element, index, c or "unreadable")
        if len(self.walls) >= MAX_WALLS:
            return self.skip(element, index, "limit")
        self.walls.append(Wall(id=f"w-{len(self.walls) + 1}", kind=kind, c=c, **values).model_dump(mode="json"))

    def light(self, element, index, x, y, bright, dim, color, on):
        if len(self.lights) >= MAX_LIGHTS:
            return self.skip(element, index, "limit")
        bright, dim = round(min(bright, 1000), 1), round(min(max(dim, bright), 1000), 1)
        if dim <= 0:
            return self.skip(element, index, "no_radius")
        self.lights.append(Light(id=f"l-{len(self.lights) + 1}", x=x, y=y, bright=bright, dim=dim, color=color,
                                 on=on).model_dump(mode="json"))

    def result(self, **extra):
        kinds = [wall["kind"] for wall in self.walls]
        return {"walls": self.walls, "lights": self.lights, **extra, "report": {
            "walls": kinds.count("wall"), "doors": kinds.count("door"), "windows": kinds.count("window"),
            "lights": len(self.lights), "ignored": self.ignored, "ignored_total": self.total}}


def finite(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def fraction(value, origin, size):
    """Coordonnée ramenée en fraction de l'image ; ``None`` hors de l'image (1 % de tolérance, puis bornée)."""
    value = (value - origin) / size
    return round(min(1.0, max(0.0, value)), 6) if -0.01 <= value <= 1.01 else None


def segment(points, origin, size):
    """Quatre nombres (x0, y0, x1, y1) → segment en fractions, ou la raison de l'écarter."""
    if not isinstance(points, (list, tuple)) or len(points) != 4 or not all(finite(value) for value in points):
        return "unreadable"
    c = [fraction(value, origin[index % 2], size[index % 2]) for index, value in enumerate(points)]
    if None in c:
        return "outside"
    return "degenerate" if c[:2] == c[2:] else c


def color(value):
    if finite(value) and 0 <= value <= 0xFFFFFF:
        return "#%06x" % int(value)
    if isinstance(value, str) and re.fullmatch(r"#?([0-9a-fA-F]{2})?[0-9a-fA-F]{6}", value):
        return "#" + value[-6:].lower()
    return None


def bounded_list(value, path):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_RAW:
        raise invalid(path, "list", f"Expected a list of at most {MAX_RAW} elements.")
    return value


def foundry_walls(scene):
    """Murs, portes et lumières d'une scène Foundry VTT (v9 à v13).

    Mur : ``move`` (0 : ne bloque pas le passage), ``sight`` (0 aucun, 10 limité, 20 normal, 30/40 selon la distance ;
    ``sense`` 0/1/2 avant la v10), ``door`` (0 aucune, 1 porte, 2 porte secrète), ``ds`` (0 fermée, 1 ouverte, 2
    verrouillée), ``dir`` (0 : dans les deux sens). Exclus de la v1 et rapportés : murs limités (terrain), murs qui ne
    bloquent que la vue, murs selon la distance et murs à sens unique. Lumière : rayons en unités de la scène, ramenés en
    pieds par la taille d'une case ; ``hidden`` = éteinte ; une lumière négative (ténèbres) est écartée."""
    geometry = foundry_scene({**scene, "notes": []})
    origin, size = geometry["offset"], (geometry["width"], geometry["height"])
    distance = geometry["grid"]["distance"]
    feet = FEET_PER_CELL / distance if distance and distance > 0 else 1
    report = ImportReport()
    for index, wall in enumerate(bounded_list(scene.get("walls"), "scene.walls")):
        if not isinstance(wall, dict):
            report.skip("wall", index, "unreadable")
            continue
        c = segment(wall.get("c"), origin, size)
        door, state = wall.get("door", 0), wall.get("ds", 0)
        if "sight" in wall:
            sight = wall["sight"]
        else:
            sight = {0: 0, 1: 20, 2: 10}.get(wall.get("sense", 1), 20)
        move = wall.get("move", 20)
        if wall.get("dir", 0) not in (0, None):
            c = "one_way"
        elif door in (1, 2):
            if not isinstance(c, str):
                report.wall("wall", index, c, "door", door={0: "closed", 1: "open", 2: "locked"}.get(state, "closed"),
                            secret=door == 2)
                continue
        elif not move:
            c = "sight_only" if sight else "no_block"
        elif sight in (30, 40):
            c = "proximity"
        elif sight == 10:
            c = "terrain"
        if isinstance(c, str):
            report.skip("wall", index, c)
        else:
            report.wall("wall", index, c, "window" if not sight else "wall")
    for index, light in enumerate(bounded_list(scene.get("lights"), "scene.lights")):
        config = light.get("config") if isinstance(light, dict) and isinstance(light.get("config"), dict) else light
        if not isinstance(light, dict) or not finite(light.get("x")) or not finite(light.get("y")) or not all(
                finite(config.get(key, 0)) for key in ("bright", "dim")):
            report.skip("light", index, "unreadable")
            continue
        luminosity = config.get("luminosity", 0)
        if config.get("negative") is True or finite(luminosity) and luminosity < 0:  # v9 : luminosité négative
            report.skip("light", index, "darkness")
            continue
        x, y = (light["x"] - origin[0]) / size[0], (light["y"] - origin[1]) / size[1]
        if not (0 <= x <= 1 and 0 <= y <= 1):
            report.skip("light", index, "outside")
            continue
        report.light("light", index, round(x, 6), round(y, 6), max(0, config.get("bright", 0)) * feet,
                     max(0, config.get("dim", 0)) * feet, color(config.get("color", light.get("tintColor"))),
                     not light.get("hidden", False))
    return report.result()


def uvtt_point(point):
    if isinstance(point, dict) and finite(point.get("x")) and finite(point.get("y")):
        return point["x"], point["y"]
    return None


def uvtt_walls(data):
    """Murs, portes et lumières d'un fichier Universal VTT (format 0.2 à 1.0) ; coordonnées en cases depuis
    ``resolution.map_origin``. ``line_of_sight`` et ``objects_line_of_sight`` : lignes brisées de murs ; ``portals`` :
    portes (``closed``) ; lumières : ``range`` en cases, pénombre sur toute la portée et lumière vive sur la moitié,
    couleur ARGB. Le format ne distingue pas les fenêtres : elles se dessinent ensuite dans le Studio."""
    resolution = data.get("resolution")
    if not isinstance(resolution, dict):
        raise invalid("uvtt.resolution", "missing", "A Universal VTT file has a resolution object (map_size, map_origin).")
    size = resolution.get("map_size") if isinstance(resolution.get("map_size"), dict) else {}
    start = resolution.get("map_origin") if isinstance(resolution.get("map_origin"), dict) else {}
    for key in ("x", "y"):
        if not finite(size.get(key)) or size[key] <= 0:
            raise invalid(f"uvtt.resolution.map_size.{key}", "number", "Expected the map size in grid cells (> 0).")
        if not finite(start.get(key, 0)):
            raise invalid(f"uvtt.resolution.map_origin.{key}", "number", "Expected the map origin in grid cells.")
    origin, cells = (start.get("x", 0), start.get("y", 0)), (size["x"], size["y"])
    report = ImportReport()
    lines = [("uvtt.line_of_sight", bounded_list(data.get("line_of_sight"), "uvtt.line_of_sight")),
             ("uvtt.objects_line_of_sight", bounded_list(data.get("objects_line_of_sight"), "uvtt.objects_line_of_sight"))]
    if sum(len(line) if isinstance(line, list) else 1 for _, rows in lines for line in rows) > MAX_RAW:
        raise invalid("uvtt.line_of_sight", "list", f"Expected at most {MAX_RAW} points.")
    for element, rows in zip(("wall", "object_wall"), (rows for _, rows in lines)):
        for index, line in enumerate(rows):
            points = [uvtt_point(point) for point in line] if isinstance(line, list) else [None]
            if None in points or len(points) < 2:
                report.skip(element, index, "unreadable")
                continue
            for first, second in zip(points, points[1:]):
                report.wall(element, index, segment([*first, *second], origin, cells))
    for index, portal in enumerate(bounded_list(data.get("portals"), "uvtt.portals")):
        bounds = portal.get("bounds") if isinstance(portal, dict) else None
        points = [uvtt_point(point) for point in bounds] if isinstance(bounds, list) else []
        if len(points) != 2 or None in points:
            report.skip("portal", index, "unreadable")
            continue
        report.wall("portal", index, segment([*points[0], *points[1]], origin, cells), "door",
                    door="closed" if portal.get("closed", True) else "open")
    for index, light in enumerate(bounded_list(data.get("lights"), "uvtt.lights")):
        position = uvtt_point(light.get("position")) if isinstance(light, dict) else None
        if position is None or not finite(light.get("range")):
            report.skip("light", index, "unreadable")
            continue
        x, y = (position[0] - origin[0]) / cells[0], (position[1] - origin[1]) / cells[1]
        if not (0 <= x <= 1 and 0 <= y <= 1):
            report.skip("light", index, "outside")
            continue
        dim = max(0, light["range"]) * FEET_PER_CELL
        report.light("light", index, round(x, 6), round(y, 6), dim / 2, dim, color(light.get("color")), True)
    per_grid = resolution.get("pixels_per_grid")
    return report.result(cells=cells, grid={"pixels_per_grid": per_grid if finite(per_grid) else None, "cells": list(cells)})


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


# Images réduites ou voilées déjà calculées (les plus anciennes sortent d'abord), 64 Mio au plus ; deux calculs à la fois
# au plus (une image de 40 Mpx occupe plusieurs centaines de Mio pendant le calcul).
_RENDERED: dict[tuple, tuple[bytes, str, str]] = {}
_RENDERED_LOCK = threading.Lock()
_RENDERING = threading.BoundedSemaphore(2)
RENDERED_BYTES = 64 * 1024 * 1024
PLAYER_MAX_SIDE = 2048  # image voilée d'un joueur : côté le plus long borné même sans ``size``


def iso(value):
    from .house_rules import iso as house_iso
    return house_iso(value)


class MapsMixin:
    """Méthodes de l'AccessService pour les cartes (mêmes contrôles d'acteur et de contexte que les entités)."""

    def _maps_ready(self, session):
        if current_version_in_session(session) < 23:  # murs : migration 15 ; terrain : 19 ; altitude : 20 ; niveaux, zones : 23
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

    # ---- Carte du monde (lot 0) : liens entre cartes et connaissance du groupe ----

    @staticmethod
    def _links(session, universe_id):
        """Zones de toutes les cartes de l'univers qui ouvrent une autre carte : {carte ouverte: (carte, zone)}. Lit les
        seules colonnes utiles (jamais les images)."""
        links = {}
        for map_id, level, areas in session.exec(select(UniverseMap.id, UniverseMap.level, UniverseMap.areas)
                                                 .where(UniverseMap.universe_id == universe_id)):
            for area in areas or ():
                if area.get("map_id"):
                    links[area["map_id"]] = (map_id, area)
        return links

    @staticmethod
    def _knowledge(session, universe_id, campaign_ref):
        if campaign_ref is None:
            return {}
        return {row.location_id: row.state for row in session.exec(select(PlaceKnowledge).where(
            PlaceKnowledge.universe_id == universe_id, PlaceKnowledge.campaign_ref == campaign_ref))}

    def _place_state(self, session, source, campaign_ref, location_id, known, knowledge):
        """État d'un lieu pour le groupe d'une campagne : ``visited``, ``known`` (connu au départ ou révélé), ``heard`` ou
        ``secret`` ; rend aussi les révélations (None sans révélation) et le lieu. Comme pour les révélations, un lieu
        réservé au MJ (visibilité « gm ») reste secret quoi qu'en disent la carte et la campagne."""
        location = session.get(Entity, {"id": location_id, "universe_id": source})
        if location is None or location.visibility != "players":
            return "secret", None, None
        revealed = self._revealed(session, source, campaign_ref, location) if campaign_ref else None
        state = knowledge.get(location_id)
        if state == "visited":
            return "visited", revealed, location
        if known or revealed is not None:
            return "known", revealed, location
        return ("heard" if state == "heard" else "secret"), revealed, location

    def _area_state(self, session, source, campaign_ref, area, knowledge):
        """Une zone est connue au départ, ou suit l'état du lieu qu'elle représente."""
        if area.get("known"):
            return "known"
        if not area.get("location_id"):
            return "secret"
        return self._place_state(session, source, campaign_ref, area["location_id"], False, knowledge)[0]

    def _player_visible(self, session, card_id, visibility, universe_id, source, campaign_ref, knowledge, links):
        """Un joueur voit une carte ``visibility: players`` dont la zone qui l'ouvre (s'il y en a une) lui est connue, sur
        une carte qu'il voit (MO-3, MO-12)."""
        if visibility != "players":
            return False
        if card_id not in links:
            return True
        parent_id, area = links[card_id]
        parent = session.exec(select(UniverseMap.visibility).where(UniverseMap.universe_id == universe_id,
                                                                   UniverseMap.id == parent_id)).first()
        return (self._area_state(session, source, campaign_ref, area, knowledge) in ("known", "visited")
                and self._player_visible(session, parent_id, parent, universe_id, source, campaign_ref, knowledge, links))

    def _map_view(self, session, card, mode, campaign_ref, lang, links=None):
        """Vue d'une carte : complète pour le créateur et le MJ (avec l'état de chaque lieu et zone dans la campagne
        demandée), projection joueur sinon (``None`` si le joueur ne voit pas la carte)."""
        links = self._links(session, card.universe_id) if links is None else links
        places = session.exec(select(MapPlace).where(MapPlace.universe_id == card.universe_id, MapPlace.map_id == card.id)
                              .order_by(MapPlace.location_id)).all()
        # La carte vit dans l'univers de base ; un joueur voit ses lieux tels que la version de sa campagne les montre
        # (visibilité et révélations de la version), comme pour les entités.
        source = self._route(card.universe_id, campaign_ref) if campaign_ref else card.universe_id
        knowledge = self._knowledge(session, card.universe_id, campaign_ref)
        if mode != "full" and not self._player_visible(session, card.id, card.visibility, card.universe_id, source,
                                                       campaign_ref, knowledge, links):
            return None
        slug = card.universe_id.split("/", 1)[1], card.id.split("/", 1)[1]
        parent = links.get(card.id)
        view = {"id": card.id, "universe_id": card.universe_id, "name": card.name, "source": card.source,
                "visibility": card.visibility, "world": card.world, "level": card.level, "mime": card.mime,
                "width": card.width, "height": card.height, "sha256": card.sha256, "revision": card.revision,
                "way": card.way, "version": card.version,
                "image_url": "/api/v1/universes/%s/maps/%s/image" % slug,
                "parent": {"map_id": parent[0], "area_id": parent[1]["id"]} if parent else None,
                "created_at": iso(card.created_at), "updated_at": iso(card.updated_at)}
        if mode == "full":
            view["places"] = []
            for place in places:
                location = session.get(Entity, {"id": place.location_id, "universe_id": card.universe_id})
                item = {"location_id": place.location_id, "x": place.x, "y": place.y, "known": place.known,
                        "name": location.name}
                if campaign_ref:
                    item["state"] = self._place_state(session, source, campaign_ref, place.location_id, place.known,
                                                      knowledge)[0]
                view["places"].append(item)
            view["origin"] = card.origin  # prompt, fichier, notes non placées, rapport d'import : vue créateur/MJ seulement
            # Zones telles qu'enregistrées (noms en/fr, pour l'édition d'un bloc), avec leur état dans la campagne demandée.
            areas = [{**area, **({"state": self._area_state(session, source, campaign_ref, area, knowledge)}
                                 if campaign_ref else {})} for area in card.areas]
            # Murs, lumières (secrets et difficultés compris) et terrain difficile : jamais à un joueur ; la table lui envoie
            # ce qu'il voit.
            return {**self._localize(view, lang), "areas": areas, "walls": card.walls, "lights": card.lights,
                    "difficult_terrain": card.difficult_terrain, "elevation_zones": card.elevation_zones,
                    "wall_height": card.wall_height, "author": card.author, "scene3d": self._scene3d_view(card, True),
                    "lang": lang}
        # Projection joueur : un lieu secret ou une terre inconnue n'apparaît pas du tout (ni nom, ni position, ni lien).
        view["places"] = []
        for place in places:
            state, revealed, location = self._place_state(session, source, campaign_ref, place.location_id, place.known,
                                                          knowledge)
            if state == "secret":
                continue
            name = self._fields(session, location, revealed, campaign_ref).get("name") if revealed is not None else None
            if name is None and (place.known or state in ("heard", "visited")) and self._visible_path(location, "name"):
                name = location.name  # connu au départ, entendu ou visité : le groupe en connaît le nom (si montrable)
            item = {"location_id": place.location_id, "x": place.x, "y": place.y, "name": name, "state": state}
            if state == "heard":
                item.update(x=heard_position(place.x), y=heard_position(place.y), approximate=True)
            view["places"].append(item)
        view["areas"] = []
        for area in card.areas:
            state = self._area_state(session, source, campaign_ref, area, knowledge)
            if state == "secret":
                continue
            name = area.get("name")
            if name is None and area.get("location_id"):
                location = session.get(Entity, {"id": area["location_id"], "universe_id": source})
                name = location.name if location is not None and location.visibility == "players" and \
                    self._visible_path(location, "name") else None
            if state == "heard":  # terre entendue : nom et emplacement approximatif, jamais son contour exact (MO-13)
                xs, ys = area["c"][::2], area["c"][1::2]
                item = {"id": area["id"], "x": heard_position(sum(xs) / len(xs)), "y": heard_position(sum(ys) / len(ys)),
                        "approximate": True, "name": name, "state": state}
            else:
                item = {"id": area["id"], "c": area["c"], "name": name, "state": state}
            child = area.get("map_id")
            if child and state in ("known", "visited"):
                target = session.get(UniverseMap, {"id": child, "universe_id": card.universe_id})
                target = None if target is None else self._pinned_card(
                    session, target, self._pins(session, card.universe_id, campaign_ref))
                if target is not None and target.visibility == "players":
                    item["map_id"] = child
            view["areas"].append(item)
        # Carte 3D : grille et nom des ambiances seulement (aucun fichier, aucun calque, ni scène ni rapport).
        return {**self._localize(view, lang), "scene3d": self._scene3d_view(card, False), "lang": lang}

    @staticmethod
    def _map_state(session, card, *, image=False):
        """Contenu d'une carte pour l'avant / après et l'annulation (l'image seulement pour rétablir une suppression)."""
        places = session.exec(select(MapPlace).where(MapPlace.universe_id == card.universe_id, MapPlace.map_id == card.id)
                              .order_by(MapPlace.location_id)).all()
        state = {"id": card.id, "universe_id": card.universe_id, "name": card.name, "source": card.source,
                 "visibility": card.visibility, "world": card.world, "level": card.level, "areas": card.areas,
                 "mime": card.mime, "width": card.width,
                 "height": card.height, "sha256": card.sha256, "origin": card.origin, "revision": card.revision,
                 "places": [{"location_id": place.location_id, "x": place.x, "y": place.y, "known": place.known}
                            for place in places],
                 "walls": card.walls, "lights": card.lights, "difficult_terrain": card.difficult_terrain,
                 "elevation_zones": card.elevation_zones, "wall_height": card.wall_height,
                 "way": card.way, "version": card.version, "author": card.author, "scene3d": card.scene3d}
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
            current.level = before.get("level", "world" if before["world"] else "place")
            current.areas = self._valid_links(session, current, before.get("areas", []))
            current.origin, current.revision, current.updated_at = before["origin"], current.revision + 1, utc_now()
            current.walls, current.lights = before.get("walls", []), before.get("lights", [])
            current.difficult_terrain = before.get("difficult_terrain", [])
            current.elevation_zones, current.wall_height = (before.get("elevation_zones", []),
                                                            before.get("wall_height", DEFAULT_WALL_HEIGHT))
            if "image_base64" in before:  # paquet 3D annulé : la version d'avant revient, avec son image (2D comprise)
                current.source, current.mime, current.width, current.height = (before["source"], before["mime"],
                                                                              before["width"], before["height"])
                current.sha256, current.image = before["sha256"], base64.b64decode(before["image_base64"])
                current.way, current.version = before.get("way", "2d"), before.get("version", 1)
                current.author, current.scene3d = before.get("author"), before.get("scene3d")
                session.exec(delete(MapFile).where(MapFile.universe_id == current.universe_id,
                                                   MapFile.map_id == current.id, MapFile.version > current.version))
        else:
            if current is not None:
                raise changed
            reserved = self.repository._reserved(session, universe_id, entry.resource_id)
            if reserved is None or not reserved.deleted:
                raise DomainError("conflict")
            reserved.deleted = False
            current = UniverseMap(**{key: before[key] for key in ("id", "universe_id", "name", "source", "visibility", "world",
                                                                    "mime", "width", "height", "sha256", "origin")},
                                  level=before.get("level", "world" if before["world"] else "place"),
                                  image=base64.b64decode(before["image_base64"]), revision=before["revision"] + 1,
                                  walls=before.get("walls", []), lights=before.get("lights", []),
                                  difficult_terrain=before.get("difficult_terrain", []),
                                  elevation_zones=before.get("elevation_zones", []),
                                  wall_height=before.get("wall_height", DEFAULT_WALL_HEIGHT),
                                  way=before.get("way", "2d"), version=before.get("version", 1),
                                  author=before.get("author"), scene3d=before.get("scene3d"))
            current.areas = self._valid_links(session, current, before.get("areas", []))
        session.add(current)
        session.flush()
        try:
            self._check_level(session, current)  # la carte parente a pu changer depuis : on n'inverse jamais l'ordre
        except DomainError:
            raise changed from None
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
            if place.known is not None:
                row.known = place.known
            session.add(row)
        session.flush()

    def _world(self, session, card):
        """Une seule carte du monde par univers : l'ancienne devient une carte de région, sauf si ses zones ouvrent déjà
        d'autres cartes (on ne casse pas l'enchaînement monde → région → lieu sans le dire)."""
        if not card.world:
            return
        for other in session.exec(select(UniverseMap).where(UniverseMap.universe_id == card.universe_id,
                                                            UniverseMap.id != card.id, UniverseMap.world == True)):  # noqa: E712
            if any(area.get("map_id") for area in other.areas):
                raise DomainError("conflict", [detail("world", "world_map_linked", f"The world map {other.id} has areas "
                    "that open other maps; remove those links (or make this map the world map by editing it) first.")])
            other.world, other.level, other.revision, other.updated_at = False, "region", other.revision + 1, utc_now()
            session.add(other)

    def _check_level(self, session, card):
        """Monde → région → lieu : une zone n'ouvre qu'une carte de rang supérieur à la sienne."""
        links = self._links(session, card.universe_id)
        levels = dict(session.exec(select(UniverseMap.id, UniverseMap.level).where(UniverseMap.universe_id == card.universe_id)).all())
        levels[card.id] = card.level
        parent = links.get(card.id)
        children = [area["map_id"] for area in card.areas if area.get("map_id")]
        if (parent and RANK[levels[parent[0]]] >= RANK[card.level]
                or any(RANK[levels[child]] <= RANK[card.level] for child in children if child in levels)):
            raise DomainError("validation_error", [detail("level", "level_order", "A map area opens a more detailed map: "
                "world → region → place. Change the levels or the links first.")])

    def _check_areas(self, session, card, areas):
        """Zones d'une carte : ids uniques, contours non plats, lieux existants, cartes ouvertes existantes, plus détaillées
        et ouvertes par une seule zone de l'univers."""
        def fail(path, code, issue, message):
            raise DomainError(code, [detail(path, issue, message)])
        links = {child: owner for child, owner in self._links(session, card.universe_id).items() if owner[0] != card.id}
        levels = dict(session.exec(select(UniverseMap.id, UniverseMap.level).where(UniverseMap.universe_id == card.universe_id)).all())
        seen, opened = set(), set()
        for index, zone in enumerate(areas):
            if zone.id in seen:
                fail(f"areas.{index}.id", "validation_error", "duplicate_id", "Each area id is used once on a map.")
            seen.add(zone.id)
            if len(zone.c) % 2:
                fail(f"areas.{index}.c", "validation_error", "odd", "A contour is a list of x, y pairs.")
            if area(zone.c) < 1e-6:
                fail(f"areas.{index}.c", "validation_error", "degenerate", "A contour needs three points that are not aligned.")
            if zone.location_id is not None:
                location = session.get(Entity, {"id": zone.location_id, "universe_id": card.universe_id})
                if location is None or location.type != "location":
                    fail(f"areas.{index}.location_id", "not_found", "unknown_location",
                         "Name an existing location (location/...) of this universe, or leave location_id empty.")
            if zone.map_id is not None:
                if zone.map_id not in levels or zone.map_id == card.id:
                    fail(f"areas.{index}.map_id", "not_found", "unknown_map", "Open another existing map of this universe.")
                if RANK[levels[zone.map_id]] <= RANK[card.level]:
                    fail(f"areas.{index}.map_id", "validation_error", "level_order", "An area opens a more detailed map: "
                         "world → region → place.")
                if zone.map_id in opened or zone.map_id in links:
                    fail(f"areas.{index}.map_id", "conflict", "already_linked",
                         "This map is already opened by another area; a map has one parent area.")
                opened.add(zone.map_id)

    def _valid_links(self, session, card, areas):
        """Zones rétablies par une annulation : un lien vers une carte disparue, déjà ouverte ailleurs ou moins détaillée,
        ou vers un lieu supprimé, est retiré (la zone reste)."""
        links = {child: owner for child, owner in self._links(session, card.universe_id).items() if owner[0] != card.id}
        levels = dict(session.exec(select(UniverseMap.id, UniverseMap.level).where(UniverseMap.universe_id == card.universe_id)).all())
        result = []
        for area in areas:
            area = dict(area)
            child = area.get("map_id")
            if child and (child not in levels or child in links or RANK[levels[child]] <= RANK[card.level]):
                area["map_id"] = None
            if area.get("map_id"):
                links[child] = (card.id, area)
            if area.get("location_id") and session.get(Entity, {"id": area["location_id"], "universe_id": card.universe_id}) is None:
                area["location_id"] = None
            result.append(area)
        return result

    def _store_map(self, session, universe_id, value, *, source, content, mime, width, height, origin, places, walls=(),
                   lights=(), author=None):
        level = map_level(value.level, value.world)
        self.repository._reserve(session, universe_id, value.id)
        card = UniverseMap(id=value.id, universe_id=universe_id, name=value.name.model_dump(), source=source,
                           visibility=value.visibility, world=level == "world", level=level, mime=mime, width=width,
                           height=height,
                           sha256=hashlib.sha256(content).hexdigest(), image=content, origin=origin, walls=list(walls),
                           lights=list(lights), author=author)
        session.add(card)
        session.flush()
        self._pin_new_map(session, card)
        self._world(session, card)
        self._apply_places(session, card, places)
        self.repository._journal(session, universe_id, card, "create")
        self.repository._authored(session, universe_id, value.id)
        return card

    # ---- Lecture ----

    def _map_mode(self, session, actor, universe_id, campaign_ref, projection):
        """Mode de lecture ; ``projection="players"`` donne au MJ (et à la table, pour la télé) la vue exacte des joueurs
        de sa campagne."""
        _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
        self._maps_ready(session)
        if projection not in (None, "players") or projection and campaign_ref is None:
            raise DomainError("validation_error", [detail("projection", "projection", "projection=players needs a campaign.")])
        return "player" if projection else mode

    def list_maps(self, actor, universe_id, *, campaign_ref=None, lang="en", limit=50, offset=0, projection=None):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            mode = self._map_mode(session, actor, universe_id, campaign_ref, projection)
            links = self._links(session, universe_id)
            pins = self._pins(session, universe_id, campaign_ref)
            cards = session.exec(select(UniverseMap).where(UniverseMap.universe_id == universe_id).order_by(UniverseMap.id))
            seen = (self._pinned_card(session, card, pins) for card in cards)
            values = [view for shown in seen if shown is not None
                      and (view := self._map_view(session, shown, mode, campaign_ref, lang, links)) is not None]
            return self._page(values, limit, offset, lang)

    def get_map(self, actor, universe_id, map_id, *, campaign_ref=None, lang="en", projection=None):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            mode = self._map_mode(session, actor, universe_id, campaign_ref, projection)
            card = self._pinned_card(session, self._map(session, universe_id, map_id), self._pins(session, universe_id, campaign_ref))
            view = None if card is None else self._map_view(session, card, mode, campaign_ref, lang)
            if view is None:
                raise DomainError("not_found")
            return view

    def map_image(self, actor, universe_id, map_id, *, campaign_ref=None, projection=None, size=None):
        """Image d'une carte, éventuellement réduite (``size`` : côté le plus long, 512, 1024 ou 2048 px). Un joueur reçoit
        l'image voilée hors des terres qu'il connaît quand la carte a des zones (MO-2) ; celle d'une carte de combat ou d'une
        carte 3D sans zone, jamais : seule la table, qui tient son brouillard, la lui sert (YVE-563, YVE-564). Rend (contenu, type, empreinte)."""
        self._actor(actor, "read")
        if size is not None and size not in IMAGE_SIZES:
            raise DomainError("validation_error", [detail("size", "size", "size is 512, 1024 or 2048.")])
        with self.repository.transaction() as session:
            mode = self._map_mode(session, actor, universe_id, campaign_ref, projection)
            card = self._pinned_card(session, self._map(session, universe_id, map_id), self._pins(session, universe_id, campaign_ref))
            if card is None:
                raise DomainError("not_found")
            clear = None
            if mode != "full":
                view = self._map_view(session, card, mode, campaign_ref, "en")
                if view is None or not player_image(card):
                    raise DomainError("not_found")
                if card.areas:
                    clear = [area["c"] for area in view["areas"] if area["state"] in ("known", "visited")]
            image, mime, sha = card.image, card.mime, card.sha256
        if clear is None and size is None:
            return image, mime, sha
        if clear is not None:
            size = min(size or PLAYER_MAX_SIDE, PLAYER_MAX_SIDE)
        key = (sha, size, None if clear is None else tuple(tuple(c) for c in clear))
        with _RENDERED_LOCK:
            cached = _RENDERED.get(key)
        if cached is None:
            with _RENDERING:
                with _RENDERED_LOCK:
                    cached = _RENDERED.get(key)  # calculée pendant l'attente
                if cached is None:
                    content, kind = render_image(image, clear=clear, max_side=size)
                    cached = (content, kind, hashlib.sha256(content).hexdigest())
                    with _RENDERED_LOCK:
                        _RENDERED[key] = cached
                        while sum(len(value[0]) for value in _RENDERED.values()) > RENDERED_BYTES and len(_RENDERED) > 1:
                            _RENDERED.pop(next(iter(_RENDERED)))
        return cached

    # ---- Écriture ----

    def import_map(self, actor, universe_id, value: MapImport, *, campaign_ref=None, lang="en"):
        self._actor(actor, "write")
        content, mime, width, height = normalize_image(decode_base64(value.image_base64))
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._store_map(session, universe_id, value, source="png", content=content, mime=mime, width=width,
                                   height=height, origin={"filename": value.filename}, places=value.places, author=actor.sub)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def import_foundry_scene(self, actor, universe_id, value: FoundryImport, *, campaign_ref=None, lang="en"):
        self._actor(actor, "write")
        scene = foundry_scene(value.scene)
        elements = foundry_walls(value.scene)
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
                      "notes": len(scene["notes"]), "unplaced_notes": unplaced, "import_report": elements["report"]}
            fields = MapFields(id=value.id, name=name, visibility=value.visibility, world=value.world, level=value.level)
            card = self._store_map(session, universe_id, fields, source="foundry", content=content, mime=mime,
                                   width=width, height=height, origin=origin, places=places, walls=elements["walls"],
                                   lights=elements["lights"], author=actor.sub)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def import_uvtt(self, actor, universe_id, value: UvttImport, *, campaign_ref=None, lang="en"):
        """Carte Universal VTT (Dungeondraft, Dungeon Alchemist) : image, murs, portes et lumières d'un seul fichier."""
        self._actor(actor, "write")
        elements = uvtt_walls(value.uvtt)
        image, path = (value.image_base64, "image_base64") if value.image_base64 else (value.uvtt.get("image"), "uvtt.image")
        if not isinstance(image, str) or not image:
            raise invalid("image_base64", "missing", "This file has no image: send the map image in image_base64.")
        content, mime, width, height = normalize_image(decode_base64(image, path), path)
        cells = elements["cells"]
        if abs(width / height - cells[0] / cells[1]) > 0.02:
            raise invalid(path, "aspect_ratio", "The image does not have the proportions of the Universal VTT map "
                          f"({cells[0]}x{cells[1]} cells).")
        fmt = value.uvtt.get("format")
        origin = {"tool": "universal-vtt", "format": fmt if finite(fmt) else None, "grid": elements["grid"],
                  "import_report": elements["report"]}
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            fields = MapFields(id=value.id, name=value.name, visibility=value.visibility, world=value.world,
                               level=value.level)
            card = self._store_map(session, universe_id, fields, source="uvtt", content=content, mime=mime, width=width,
                                   height=height, origin=origin, places=value.places, walls=elements["walls"],
                                   lights=elements["lights"], author=actor.sub)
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
        level = map_level(value.level, value.world)
        generated = self.media.generate_map(actor.sub, universe_id, value.prompt, width=value.width, height=value.height,
                                            lang=value.lang, style_id=MAP_STYLES[level])
        content, mime, width, height = normalize_image(generated["content"], "generated")
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            origin = {"prompt": value.prompt, "asset_ref": generated["asset_ref"], "job_ref": generated["job_ref"],
                      "provider": generated.get("provider"), "model": generated.get("model")}
            card = self._store_map(session, universe_id, value, source="generated", content=content, mime=mime,
                                   width=width, height=height, origin=origin, places=value.places, author=actor.sub)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def detect_map_walls(self, actor, universe_id, map_id, *, campaign_ref=None):
        """Murs et portes proposés par l'IA sur l'image de la carte (CDC Murs, lot 2, MV-2). Rien n'est enregistré : le
        Studio montre la proposition, le créateur la corrige puis l'enregistre avec ``set_map_walls``."""
        self._actor(actor, "write")
        if actor.token_use != "user":
            raise DomainError("forbidden")  # rpg-media vérifie le membre pour qui le codex demande la détection
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            image = self._map(session, universe_id, map_id).image
        proposal = self.media.detect_walls(actor.sub, universe_id, image)  # jamais sous verrou : peut durer
        try:
            walls = [Wall.model_validate(wall) for wall in proposal["walls"]][:MAX_WALLS]
            check_elements(walls, None)
            walls = [wall.model_dump(mode="json") for wall in walls]
            detected = {key: int(proposal["detected"][key]) for key in ("walls", "doors")}
        except Exception:
            raise DomainError("service_unavailable") from None
        return {"map_id": map_id, "walls": walls, "detected": detected,
                "provider": proposal.get("provider"), "model": proposal.get("model")}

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

    def set_map_walls(self, actor, universe_id, map_id, update: WallsUpdate, *, campaign_ref=None, lang="en"):
        """Murs, portes, fenêtres, lumières et terrain difficile d'une carte (dessin du Studio, IA du créateur), remplacés
        d'un bloc."""
        self._actor(actor, "write")
        check_elements(update.walls, update.lights, update.difficult_terrain, update.elevation_zones, update.wall_height)
        return self._with_pending(*self._guard(actor, "map", universe_id, map_id, campaign_ref, "update",
            lambda: self._set_map_walls(actor, universe_id, map_id, update, campaign_ref, lang),
            update.model_dump(mode="json", exclude_unset=True, exclude={"expected_revision"})))

    def set_map_areas(self, actor, universe_id, map_id, update: AreasUpdate, *, campaign_ref=None, lang="en"):
        """Zones d'une carte (terres, régions, carte qu'elles ouvrent, connues au départ), remplacées d'un bloc."""
        self._actor(actor, "write")
        return self._with_pending(*self._guard(actor, "map", universe_id, map_id, campaign_ref, "update",
            lambda: self._set_map_areas(actor, universe_id, map_id, update, campaign_ref, lang),
            update.model_dump(mode="json", exclude={"expected_revision"})))

    def set_place_knowledge(self, actor, universe_id, location_id, value: KnowledgeSet, *, campaign_ref):
        """Le MJ de la campagne note qu'un lieu est entendu ou visité par le groupe (MO-9, MO-13) ; ``none`` l'oublie."""
        self._actor(actor, "reveal")
        self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            if mode != "full" or actor.campaigns.get(campaign_ref) != "gm" or self._version_of(session, universe_id):
                raise DomainError("forbidden")
            if actor.token_use == "service":  # une délégation de lecture ne dévoile rien : il faut « reveal »
                grant = session.get(UniverseServiceGrant, (universe_id, actor.sub, campaign_ref))
                if grant is None or "reveal" not in grant.operations:
                    raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            self._maps_ready(session)
            location = session.get(Entity, {"id": location_id, "universe_id": universe_id}) \
                if isinstance(location_id, str) else None
            if location is None or location.type != "location":
                raise DomainError("not_found")
            if location.visibility != "players":  # plafond de visibilité, comme pour une révélation
                raise DomainError("validation_error", [detail("location_id", "gm_only",
                    "This location is visible to the GM only; set its visibility to players first.")])
            row = session.get(PlaceKnowledge, (campaign_ref, universe_id, location_id))
            if value.state == "none":
                if row is not None:
                    session.delete(row)
            else:
                row = row or PlaceKnowledge(campaign_ref=campaign_ref, universe_id=universe_id, location_id=location_id,
                                            state=value.state, updated_by=actor.sub)
                row.state, row.updated_by, row.updated_at = value.state, actor.sub, utc_now()
                session.add(row)
            return {"universe_id": universe_id, "campaign_ref": campaign_ref, "location_id": location_id,
                    "state": value.state}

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
            if patch.visibility is not None:
                card.visibility = patch.visibility
            if patch.level is not None:
                if patch.world is not None and patch.world != (patch.level == "world"):
                    raise DomainError("validation_error", [detail("level", "world_level",
                                                                  "The world map (world: true) has level world.")])
                card.level, card.world = patch.level, patch.level == "world"
            elif patch.world is not None:
                card.world = patch.world
                card.level = "world" if patch.world else "region" if card.level == "world" else card.level
            self._check_level(session, card)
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

    def _set_map_areas(self, actor, universe_id, map_id, update, campaign_ref, lang):
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._map(session, universe_id, map_id)
            before = self._map_state(session, card)
            self.repository._revision(card, update.expected_revision)
            self._check_areas(session, card, update.areas)
            card.areas = [area.model_dump(mode="json") for area in update.areas]
            session.add(card)
            session.flush()
            self.repository._journal(session, universe_id, card, "update", before)
            self.repository._authored(session, universe_id, map_id)
            return self._map_view(session, card, "full", campaign_ref, lang)

    def _set_map_walls(self, actor, universe_id, map_id, update, campaign_ref, lang):
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = self._map(session, universe_id, map_id)
            before = self._map_state(session, card)
            self.repository._revision(card, update.expected_revision)
            if update.walls is not None:
                card.walls = [wall.model_dump(mode="json") for wall in update.walls]
            if update.lights is not None:
                card.lights = [light.model_dump(mode="json") for light in update.lights]
            if update.difficult_terrain is not None:
                card.difficult_terrain = [zone.model_dump(mode="json") for zone in update.difficult_terrain]
            if update.elevation_zones is not None:
                card.elevation_zones = [zone.model_dump(mode="json") for zone in update.elevation_zones]
            if update.wall_height is not None:
                card.wall_height = update.wall_height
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
            parent = self._links(session, universe_id).get(map_id)
            if parent is not None:
                raise DomainError("conflict", [detail("map_id", "map_linked", f"The area {parent[1]['id']} of {parent[0]} "
                    "opens this map; remove that link first.")])
            for place in session.exec(select(MapPlace).where(MapPlace.universe_id == universe_id, MapPlace.map_id == map_id)):
                session.delete(place)
            session.flush()
            self.repository._reserved(session, universe_id, map_id).deleted = True
            self.repository._journal(session, universe_id, card, "delete", before)
            self.repository.forget_provenance(session, universe_id, map_id)
            session.delete(card)
