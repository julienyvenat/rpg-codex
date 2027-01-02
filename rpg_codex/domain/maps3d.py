"""Cartes de combat en 3D (CDC « Décors et cartes de combat en 3D », lot 1) : réception du paquet exporté par le kit
Blender du créateur (contrat ``rpg-platform/docs/paquet-carte-3d.md``), vérification, stockage et lecture par rôle.

- Voie (DC-1) : une carte est ``2d`` (images générées, imports, dessin) ou ``3d`` (paquet reçu) ; sa ``version`` augmente
  à chaque paquet accepté, ``author`` est le membre qui l'a envoyé.
- Le paquet est vérifié avant tout stockage (§7, §11) : archive, chemins, fichiers annoncés présents et seuls, sha256,
  types et tailles d'image. La scène Blender est stockée, jamais ouverte ni exécutée (DC-2). Un paquet refusé ne change
  rien : la carte d'avant reste (§13), le refus est noté dans son ``origin``.
- Vérifications à la réception (DC-14) : échelle, murs fermés, portes placées et alignées sur la grille, cohérence des
  calques, secrets ; les manques vont dans le rapport de la carte, sans bloquer. Un calque mal marqué qui montrerait un
  secret à un joueur est rendu plus strict (réservé au MJ, ou secret).
- Murs, portes, fenêtres, lumières et hauteurs : modèle de ``maps.Wall``… ; 4e source de murs, ``scene3d`` (DC-7).
- Lecture : le créateur et le MJ reçoivent tout ; un joueur seulement les ambiances et les calques ``all`` non secrets,
  jamais la scène, le rendu de contrôle, le rapport ni la déclaration de droits (DC-3, DC-18 à DC-20).
- Région (lot 4, DC-11) : un paquet de niveau ``region`` donne la carte de région ; une carte de combat découpée dans
  la scène de région porte son emprise sur la carte de région (``scene3d.region``, créateur et MJ seulement), dont la
  cohérence est contrôlée sans bloquer.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import math
import re
import secrets
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import delete
from sqlmodel import select

from rpg_codex.core.actor import delegated

from .maps import (MAX_ELEVATION, MAX_LIGHTS, MAX_PIXELS, MAX_PLACES, MAX_SIDE, MAX_TERRAIN, MAX_WALLS, DifficultTerrain,
                   ElementId, ElevationZone, Fraction, Light, MapFields, MapId, Meters, PlaceInput, Wall, check_elements,
                   iso, map_level, normalize_image)
from .models import CampaignMaps, Entity, MapFile, MapPlace, MapSnapshot, UniverseMap, utc_now
from .repository import DomainError, current_version_in_session, detail
from .schemas import Localized, StrictModel, Visibility

MAX_PACKAGE_BYTES = 48 * 1024 * 1024  # archive zip reçue
MAX_UNPACKED_BYTES = 96 * 1024 * 1024  # total des fichiers décompressés
MAX_SCENE_BYTES = 48 * 1024 * 1024
MAX_FILE_BYTES = 16 * 1024 * 1024  # une image (comme une image de carte)
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_FILES = 4000
MAX_DECODED_PIXELS = 256 * 1000 * 1000  # pixels décodés pour tout le paquet (4 ambiances de 40 Mpx et leurs calques)
COMPRESSIONS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)  # celles du kit ; bzip2 et lzma coûtent trop à décompresser
MAX_LAYERS = 2000
MAX_PROBLEMS = 100  # détails d'un refus
MAX_REPORT = 500  # lignes du rapport de réception ; le total reste compté
COMBAT_ONLY = ("aucun_mur", "ambiance_manquante")  # contrôles sans objet pour une carte de région ou du monde
TOL = 0.1  # tolérance des contrôles, en fraction de case (celle du kit)
LOC_PART = re.compile(r"[A-Za-z0-9_]{1,40}")
MAX_WALL_CHECKS = 2_000_000  # comparaisons extrémité / mur du contrôle des murs fermés, au plus
FEET_TO_M = 0.3  # 1 pied = 0,3 m, comme le moteur de règles
AMBIANCES = ("jour", "crepuscule", "nuit", "souterrain")
BLEND_MAGIC = (b"BLENDER", b"\x28\xb5\x2f\xfd", b"\x1f\x8b")  # .blend brut, compressé zstd (Blender 3+) ou gzip
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Path = Annotated[str, StringConstraints(max_length=200)]
Base64Package = Annotated[str, StringConstraints(min_length=8, max_length=(MAX_PACKAGE_BYTES * 4) // 3 + 8)]
Ambiance = Literal["jour", "crepuscule", "nuit", "souterrain"]


class Map3DOptions(StrictModel):
    """Réglages d'un envoi de carte 3D ; seuls, ils accompagnent la demande d'une adresse d'envoi (YVE-557)."""
    expected_revision: int | None = Field(default=None, ge=1)
    visibility: Visibility | None = None  # nouvelle carte : « gm » par défaut ; carte remplacée : inchangée si absente
    level: Literal["world", "region", "place"] | None = None
    places: list[PlaceInput] = Field(default_factory=list, max_length=MAX_PLACES)


class Map3DImport(Map3DOptions):
    """Paquet d'une carte 3D (archive zip du dossier exporté par le kit, en base64). L'id et le nom viennent de
    ``carte.json`` ; une carte existante (2D de secours comprise) est remplacée avec ``expected_revision``."""
    package_base64: Base64Package


# ---- carte.json (contrat v1) ----

class FallbackMap(StrictModel):
    """Carte 2D de secours d'un lieu (DC-16) : l'image vue du dessus déjà produite par rpg-media pour cet univers."""
    asset_ref: Annotated[str, StringConstraints(pattern=r"^media:asset/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
    name: Localized | None = None


class Kit(StrictModel):
    version: Annotated[str, StringConstraints(max_length=20)]
    blender: Annotated[str, StringConstraints(max_length=20)]


class MapRef(StrictModel):
    id: MapId
    name: Localized
    level: Literal["place", "region"] | None = None  # absent : carte de combat


class RegionRef(StrictModel):
    """Place d'une carte de combat découpée dans une scène de région : emprise sur l'image de la carte de région."""
    map_id: MapId
    bbox: Annotated[list[Fraction], Field(min_length=4, max_length=4)]

    @model_validator(mode="before")
    @classmethod
    def numbers(cls, value):
        if isinstance(value, dict) and isinstance(value.get("bbox"), list):
            value = {**value, "bbox": [float(item) if type(item) is int else item for item in value["bbox"]]}
        return value

    @model_validator(mode="after")
    def ordered(self):
        x0, y0, x1, y1 = self.bbox
        if x1 <= x0 or y1 <= y0:
            raise ValueError("bbox is [x0, y0, x1, y1] with x0 < x1 and y0 < y1")
        return self


class Grid(StrictModel):
    cells: Annotated[list[Annotated[int, Field(ge=1, le=200)]], Field(min_length=2, max_length=2)]
    cell_px: int = Field(ge=1, le=MAX_SIDE)
    distance_per_cell: float = Field(gt=0, le=1000, allow_inf_nan=False)
    unit: Literal["ft", "m"]
    cell_m: float = Field(gt=0, le=1000, allow_inf_nan=False)


class ImageSize(StrictModel):
    width: int = Field(ge=1, le=MAX_SIDE)
    height: int = Field(ge=1, le=MAX_SIDE)


class AmbianceRef(StrictModel):
    name: Ambiance
    file: Path
    sha256: Sha256


class FileRef(StrictModel):
    file: Path
    sha256: Sha256


class GmFileRef(FileRef):
    visibility: Literal["gm"]


class Layer(StrictModel):
    element: Annotated[str, StringConstraints(pattern=r"^(door|prop|gm):[a-z0-9][a-z0-9-]{0,39}$")]
    kind: Literal["door", "prop", "gm"]
    id: ElementId
    state: ElementId | None = None
    visibility: Literal["all", "gm"]
    secret: bool = False
    initial: bool = False
    bbox: Annotated[list[Fraction], Field(min_length=4, max_length=4)]
    files: dict[Ambiance, FileRef]

    @model_validator(mode="before")
    @classmethod
    def numbers(cls, value):
        if isinstance(value, dict) and isinstance(value.get("bbox"), list):
            value = {**value, "bbox": [float(item) if type(item) is int else item for item in value["bbox"]]}
        return value


class Control(StrictModel):
    code: Annotated[str, StringConstraints(max_length=40)]
    element: Annotated[str, StringConstraints(max_length=100)] | None = None
    detail: dict | None = None


class Rights(StrictModel):
    declared: bool


class Manifest(StrictModel):
    format: Literal["rpg-carte-3d"]
    version: Literal[1]
    kit: Kit
    map: MapRef
    grid: Grid
    image: ImageSize
    ambiances: list[AmbianceRef] = Field(min_length=1, max_length=len(AMBIANCES))
    layers: list[Layer] = Field(default_factory=list, max_length=MAX_LAYERS)
    walls: list[Wall] = Field(default_factory=list, max_length=MAX_WALLS)
    lights: list[Light] = Field(default_factory=list, max_length=MAX_LIGHTS)
    elevation_zones: list[ElevationZone] = Field(default_factory=list, max_length=MAX_ELEVATION)
    difficult_terrain: list[DifficultTerrain] = Field(default_factory=list, max_length=MAX_TERRAIN)
    wall_height: Meters
    scene: GmFileRef
    control_render: GmFileRef
    rights: Rights
    controls: list[Control] = Field(default_factory=list, max_length=MAX_FILES)
    region: RegionRef | None = None

    @model_validator(mode="after")
    def region_only_for_cut_maps(self):
        if self.region is not None and self.map.level == "region":
            raise ValueError("a region map is not cut out of a region: remove region")
        return self

    @model_validator(mode="before")
    @classmethod
    def numbers(cls, value):
        if isinstance(value, dict):
            grid = value.get("grid")
            if isinstance(grid, dict):
                value = {**value, "grid": {**grid, **{key: float(grid[key]) for key in ("distance_per_cell", "cell_m")
                                                      if type(grid.get(key)) is int}}}
            if type(value.get("wall_height")) is int:
                value = {**value, "wall_height": float(value["wall_height"])}
        return value


def layer_path(ambiance, layer):
    """Chemin d'un calque dans le paquet : ``calques/<ambiance>/<type>.<id>[.<état>].png`` (contrat, comme le kit)."""
    return f"calques/{ambiance}/{layer.kind}.{layer.id}" + (f".{layer.state}" if layer.state else "") + ".png"


# ---- Vérification bloquante ----

class Problems:
    """Manques d'un paquet refusé, tous rapportés d'un coup (chemin, problème, message)."""

    def __init__(self):
        self.items = []

    def add(self, path, issue, message):
        if len(self.items) < MAX_PROBLEMS:
            self.items.append(detail(path, issue, message))

    def raise_if_any(self):
        if self.items:
            raise DomainError("map_package_invalid", self.items)


def decode_package(value):
    if isinstance(value, bytes):  # zip brut reçu à une adresse d'envoi
        if len(value) > MAX_PACKAGE_BYTES:
            raise DomainError("map_too_large")
        return value
    value = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise DomainError("map_package_invalid", [detail("package_base64", "base64",
                          "Send the zip archive of the package folder, base64 encoded.")]) from None
    if len(raw) > MAX_PACKAGE_BYTES:
        raise DomainError("map_too_large")
    return raw


def safe_path(name):
    """Chemin relatif simple : ni absolu, ni ``..``, ni ``\\``, ni segment vide."""
    return (bool(name) and not name.startswith("/") and "\\" not in name and ":" not in name and "\x00" not in name
            and all(part not in ("", ".", "..") for part in name.split("/")))


def open_archive(raw):
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        return archive, archive.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
        raise DomainError("map_package_invalid", [detail("package_base64", "not_a_zip",
                          "The package is a zip archive of the folder written by the kit, carte.json at its root.")]) from None


def file_cap(name):
    return MAX_SCENE_BYTES if name == "scene.blend" else MAX_MANIFEST_BYTES if name == "carte.json" else MAX_FILE_BYTES


def read_entry(archive, entry, cap):
    """Contenu d'une entrée, lu au plus jusqu'à ``cap + 1`` octets (une taille annoncée peut mentir)."""
    with archive.open(entry) as stream:
        return stream.read(cap + 1)


def unpack(raw):
    """Fichiers de l'archive {chemin: contenu}, sans jamais croire les tailles annoncées (lecture bornée). Tout octet
    décompressé compte dans le total, même celui d'un fichier refusé : le travail de décompression reste borné."""
    problems = Problems()
    archive, entries = open_archive(raw)
    if len(entries) > MAX_FILES + 1:
        raise DomainError("map_package_invalid", [detail("package_base64", "too_many_files",
                          f"At most {MAX_FILES} files in a package.")])
    files, total = {}, 0
    for index, entry in enumerate(entries):
        name = entry.filename
        if name.endswith("/") and safe_path(name.rstrip("/")):
            continue  # dossier
        # Un nom refusé n'est jamais renvoyé (valeur de l'appelant) : l'entrée est désignée par son rang dans l'archive.
        if not safe_path(name) or len(name) > 200:
            problems.add(f"archive.{index}", "path_unsafe", "Absolute paths, '..', '\\' and empty segments are refused.")
            continue
        if name in files:
            problems.add(f"archive.{index}", "duplicate_file", "The same path is twice in the archive.")
            continue
        if entry.flag_bits & 0x1:
            problems.add(f"archive.{index}", "encrypted", "Encrypted files are refused.")
            continue
        if entry.compress_type not in COMPRESSIONS:
            problems.add(f"archive.{index}", "compression", "Only stored or deflated files are accepted (zip of the kit).")
            continue
        cap = file_cap(name)
        if entry.file_size > cap:
            problems.add(f"archive.{index}", "too_large", f"This file exceeds {cap // (1024 * 1024)} MiB.")
            continue
        try:
            content = read_entry(archive, entry, cap)
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, EOFError):
            problems.add(f"archive.{index}", "unreadable", "This file could not be read from the archive.")
            continue
        total += len(content)
        if total > MAX_UNPACKED_BYTES:
            raise DomainError("map_too_large")
        if len(content) > cap:
            problems.add(f"archive.{index}", "too_large", f"This file exceeds {cap // (1024 * 1024)} MiB.")
            continue
        files[name] = content
    problems.raise_if_any()
    return files


def manifest_of(files):
    if "carte.json" not in files:
        raise DomainError("map_package_invalid", [detail("carte.json", "missing_file",
                          "carte.json (the manifest written by the kit) must be at the root of the archive.")])
    try:
        data = json.loads(files["carte.json"])
    except (ValueError, UnicodeDecodeError):
        raise DomainError("map_package_invalid", [detail("carte.json", "unreadable", "carte.json is not JSON.")]) from None
    try:
        manifest = Manifest.model_validate(data)
    except ValidationError as error:
        problems = Problems()
        for item in error.errors():
            # Une clé inconnue (valeur de l'appelant) n'est renvoyée que courte et sans signe : sinon « * ».
            problems.add("carte.json." + ".".join(str(part) if isinstance(part, int) or LOC_PART.fullmatch(part) else "*"
                                                  for part in item["loc"]), "manifest_invalid",
                         "This field does not follow the package format v1 (rpg-platform docs/paquet-carte-3d.md).")
        problems.raise_if_any()
        raise
    try:
        check_elements(manifest.walls, manifest.lights, manifest.difficult_terrain, manifest.elevation_zones,
                       manifest.wall_height)
    except DomainError as error:
        raise DomainError("map_package_invalid", [{**item, "path": "carte.json." + item["path"]}
                                                  for item in error.details]) from None
    return manifest


def image_problem(content, kind, size=None, *, limit=None, budget=None):
    """Problème d'une image du paquet (None si elle est bonne) : type attendu, décodage complet, dimensions. ``limit`` :
    taille à ne pas dépasser, lue dans l'en-tête avant tout décodage ; ``budget`` : pixels décodables qui restent pour le
    paquet ([n], décompté)."""
    from PIL import Image, UnidentifiedImageError
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.format != kind:
                return "wrong_type", f"Expected a {kind} image."
            if image.width > MAX_SIDE or image.height > MAX_SIDE or image.width * image.height > MAX_PIXELS:
                return "image_size", "At most 8192 px per side and 40 Mpx."
            if limit is not None and (image.width > limit[0] + 2 or image.height > limit[1] + 2):
                return "image_size", f"A layer is at most the size of the map image ({limit[0]} x {limit[1]} px)."
            if budget is not None:
                budget[0] -= image.width * image.height
                if budget[0] < 0:
                    return "image_size", f"At most {MAX_DECODED_PIXELS // 1000000} Mpx of images in a package."
            if size is not None and image.size != size:  # lue dans l'en-tête : rien n'est décodé pour rien
                return "image_size", f"Expected {size[0]} x {size[1]} px (carte.json image)."
            image.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        return "image_size", "At most 8192 px per side and 40 Mpx."
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        return "wrong_type", f"Expected a {kind} image that decodes."
    return None


def image_size(content):
    from PIL import Image
    with Image.open(io.BytesIO(content)) as image:
        return image.size


def verify(files, manifest):
    """Fichiers annoncés présents et seuls, sha256 justes, bons types ; rend {chemin: (type MIME, visibilité)}."""
    problems = Problems()
    size = (manifest.image.width, manifest.image.height)
    expected = {}  # chemin : (sha256, type d'image ou « blend », type MIME, visibilité, taille attendue)
    names = [ambiance.name for ambiance in manifest.ambiances]
    for index, ambiance in enumerate(manifest.ambiances):
        if names.index(ambiance.name) != index:
            problems.add(f"carte.json.ambiances.{index}.name", "duplicate_ambiance", "Each ambiance is listed once.")
        if ambiance.file != f"ambiances/{ambiance.name}.webp":
            problems.add(f"carte.json.ambiances.{index}.file", "wrong_path", f"Expected ambiances/{ambiance.name}.webp.")
        expected[ambiance.file] = (ambiance.sha256, "WEBP", "image/webp", "all", size)
    for index, layer in enumerate(manifest.layers):
        if layer.element != f"{layer.kind}:{layer.id}":
            problems.add(f"carte.json.layers.{index}.element", "wrong_element", "element is <kind>:<id>.")
        if (layer.kind == "gm") != (layer.state is None):
            problems.add(f"carte.json.layers.{index}.state", "wrong_state", "A gm layer has no state; a door or prop has one.")
        for ambiance, ref in layer.files.items():
            path = f"carte.json.layers.{index}.files.{ambiance}"
            if ambiance not in names:
                problems.add(path, "unknown_ambiance", "This ambiance is not in the ambiances list.")
            if ref.file != layer_path(ambiance, layer):
                problems.add(path + ".file", "wrong_path", f"Expected {layer_path(ambiance, layer)}.")
            elif ref.file in expected:
                problems.add(path + ".file", "duplicate_file", "Two layers name the same file.")
            expected[ref.file] = (ref.sha256, "PNG", "image/png", layer.visibility, "layer")
    for name, ref, path in (("scene", manifest.scene, "scene.blend"), ("control_render", manifest.control_render, "controle.png")):
        if ref.file != path:
            problems.add(f"carte.json.{name}.file", "wrong_path", f"Expected {path}.")
        expected[ref.file] = (ref.sha256, "blend" if name == "scene" else "PNG",
                              "application/x-blender" if name == "scene" else "image/png", "gm", None)
    problems.raise_if_any()
    for index, path in enumerate(files):
        if path not in expected and path != "carte.json":
            problems.add(f"archive.{index}", "unlisted_file", "Only the files listed in carte.json are accepted.")
    result, budget = {}, [MAX_DECODED_PIXELS]
    for path, (sha, kind, mime, visibility, wanted) in expected.items():
        content = files.get(path)
        if content is None:
            problems.add(path, "missing_file", "This file is listed in carte.json but missing from the archive.")
            continue
        if hashlib.sha256(content).hexdigest() != sha:
            problems.add(path, "sha256_mismatch", "The sha256 in carte.json does not match this file.")
            continue
        if kind == "blend":
            if not content.startswith(BLEND_MAGIC):
                problems.add(path, "wrong_type", "Expected a Blender file (.blend).")
        elif (problem := image_problem(content, kind, None if wanted == "layer" else wanted,
                                       limit=size if wanted == "layer" else None, budget=budget)) is not None:
            problems.add(path, *problem)
        result[path] = (mime, visibility)
    problems.raise_if_any()
    return result


# ---- Vérifications à la réception, sans bloquer (DC-14) ----

def _point_segment(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _cells_crossed(a, b):
    """Cases traversées par le segment a-b, en coordonnées de case (parcours de grille, au plus |Δx| + |Δy| + 1 cases)."""
    x, y = math.floor(a[0]), math.floor(a[1])
    end = (math.floor(b[0]), math.floor(b[1]))
    dx, dy = b[0] - a[0], b[1] - a[1]
    step_x, step_y = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    next_x = ((x + (step_x > 0)) - a[0]) / dx if dx else math.inf
    next_y = ((y + (step_y > 0)) - a[1]) / dy if dy else math.inf
    delta_x, delta_y = (abs(1 / dx) if dx else math.inf), (abs(1 / dy) if dy else math.inf)
    yield x, y
    for _ in range(abs(end[0] - x) + abs(end[1] - y)):
        if next_x < next_y:
            x, next_x = x + step_x, next_x + delta_x
        else:
            y, next_y = y + step_y, next_y + delta_y
        yield x, y


def inspect_package(manifest, files):
    """Contrôles de la plateforme (le kit a fait les siens ; on ne s'y fie pas). Rend (contrôles, calques) : un calque
    qui montrerait un secret à un joueur est rendu plus strict ici, avant tout stockage. Les contrôles propres au combat
    (``COMBAT_ONLY``) sont retirés ensuite pour une carte de région ou du monde."""
    controls = []

    def control(code, element=None, **values):
        controls.append({"code": code, "element": element, "detail": values or None})

    cells_x, cells_y = manifest.grid.cells
    image = manifest.image
    # Échelle : l'image fait cells × cell_px, la case mesure distance_per_cell dans l'unité du module de règles.
    if (image.width, image.height) != (cells_x * manifest.grid.cell_px, cells_y * manifest.grid.cell_px):
        control("echelle", None, image=[image.width, image.height], expected=[cells_x * manifest.grid.cell_px,
                                                                          cells_y * manifest.grid.cell_px])
    metres = manifest.grid.distance_per_cell * (FEET_TO_M if manifest.grid.unit == "ft" else 1)
    if abs(manifest.grid.cell_m - metres) > 0.01 * metres:
        control("echelle", None, cell_m=manifest.grid.cell_m, expected_cell_m=round(metres, 3))

    def cell(x, y):
        return x * cells_x, y * cells_y

    def at(p):
        return [round(p[0], 2), round(p[1], 2)]

    # Murs fermés : chaque extrémité touche un autre mur, une porte, une fenêtre ou le bord de la carte. Chaque mur est
    # indexé dans les seules cases qu'il traverse ; une extrémité regarde sa case et ses voisines (TOL < 1 case). Au-delà
    # de MAX_WALL_CHECKS comparaisons, le contrôle s'arrête et le dit, au lieu d'occuper le service.
    segments = [(wall, cell(*wall.c[:2]), cell(*wall.c[2:])) for wall in manifest.walls]
    buckets = {}
    for index, (_, a, b) in enumerate(segments):
        for key in _cells_crossed(a, b):
            buckets.setdefault(key, []).append(index)
    checks = 0
    for index, (wall, a, b) in enumerate(segments):
        for p in (a, b):
            if checks > MAX_WALL_CHECKS or min(p[0], p[1], cells_x - p[0], cells_y - p[1]) <= TOL:
                continue
            gx, gy = math.floor(p[0]), math.floor(p[1])
            near = {other for dx in (-1, 0, 1) for dy in (-1, 0, 1) for other in buckets.get((gx + dx, gy + dy), ())}
            checks += len(near)
            if checks > MAX_WALL_CHECKS:
                control("murs_non_verifies", None, walls=len(segments))
                continue
            if not any(other != index and _point_segment(p, *segments[other][1:]) <= TOL for other in near):
                control("mur_ouvert", f"{wall.kind}:{wall.id}", at=at(p))
        # Portes alignées sur la grille : leurs extrémités tombent sur des coins de case.
        if wall.kind == "door" and any(abs(v - round(v)) > TOL for p in (a, b) for v in p):
            control("porte_non_alignee", f"door:{wall.id}", at=at(a))

    # Portes placées : chaque porte a ses calques fermé et ouvert, chaque calque de porte a sa porte.
    doors = {wall.id: wall for wall in manifest.walls if wall.kind == "door"}
    states = {}
    for layer in manifest.layers:
        states.setdefault(layer.element, []).append(layer)
    for ident in sorted(doors):
        if f"door:{ident}" not in states:
            control("porte_sans_calque", f"door:{ident}")
    layers = []
    for element, group in sorted(states.items()):
        kind, ident = element.split(":", 1)
        if kind == "door":
            if ident not in doors:
                control("calque_sans_porte", element)
            for missing in sorted({"closed", "open"} - {layer.state for layer in group}):
                control("etat_manquant", element, state=missing)
        if sum(layer.initial for layer in group) != 1:
            control("etat_initial", element, initial=sum(layer.initial for layer in group))
        for layer in group:
            value = layer.model_dump(mode="json")
            # Absence de secret visible (DC-18, DC-19) : plus strict en cas de doute, jamais l'inverse.
            if kind == "gm" and value["visibility"] != "gm":
                value["visibility"] = "gm"
                control("secret_visible", element, state=layer.state, fixed="visibility_gm")
            wall = doors.get(ident) if kind == "door" else None
            if wall is not None and wall.secret and not value["secret"]:
                value["secret"] = True
                control("secret_visible", element, state=layer.state, fixed="secret")
            if value["secret"] and (wall is None or not wall.secret):
                control("secret_incoherent", element, state=layer.state)
            # Cohérence : un fichier par ambiance, emprise non vide, PNG à la taille de l'emprise.
            x0, y0, x1, y1 = layer.bbox
            if x1 <= x0 or y1 <= y0:
                control("calque_invalide", element, state=layer.state)
            for ambiance in manifest.ambiances:
                ref = layer.files.get(ambiance.name)
                if ref is None:
                    control("calque_incomplet", element, state=layer.state, ambiance=ambiance.name)
                    continue
                width, height = image_size(files[ref.file])
                wanted = ((x1 - x0) * image.width, (y1 - y0) * image.height)
                if abs(width - wanted[0]) > 2 or abs(height - wanted[1]) > 2:
                    control("calque_taille", element, state=layer.state, ambiance=ambiance.name, size=[width, height])
            layers.append(value)
    names = {ambiance.name for ambiance in manifest.ambiances}
    for missing in [name for name in AMBIANCES[:3] if name not in names]:
        control("ambiance_manquante", None, ambiance=missing)  # jour, crépuscule et nuit attendus (contrat, DC-4)
    if not manifest.walls:
        control("aucun_mur")
    if not manifest.rights.declared:
        control("droits_non_declares")
    return controls, layers


def read_package(value):
    """Paquet vérifié : (manifeste, fichiers {chemin: (contenu, type MIME, visibilité)}, contrôles, calques)."""
    files = unpack(decode_package(value))
    manifest = manifest_of(files)
    kinds = verify(files, manifest)
    controls, layers = inspect_package(manifest, files)
    visibility = {path: kind[1] for path, kind in kinds.items()}
    for layer in layers:  # visibilité rendue plus stricte par les contrôles
        for ref in layer["files"].values():
            visibility[ref["file"]] = "gm" if layer["visibility"] == "gm" or layer["secret"] else "all"
    stored = {path: (files[path], kinds[path][0], visibility[path]) for path in kinds}
    return manifest, stored, controls, layers


# ---- Stockage et lecture ----

def region_controls(session, universe_id, map_id, manifest):
    """Contrôles du lien d'une carte découpée vers sa carte de région (DC-11, §14-2), sans bloquer : la carte de région
    existe, a une scène 3D, n'est pas un lieu, et l'emprise a la taille en mètres de la carte découpée (à une case près)."""
    region = manifest.region
    if region is None:
        return []
    element = region.map_id
    other = None if region.map_id == map_id else session.get(UniverseMap, {"id": region.map_id,
                                                                            "universe_id": universe_id})
    if other is None:
        return [{"code": "region_inconnue", "element": element, "detail": None}]
    if other.level == "place":
        return [{"code": "region_niveau", "element": element, "detail": {"level": other.level}}]
    if not other.scene3d:
        return [{"code": "region_sans_scene", "element": element, "detail": None}]
    grid = other.scene3d["grid"]
    x0, y0, x1, y1 = region.bbox
    size = [round((x1 - x0) * grid["cells"][0] * grid["cell_m"], 2), round((y1 - y0) * grid["cells"][1] * grid["cell_m"], 2)]
    expected = [round(cells * manifest.grid.cell_m, 2) for cells in manifest.grid.cells]
    if any(abs(a - b) > manifest.grid.cell_m for a, b in zip(size, expected)):
        return [{"code": "decoupe_incoherente", "element": element, "detail": {"bbox_m": size, "grid_m": expected}}]
    return []


def file_url(card, path):
    return "/api/v1/universes/%s/maps/%s/files/%s" % (card.universe_id.split("/", 1)[1], card.id.split("/", 1)[1], path)


def player_paths(scene3d):
    """Fichiers qu'un joueur peut recevoir : les ambiances et les calques ``all`` non secrets."""
    paths = {ambiance["file"] for ambiance in scene3d["ambiances"]}
    for layer in scene3d["layers"]:
        if layer["visibility"] == "all" and not layer["secret"]:
            paths |= {ref["file"] for ref in layer["files"].values()}
    return paths


def scene3d_view(card, full):
    """Partie 3D de la vue d'une carte : complète pour le créateur et le MJ, projection joueur sinon."""
    data = card.scene3d
    if not data:
        return None

    def ref(value):
        return {"url": file_url(card, value["file"]), "sha256": value["sha256"]}

    ambiances = [{"name": item["name"], **ref(item), "width": item["width"], "height": item["height"]}
                 for item in data["ambiances"]]
    layers = []
    for layer in data["layers"]:
        if not full and (layer["visibility"] != "all" or layer["secret"]):
            continue
        item = {key: layer[key] for key in ("element", "kind", "id", "state", "initial", "bbox")}
        if full:
            item.update(visibility=layer["visibility"], secret=layer["secret"])
        item["files"] = {name: ref(value) for name, value in layer["files"].items()}
        layers.append(item)
    view = {"grid": data["grid"], "image": data["image"], "ambiances": ambiances, "layers": layers}
    if full:
        view.update(kit=data["kit"], scene={**ref(data["scene"]), "size": data["scene"]["size"]},
                    control_render=ref(data["control_render"]), rights=data["rights"], report=data["report"])
        if data.get("region"):
            view["region"] = data["region"]
    return view


# ---- Adresses d'envoi à usage unique (YVE-557) ----
# La passerelle MCP borne le corps d'une requête à 256 Kio : l'IA du créateur ne relaie pas le paquet en base64, elle
# demande une adresse où le zip brut est envoyé directement (curl, kit). L'adresse ne porte qu'un secret aléatoire, gardé
# haché, valable une fois et UPLOAD_SECONDS ; elle est liée à l'univers, au membre et aux réglages de la demande. À
# l'envoi, le paquet passe par ``import_map_3d`` avec l'identité vérifiée du membre (droits revérifiés : propriétaire,
# rôle courant de l'invité au hub). Adresses et résultats restent en mémoire du service (un seul processus) : un
# redémarrage les perd, l'IA en demande une nouvelle.

UPLOAD_SECONDS = 600  # pour commencer l'envoi
RECEIVE_SECONDS = 600  # pour recevoir et vérifier le paquet, une fois l'envoi commencé
UPLOAD_KEPT_SECONDS = 3600  # résultat relisible une heure
MAX_UPLOADS = 500
MAX_UPLOADS_PER_MEMBER = 30  # envois gardés d'un même membre (en attente, en réception ou relisibles) : un seul ne prive pas les autres
UPLOAD_PATH = "/api/v1/map-uploads/"
clock = time.time


def _digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass
class Upload:
    id: str
    universe_id: str
    campaign_ref: str | None
    actor: Any
    options: Map3DOptions
    lang: str
    author: tuple[str, str | None]  # provenance de la demande (« ai » et conversation par MCP)
    expires: float
    state: str = "waiting"  # waiting, receiving, done, refused
    result: dict = field(default_factory=dict)
    ended: float | None = None


class Uploads:
    def __init__(self):
        self._lock = threading.Lock()
        self._by_digest: dict[str, Upload] = {}
        self._by_id: dict[str, Upload] = {}

    def _purge(self, now):
        for digest, upload in list(self._by_digest.items()):
            if upload.state == "waiting" and upload.expires + UPLOAD_KEPT_SECONDS < now \
                    or upload.state == "receiving" and upload.expires + RECEIVE_SECONDS + UPLOAD_KEPT_SECONDS < now \
                    or upload.ended is not None and upload.ended + UPLOAD_KEPT_SECONDS < now:
                del self._by_digest[digest]
                self._by_id.pop(upload.id, None)

    def add(self, upload):
        secret = secrets.token_urlsafe(32)
        with self._lock:
            self._purge(clock())
            if sum(1 for u in self._by_digest.values() if u.actor.sub == upload.actor.sub) >= MAX_UPLOADS_PER_MEMBER:
                raise DomainError("rate_limited")
            # Plein : les résultats relisibles et les adresses expirées les plus anciens cèdent la place, seulement si
            # cela suffit à en faire une.
            now, excess = clock(), len(self._by_digest) - MAX_UPLOADS + 1
            old = sorted((u.ended if u.ended is not None else u.expires, d) for d, u in self._by_digest.items()
                         if u.ended is not None or u.state == "waiting" and u.expires <= now)
            if excess > 0 and len(old) >= excess:
                for _, digest in old[:excess]:
                    self._by_id.pop(self._by_digest.pop(digest).id, None)
            if len(self._by_digest) >= MAX_UPLOADS:
                raise DomainError("rate_limited")
            self._by_digest[_digest(secret)] = self._by_id[upload.id] = upload
        return secret

    def claim(self, secret):
        """Adresse consommée dès le début de l'envoi : un second envoi, même simultané, est refusé."""
        with self._lock:
            upload = self._by_digest.get(_digest(secret)) if isinstance(secret, str) else None
            if upload is None or upload.state != "waiting" or upload.expires <= clock():
                raise DomainError("not_found")
            upload.state = "receiving"
            return upload

    def end(self, upload, state, result):
        with self._lock:
            upload.state, upload.result, upload.ended = state, result, clock()

    def get(self, upload_id):
        with self._lock:
            return self._by_id.get(upload_id)


# Ce qu'un paquet accepté remplace dans la carte (gardé dans l'instantané d'une version épinglée, DC-17).
PACKAGE_FIELDS = ("name", "source", "way", "author", "mime", "width", "height", "sha256", "image", "origin", "walls", "lights",
                  "difficult_terrain", "elevation_zones", "wall_height", "scene3d", "visibility", "level", "world")


class Maps3DMixin:
    """Réception et lecture des cartes 3D (méthodes de l'AccessService, mêmes contrôles que les autres cartes)."""
    if TYPE_CHECKING:  # fournis par l'AccessService et MapsMixin
        repository: Any
        _preparer: Any
        _store_map: Any
        music_media: Any
        _actor: Any
        _apply_places: Any
        _context: Any
        _map_uploads: Uploads
        _origin: str
        _conversation: str | None
        as_author: Any
        _author: Any
        _check_level: Any
        _contributes: Any
        _lang: Any
        _map: Any
        _map_mode: Any
        _map_state: Any
        _map_view: Any
        _map_writer: Any
        _world: Any

    @staticmethod
    def _scene3d_view(card, full):
        return scene3d_view(card, full)

    # ---- Prise d'effet à la séance suivante (DC-17) ----
    # Le hub rappelle ``POST /universes/{slug}/campaigns`` à chaque préparation de partie : cet appel épingle pour la
    # campagne la version de chaque carte. Une carte reçue ensuite (nouvelle version, ou carte 3D neuve) reste invisible
    # de la campagne jusqu'au prochain appel. Sans campagne épinglée (ou sans ``campaign_ref``), la dernière version est servie.

    @staticmethod
    def _pins(session, universe_id, campaign_ref):
        """``{carte: version}`` épinglé par la campagne, ``None`` si elle lit la dernière version."""
        if campaign_ref is None or current_version_in_session(session) < 35:
            return None
        row = session.get(CampaignMaps, (campaign_ref, universe_id))
        return None if row is None else row.pins

    @staticmethod
    def _pinned_card(session, card, pins):
        """La carte telle que la campagne la voit : ``card``, son instantané épinglé, ou ``None`` (carte 3D reçue depuis)."""
        if pins is None:
            return card
        version = pins.get(card.id)
        if version is None:
            return None if card.way == "3d" else card
        if version >= card.version:
            return card
        snapshot = session.get(MapSnapshot, {"universe_id": card.universe_id, "map_id": card.id, "version": version})
        if snapshot is None:
            return card  # jamais de blocage d'une partie
        clone = UniverseMap(**{column.name: getattr(card, column.name) for column in UniverseMap.__table__.columns})
        for key, item in snapshot.fields.items():
            setattr(clone, key, item)
        clone.image, clone.version = snapshot.image, version
        return clone

    @staticmethod
    def _pinned_versions(session, universe_id):
        return {(map_id, version) for row in session.exec(select(CampaignMaps).where(CampaignMaps.universe_id == universe_id))
                for map_id, version in row.pins.items()}

    def _pin_maps(self, session, campaign_ref, universe_id):
        """Début de séance : la campagne épingle la version courante de chaque carte, et libère ce que plus personne n'épingle."""
        if current_version_in_session(session) < 35:
            return
        pins = {card.id: card.version for card in session.exec(select(UniverseMap).where(UniverseMap.universe_id == universe_id))}
        row = session.get(CampaignMaps, (campaign_ref, universe_id))
        if row is None:
            session.add(CampaignMaps(campaign_ref=campaign_ref, universe_id=universe_id, pins=pins))
        else:
            row.pins, row.pinned_at = pins, utc_now()
            session.add(row)
        session.flush()
        self._prune_map_versions(session, universe_id)

    def _pin_new_map(self, session, card):
        """Une carte 2D créée en cours de séance (carte de secours) reste vue de la campagne, même quand un paquet 3D la
        remplace ensuite : sa version est ajoutée aux épingles."""
        if current_version_in_session(session) < 35:
            return
        for row in session.exec(select(CampaignMaps).where(CampaignMaps.universe_id == card.universe_id)):
            row.pins = {**row.pins, card.id: card.version}
            session.add(row)
        session.flush()

    def _forget_map_pins(self, session, campaign_ref, universe_id):
        if current_version_in_session(session) < 35:
            return
        row = session.get(CampaignMaps, (campaign_ref, universe_id))
        if row is not None:
            session.delete(row)
            session.flush()
            self._prune_map_versions(session, universe_id)

    def _prune_map_versions(self, session, universe_id):
        """Instantanés et fichiers des anciennes versions que plus aucune campagne n'épingle (la version précédente garde ses
        fichiers pour l'annulation)."""
        pinned = self._pinned_versions(session, universe_id)
        current = dict(session.exec(select(UniverseMap.id, UniverseMap.version).where(UniverseMap.universe_id == universe_id)).all())
        for snapshot in session.exec(select(MapSnapshot).where(MapSnapshot.universe_id == universe_id)):
            if (snapshot.map_id, snapshot.version) not in pinned:
                session.delete(snapshot)
        for map_id, version in set(session.exec(select(MapFile.map_id, MapFile.version).where(MapFile.universe_id == universe_id)).all()):
            if map_id in current and version < current[map_id] - 1 and (map_id, version) not in pinned:
                session.exec(delete(MapFile).where(MapFile.universe_id == universe_id, MapFile.map_id == map_id,
                                                   MapFile.version == version))

    def _keep_pinned(self, session, card):
        """Avant qu'un paquet remplace la carte : son contenu est gardé si une campagne a épinglé cette version."""
        if (card.id, card.version) not in self._pinned_versions(session, card.universe_id) \
                or session.get(MapSnapshot, {"universe_id": card.universe_id, "map_id": card.id, "version": card.version}):
            return
        keys = [key for key in PACKAGE_FIELDS if key != "image"]
        session.add(MapSnapshot(universe_id=card.universe_id, map_id=card.id, version=card.version,
                                fields={key: getattr(card, key) for key in keys}, image=card.image))

    def _refused(self, actor, universe_id, map_id, campaign_ref, error):
        """Paquet refusé pour une carte existante : la carte ne change pas (ni contenu, ni révision), le refus est noté
        dans son ``origin`` (créateur et MJ seulement) pour le bilan."""
        try:
            with self.repository.transaction() as session:
                self._map_writer(session, actor, universe_id, campaign_ref)
                card = session.get(UniverseMap, {"id": map_id, "universe_id": universe_id})
                if card is not None:
                    card.origin = {**card.origin, "last_rejected": {"at": iso(utc_now()), "by": actor.sub,
                                                                    "code": error.code, "problems": error.details}}
                    session.add(card)
        except DomainError:
            pass

    def import_map_3d(self, actor, universe_id, value: Map3DOptions, *, campaign_ref=None, lang="en", package=None):
        """Reçoit un paquet de carte 3D : vérifié en entier avant tout stockage ; crée la carte ou remplace son contenu.
        ``package`` : zip brut reçu à une adresse d'envoi, à la place de ``value.package_base64``."""
        if package is None:
            package = value.package_base64
        self._actor(actor, "write")
        self._lang(lang)
        if self._contributes(actor, universe_id, campaign_ref):
            raise DomainError("forbidden")  # un contributeur propose élément par élément ; un paquet remplace tout
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
        map_id = None
        try:
            manifest, files, controls, layers = read_package(package)
        except DomainError as error:
            if error.code == "map_package_invalid":
                map_id = self._announced_id(package)
                if map_id is not None:
                    self._refused(actor, universe_id, map_id, campaign_ref, error)
            raise
        map_id = manifest.map.id
        default = manifest.ambiances[0]
        image, _, _ = files[default.file]
        scene3d = {
            "kit": manifest.kit.model_dump(), "grid": manifest.grid.model_dump(), "image": manifest.image.model_dump(),
            "ambiances": [{"name": item.name, "file": item.file, "sha256": item.sha256, "width": manifest.image.width,
                           "height": manifest.image.height} for item in manifest.ambiances],
            "layers": layers,
            "scene": {"file": manifest.scene.file, "sha256": manifest.scene.sha256, "size": len(files[manifest.scene.file][0])},
            "control_render": {"file": manifest.control_render.file, "sha256": manifest.control_render.sha256},
            "rights": {"declared": manifest.rights.declared, "by": actor.sub, "at": iso(utc_now())},
            "report": {"checked_at": iso(utc_now()), "controls": controls[:MAX_REPORT], "total": len(controls),
                       "kit_controls": [item.model_dump() for item in manifest.controls[:MAX_REPORT]]},
        }
        content = {"name": manifest.map.name.model_dump(), "source": "scene3d", "way": "3d", "author": actor.sub,
                   "mime": "image/webp", "width": manifest.image.width, "height": manifest.image.height,
                   "sha256": default.sha256, "image": image,
                   "origin": {"tool": "blender-kit", "format": manifest.version, "kit": manifest.kit.model_dump()},
                   "walls": [wall.model_dump(mode="json") for wall in manifest.walls],
                   "lights": [light.model_dump(mode="json") for light in manifest.lights],
                   "difficult_terrain": [zone.model_dump(mode="json") for zone in manifest.difficult_terrain],
                   "elevation_zones": [zone.model_dump(mode="json") for zone in manifest.elevation_zones],
                   "wall_height": manifest.wall_height, "scene3d": scene3d}
        if manifest.region is not None:
            scene3d["region"] = manifest.region.model_dump()
        try:
            return self._store_map_3d(actor, universe_id, value, campaign_ref, lang, manifest, files, controls, content)
        except DomainError as error:
            if error.code == "map_package_invalid":
                self._refused(actor, universe_id, map_id, campaign_ref, error)
            raise

    def _store_map_3d(self, actor, universe_id, value, campaign_ref, lang, manifest, files, controls, content):
        map_id, scene3d = manifest.map.id, content["scene3d"]
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
            card = session.get(UniverseMap, {"id": map_id, "universe_id": universe_id})
            # Niveau effectif : celui de l'envoi, sinon celui de la carte remplacée, sinon celui du paquet.
            level = value.level or (card.level if card is not None else manifest.map.level) or "place"
            if manifest.region is not None and level != "place":
                raise DomainError("map_package_invalid", [detail("carte.json.region", "manifest_invalid",
                    f"A {level} map is not cut out of a region: remove region, or send a combat map (level place).")])
            if level != "place":
                controls = [item for item in controls if item["code"] not in COMBAT_ONLY]
            controls = controls + region_controls(session, universe_id, map_id, manifest)
            scene3d["report"].update(controls=controls[:MAX_REPORT], total=len(controls))
            if card is None:
                if value.expected_revision is not None:
                    raise DomainError("not_found", [detail("expected_revision", "no_map",
                        f"{map_id} does not exist yet: send the package without expected_revision to create it.")])
                fields = MapFields(id=map_id, name=manifest.map.name, visibility=value.visibility or "gm",
                                   level=level, places=value.places)
                level = map_level(fields.level, False)
                self.repository._reserve(session, universe_id, map_id)
                card = UniverseMap(id=map_id, universe_id=universe_id, visibility=fields.visibility,
                                   world=level == "world", level=level, version=1, **content)
                session.add(card)
                session.flush()
                self._world(session, card)
                self._apply_places(session, card, fields.places)
                self._store_files(session, card, files)
                self.repository._journal(session, universe_id, card, "create")
            else:
                if value.expected_revision is None:
                    raise DomainError("conflict", [detail("expected_revision", "map_exists", f"{map_id} already exists: "
                        "read it and send its revision in expected_revision to replace it with this package.")])
                before = self._map_state(session, card, image=True)
                self.repository._revision(card, value.expected_revision)
                self._keep_pinned(session, card)
                for key, item in content.items():
                    setattr(card, key, item)
                card.version = card.version + 1
                if value.visibility is not None:
                    card.visibility = value.visibility
                if value.level is not None:  # le niveau du paquet ne sert qu'à la création : une carte du monde le reste
                    card.level, card.world = value.level, value.level == "world"
                    self._check_level(session, card)
                session.add(card)
                session.flush()
                self._world(session, card)
                self._apply_places(session, card, value.places)
                self._store_files(session, card, files)
                self.repository._journal(session, universe_id, card, "update", before)
            self.repository._authored(session, universe_id, map_id)
            return self._map_view(session, card, "full", campaign_ref, lang)

    @staticmethod
    def _announced_id(package):
        """Id de carte annoncé par un paquet refusé (pour noter le refus sur la carte existante), sans rien croire d'autre."""
        try:
            archive, entries = open_archive(decode_package(package))
            entry = next(item for item in entries if item.filename == "carte.json")
            if entry.compress_type not in COMPRESSIONS or entry.file_size > MAX_MANIFEST_BYTES:
                return None
            data = json.loads(read_entry(archive, entry, MAX_MANIFEST_BYTES)[:MAX_MANIFEST_BYTES])
            map_id = data["map"]["id"]
        except Exception:
            return None
        return map_id if isinstance(map_id, str) and re.fullmatch(r"map/[a-z0-9]+(?:[_-][a-z0-9]+)*", map_id) else None

    @staticmethod
    def _store_files(session, card, files):
        """Fichiers de la nouvelle version ; ceux de la version précédente restent (annulation, séance suivante), les plus
        anciens sont supprimés."""
        keep = [version for map_id, version in Maps3DMixin._pinned_versions(session, card.universe_id) if map_id == card.id]
        session.exec(delete(MapFile).where(MapFile.universe_id == card.universe_id, MapFile.map_id == card.id,
                                           ((MapFile.version < card.version - 1) & MapFile.version.not_in(keep))
                                           | (MapFile.version >= card.version)))
        for path, (content, mime, visibility) in sorted(files.items()):
            session.add(MapFile(universe_id=card.universe_id, map_id=card.id, version=card.version, path=path,
                                sha256=hashlib.sha256(content).hexdigest(), mime=mime, size=len(content),
                                visibility=visibility, content=content))
        session.flush()

    def map_file(self, actor, universe_id, map_id, path, *, campaign_ref=None, projection=None):
        """Fichier d'une carte 3D (version courante). Un joueur ne reçoit que les ambiances et les calques ``all`` non
        secrets ; la scène, le rendu de contrôle et les calques MJ lui répondent ``not_found``. Rend (contenu, type, sha256)."""
        self._actor(actor, "read")
        if not isinstance(path, str) or not safe_path(path) or len(path) > 200:
            raise DomainError("not_found")
        with self.repository.transaction() as session:
            mode = self._map_mode(session, actor, universe_id, campaign_ref, projection)
            card = self._pinned_card(session, self._map(session, universe_id, map_id),
                                     self._pins(session, universe_id, campaign_ref))
            if card is None:
                raise DomainError("not_found")
            if mode != "full":
                if self._map_view(session, card, mode, campaign_ref, "en") is None or not card.scene3d \
                        or path not in player_paths(card.scene3d):
                    raise DomainError("not_found")
            row = session.get(MapFile, {"universe_id": universe_id, "map_id": map_id, "version": card.version, "path": path})
            if row is None or mode != "full" and row.visibility != "all":
                raise DomainError("not_found")
            return row.content, row.mime, row.sha256

    # ---- Adresses d'envoi à usage unique (YVE-557) ----

    def store_fallback_map(self, actor, universe_id, location_id, value: FallbackMap):
        """Carte 2D de secours d'un lieu de scène sans carte (DC-16), pour la préparation (service ``codex:prepare``).

        Ne remplace jamais rien : lieu déjà placé sur une carte (``location_has_map``) ou id ``map/<lieu>`` déjà pris
        (``map_exists``) rendent ``skipped`` sans écriture ni lecture de l'image. Le paquet 3D de même id la remplace ensuite."""
        self._preparer(actor)
        value = FallbackMap.model_validate(value.model_dump())
        with self.repository.transaction() as session:
            skipped = self._fallback_skip(session, universe_id, location_id)
        if skipped:
            return {"status": "skipped", "reason": skipped}
        if self.music_media is None:
            raise DomainError("service_unavailable")  # rpg-media non configuré
        content, _ = self.music_media.file(value.asset_ref, universe_id)  # jamais sous verrou ; même univers vérifié
        content, mime, width, height = normalize_image(content, "asset_ref")
        with self.repository.transaction() as session:
            skipped = self._fallback_skip(session, universe_id, location_id)  # rejeu concurrent : rien n'est écrasé
            if skipped:
                return {"status": "skipped", "reason": skipped}
            self._author(session, actor)  # provenance « ai » (as_author) : historique, annonce aux Studio
            location = session.get(Entity, {"id": location_id, "universe_id": universe_id})
            name = value.name or Localized.model_validate(location.name)
            fields = MapFields(id="map/" + location_id.split("/", 1)[1], name=name, visibility="gm", level="place")
            origin = {"fallback": True, "asset_ref": value.asset_ref}
            place = PlaceInput(location_id=location_id, x=0.5, y=0.5)
            card = self._store_map(session, universe_id, fields, source="generated", content=content, mime=mime,
                                   width=width, height=height, origin=origin, places=[place], author=None)
            return {"status": "stored", "map": self._map_view(session, card, "full", None, "en")}

    def _fallback_skip(self, session, universe_id, location_id):
        """Raison de ne rien écrire, ou None. Lieu inconnu (ou qui n'est pas un lieu) : ``not_found``."""
        self.repository._universe(session, universe_id)
        if self._version_of(session, universe_id) is not None:
            raise DomainError("not_found")  # une version de campagne n'a pas de carte propre
        self._maps_ready(session)
        location = session.get(Entity, {"id": location_id, "universe_id": universe_id}) if isinstance(location_id, str) else None
        if location is None or location.type != "location":
            raise DomainError("not_found")
        if session.exec(select(MapPlace.map_id).join(UniverseMap, (UniverseMap.universe_id == MapPlace.universe_id)
                                                     & (UniverseMap.id == MapPlace.map_id))
                        .where(MapPlace.universe_id == universe_id, MapPlace.location_id == location_id,
                               UniverseMap.level == "place")).first() is not None:
            return "location_has_map"
        if self.repository._reserved(session, universe_id, "map/" + location_id.split("/", 1)[1]) is not None:
            return "map_exists"
        return None

    def request_map_3d_upload(self, actor, universe_id, value: Map3DOptions, *, campaign_ref=None, lang="en"):
        """Adresse d'envoi d'un paquet de carte 3D : mêmes droits que ``import_map_3d`` (créateur, co-créateur, MJ qui
        peut modifier), vérifiés à la demande puis de nouveau à l'envoi."""
        self._actor(actor, "write")
        self._lang(lang)
        if self._contributes(actor, universe_id, campaign_ref):
            raise DomainError("forbidden")
        with self.repository.transaction() as session:
            self._map_writer(session, actor, universe_id, campaign_ref)
        upload = Upload(id=secrets.token_hex(12), universe_id=universe_id, campaign_ref=campaign_ref,
                        actor=actor, options=value, lang=lang, author=(self._origin, self._conversation),
                        expires=clock() + UPLOAD_SECONDS)
        secret = self._map_uploads.add(upload)
        return {**self._upload_view(upload), "upload_path": UPLOAD_PATH + secret, "method": "PUT",
                "content_type": "application/zip", "max_bytes": MAX_PACKAGE_BYTES}

    def claim_map_3d_upload(self, secret):
        """Début de l'envoi à une adresse : la consomme (usage unique) ; inconnue, déjà servie ou expirée : not_found."""
        return self._map_uploads.claim(secret)

    def abort_map_3d_upload(self, upload, error):
        """Envoi interrompu avant le paquet complet (trop gros, coupure) : l'adresse reste consommée."""
        code = error.code if isinstance(error, DomainError) else "bad_request"
        self._map_uploads.end(upload, "refused", {"error": {"code": code, "details": []}})

    def receive_map_3d_upload(self, upload, package):
        """Paquet reçu à une adresse : ``import_map_3d`` au nom du membre qui l'a demandée, avec sa provenance."""
        service = self.as_author(*upload.author)
        try:
            view = service.import_map_3d(delegated(upload.actor, RECEIVE_SECONDS), upload.universe_id, upload.options,
                                         campaign_ref=upload.campaign_ref, lang=upload.lang, package=package)
        except DomainError as error:
            self._map_uploads.end(upload, "refused", {"error": {"code": error.code, "details": list(error.details)}})
            raise
        except Exception:
            self._map_uploads.end(upload, "refused", {"error": {"code": "internal_error", "details": []}})
            raise
        self._map_uploads.end(upload, "done", {"map": view})
        return view

    def get_map_3d_upload(self, actor, universe_id, upload_id):
        """État d'un envoi, pour le membre qui a demandé l'adresse et tant qu'il garde ses droits sur l'univers :
        waiting, receiving, expired, done (carte et rapport) ou refused (code et manques)."""
        self._actor(actor, "read")
        upload = self._map_uploads.get(upload_id) if isinstance(upload_id, str) else None
        if upload is None or upload.universe_id != universe_id or upload.actor.sub != actor.sub:
            raise DomainError("not_found")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, upload.campaign_ref, "read")
        if mode != "full" or self._contributes(actor, universe_id, upload.campaign_ref):
            raise DomainError("not_found")
        return self._upload_view(upload)

    @staticmethod
    def _upload_view(upload):
        state = "expired" if upload.state == "waiting" and upload.expires <= clock() else upload.state
        return {"upload_id": upload.id, "universe_id": upload.universe_id, "state": state,
                "expires_at": iso(datetime.fromtimestamp(upload.expires, timezone.utc)), **upload.result}
