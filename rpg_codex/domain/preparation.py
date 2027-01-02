"""Éléments préparés avant la partie (CDC « Préparation du scénario en amont », lot 0 : PS-5, PS-6, PS-8, PS-13).

Tout ce qui est prévisible dans une scène (narration, prompt d'image, musique, répliques des PNJ présents, textes
d'attente) est préparé dans le Studio, avant la partie, par l'agent de préparation de rpg-gm-agents. Le codex stocke ces
éléments avec l'univers et en gouverne le cycle de vie :

- **File de préparation** : enregistrer une scène (ou un PNJ, un lieu qu'elle utilise, ou l'univers pour le stock de
  textes d'attente) la place dans la file, sans action du créateur (PS-3). L'agent la lit avec le scope de service
  `codex:prepare`, puis rend ses éléments ; il ne repréparera que ce que ses empreintes d'entrée désignent comme touché.
- **Corrigé à la main** : un élément corrigé par le créateur n'est **jamais** réécrit par l'agent (PS-6) ; le codex refuse
  l'écriture même si l'agent la tente. Seul le créateur peut demander explicitement sa regénération.
- **Validation jamais bloquante** (PS-5) : rien n'attend de validation ; un élément manquant ou en erreur ne bloque rien.
- **MJ seul** : les éléments ne sont lus qu'en vue MJ complète ; jamais dans une vue ou une projection joueur.
- **Improvisé en partie** (PS-13) : un élément créé en direct, ou une entité marquée, garde la session d'origine et
  l'auteur (MJ humain ou IA) ; le Studio peut filtrer dessus.
- **Suivi d'usage** : pour chaque scénario d'une campagne, les éléments de l'univers joués ou non (suggestions hors
  scénario, PS-15).
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlmodel import select

from rpg_codex.core.observability import bind

from .models import (Entity, MapPlace, UniverseMap, Improvisation, PreparationRequest, PreparedElement, ScenarioUsage, Universe, UniverseVersion,
                     utc_now)
from .repository import DomainError, current_version_in_session, snapshot
from .schemas import SENSITIVE_THEMES, SLUG, LocalId, Localized, SensitiveThemeId, StrictModel
from .versions import routed

KINDS = ("narration", "image", "music", "npc_line", "waiting_text", "loot", "merchant")
STATUSES = ("in_progress", "ready", "error")
SCENE_KINDS = KINDS
UNIVERSE_KINDS = ("waiting_text",)
MAX_ELEMENT_BYTES = 32 * 1024
MAX_ELEMENTS = 200
MAX_POSITION = 1000
KEY = rf"main|[0-9]{{1,3}}|{SLUG}/{SLUG}#[0-9]{{1,3}}|(?:encounter|location)/{SLUG}|live-[0-9a-f]{{12}}"
ElementKind = Literal["narration", "image", "music", "npc_line", "waiting_text", "loot", "merchant"]
ElementKey = Annotated[str, StringConstraints(pattern=rf"^(?:{KEY})$", max_length=200)]
PreparedId = Annotated[str, StringConstraints(pattern=rf"^prepared/{SLUG}$", max_length=200)]
SourceHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
SessionRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9:/_.-]{0,199}$")]
AuthorKind = Literal["human_gm", "ai_gm"]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,100}$")]
USAGE_TYPES = ("npc", "location", "scene")
SPOKEN_KINDS = ("narration", "npc_line")
# Fichier que le créateur peut mettre à la place du média préparé (lot 3) : type d'asset rpg-media et formats acceptés.
REPLACEABLE = {"image": ("scene", ("image/png", "image/jpeg")), "music": ("music", ("audio/wav", "audio/mpeg")),
               "narration": ("voice", ("audio/wav", "audio/mpeg")), "npc_line": ("voice", ("audio/wav", "audio/mpeg"))}


Currency = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,8}$")]
RulesItem = Annotated[str, StringConstraints(pattern=rf"^rules:(?:equipment|magic_item)/{SLUG}$", max_length=200)]


class LootItem(StrictModel):
    """Objet d'un butin, de la forme qu'attend l'inventaire du groupe de rpg-characters (BU-12 : un objet inconnu porte
    le nom montré aux joueurs ; ses `properties` restent côté serveur). Poids et prix d'un objet du SRD viennent du moteur
    de règles par sa `ref` ; ceux d'un objet hors SRD sont donnés ici."""
    name: Localized | None = None
    description: Localized | None = None
    quantity: int = Field(default=1, ge=1, le=10_000)
    weight_lb: float | None = Field(default=None, ge=0, le=100_000)
    price: dict[Currency, Annotated[int, Field(ge=0)]] = Field(default_factory=dict, max_length=10)
    ref: RulesItem | None = None
    identified: bool = True
    properties: dict = Field(default_factory=dict, max_length=50)

    @model_validator(mode="after")
    def named(self):
        if self.name is None and (self.ref is None or not self.identified):
            raise ValueError("An item needs a name or a rules reference; an unknown item needs a shown name")
        return self


class LootData(StrictModel):
    """Butin d'une rencontre (clé `encounter/<slug>`), du lieu de la scène (`location/<slug>`) ou d'une cachette
    (`<n>` : coffre, cache…) ; `discovery` dit au MJ comment on le trouve. MJ seul jusqu'à ce qu'il soit trouvé (BU-8)."""
    title: Localized
    discovery: Localized | None = None
    items: list[LootItem] = Field(default_factory=list, max_length=100)
    coins: dict[Currency, Annotated[int, Field(ge=0, le=10_000_000)]] = Field(default_factory=dict, max_length=10)


class MerchantItem(LootItem):
    """Marchandise : objet du SRD (prix du moteur de règles) ou préparé (prix donné ici). `hidden` : stock caché,
    que le MJ ne montre qu'à la demande ; jamais envoyé aux joueurs avant."""
    hidden: bool = False


class MerchantData(StrictModel):
    """Marchand d'une scène (clé `<n>`, BU-15) : lieu, stock et prix préparés, difficulté de marchandage (MJ seul).
    Sans stock préparé, la table le génère à partir des règles (`kind`, `settlement`) et d'une graine."""
    name: Localized
    npc_id: Annotated[str, StringConstraints(pattern=rf"^npc/{SLUG}$", max_length=200)] | None = None
    kind: Literal["blacksmith", "general_store", "stable", "alchemist", "magic_shop"] | None = None
    settlement: Literal["village", "town", "city"] | None = None
    stock: list[MerchantItem] = Field(default_factory=list, max_length=100)
    haggle_dc: int | None = Field(default=None, ge=1, le=40)
    # Rachète-t-il ce que les joueurs vendent ? (prix de rachat : moitié du prix, BU-18, calculé par le moteur)
    buys: bool = True

    @model_validator(mode="after")
    def stocked(self):
        if not self.stock and (self.kind is None or self.settlement is None):
            raise ValueError("A merchant needs a stock, or a kind and a settlement to generate one")
        return self


class MerchantCreate(MerchantData):
    """Marchand préparé par la créatrice au Studio (BU-15) : les données d'un marchand et la scène où il se tient."""
    owner_id: LocalId


ELEMENT_DATA = {"loot": LootData, "merchant": MerchantData}
# Ton d'une scène (Pupitre d'ambiance, lot 2 : PA-1, PA-2), dans le vocabulaire de la bibliothèque libre de rpg-media ;
# les modes (narration, exploration, combat) suivent la partie, une scène ne les porte pas.
SCENE_AMBIANCES = ("calme", "tension", "mystere", "victoire", "repos", "taverne")


def loot_data(kind, data):
    """Données d'un élément : un butin ou un marchand est validé et rangé sous sa forme canonique ; le ton d'une musique
    (`ambiance`, facultatif) est contrôlé ; les autres types passent tels quels."""
    if kind == "music" and isinstance(data, dict) and "ambiance" in data and data["ambiance"] not in SCENE_AMBIANCES:
        raise DomainError("validation_error")
    if kind not in ELEMENT_DATA:
        return data
    try:
        return ELEMENT_DATA[kind].model_validate(data).model_dump(exclude_none=True)
    except ValueError:
        raise DomainError("validation_error") from None


class ElementLicense(StrictModel):
    """Source et licence d'un son de banque (Freesound, BigSoundBank…), conservées avec l'élément (PS-4)."""
    source: str = Field(min_length=1, max_length=300)
    license: str = Field(min_length=1, max_length=200)
    attribution: str = Field(min_length=1, max_length=500)
    url: str | None = Field(default=None, max_length=500)


class Generator(StrictModel):
    agent: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=120)


class PreparedElementIn(StrictModel):
    """Élément rendu par l'agent de préparation pour une scène ou pour le stock de l'univers."""
    kind: ElementKind
    key: ElementKey
    position: int = Field(default=0, ge=0, le=MAX_POSITION)
    npc_id: LocalId | None = None
    text: Localized | None = None
    data: dict = Field(default_factory=dict)
    media: dict | None = None
    origin: Literal["generated", "sound_bank"] = "generated"
    license: ElementLicense | None = None
    status: Literal["in_progress", "ready", "error"] = "ready"
    error_code: ErrorCode | None = None
    source_hash: SourceHash

    @model_validator(mode="after")
    def coherent(self):
        check_key(self.kind, self.key, self.npc_id, improvised=False)
        if (self.status == "error") != (self.error_code is not None):
            raise ValueError("error_code goes with status error")
        if self.origin == "sound_bank" and self.license is None:
            raise ValueError("A sound bank element keeps its source and license")
        return self


class ElementRef(StrictModel):
    kind: ElementKind
    key: ElementKey


class PreparationSubmit(StrictModel):
    request_revision: int = Field(ge=0)
    generator: Generator | None = None
    elements: list[PreparedElementIn] = Field(default_factory=list, max_length=MAX_ELEMENTS)
    retire: list[ElementRef] = Field(default_factory=list, max_length=MAX_ELEMENTS)
    # Thèmes sensibles proposés pour le scénario de la scène (garde-fous GF-5) ; None : pas de proposition.
    sensitive_themes: list[SensitiveThemeId] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def unique(self):
        keys = [(value.kind, value.key) for value in [*self.elements, *self.retire]]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate element")
        return self


class PreparedCorrection(StrictModel):
    """Correction du créateur : l'élément devient « corrigé à la main » et sort de toute regénération automatique."""
    expected_revision: int = Field(ge=1)
    text: Localized | None = None
    data: dict | None = None
    media: dict | None = None
    origin: Literal["creator", "sound_bank"] = "creator"
    license: ElementLicense | None = None

    @model_validator(mode="after")
    def coherent(self):
        if self.text is None and self.data is None and self.media is None:
            raise ValueError("Nothing to correct")
        if self.origin == "sound_bank" and self.license is None:
            raise ValueError("A sound bank element keeps its source and license")
        return self


class PreparedRegenerate(StrictModel):
    expected_revision: int = Field(ge=1)


class ImprovisedElementCreate(StrictModel):
    """Élément inventé en direct (texte, réplique, image…) et réintégré dans l'univers (PS-12, PS-13)."""
    owner_id: LocalId
    kind: ElementKind
    npc_id: LocalId | None = None
    text: Localized | None = None
    data: dict = Field(default_factory=dict)
    media: dict | None = None
    session_ref: SessionRef
    author_kind: AuthorKind
    # Clé choisie par l'appelant (dérivée de son operation_id) : un renvoi après une coupure rend le même élément.
    key: Annotated[str, StringConstraints(pattern=r"^live-[0-9a-f]{12}$")] | None = None

    @model_validator(mode="after")
    def has_content(self):
        if self.text is None and not self.data and self.media is None:
            raise ValueError("Empty element")
        return self


class ImprovisationMark(StrictModel):
    resource_id: LocalId
    session_ref: SessionRef
    author_kind: AuthorKind


class UsageRecord(StrictModel):
    scenario_id: LocalId
    resource_ids: list[Annotated[str, StringConstraints(pattern=rf"^{SLUG}/{SLUG}$", max_length=200)]] = Field(
        min_length=1, max_length=50)


def check_key(kind, key, npc_id, *, improvised):
    """Clé stable d'un élément dans sa scène : `main` (narration, image, musique), `<n>` (texte d'attente),
    `<npc>#<n>` (réplique d'un PNJ présent) ; `live-…` pour un élément improvisé."""
    if improvised:
        ok = key.startswith("live-")
    elif kind in ("narration", "image", "music"):
        # Une image peut aussi être la carte de combat d'une rencontre de la scène (Accès rapide aux tables, lot 5).
        ok = key == "main" or kind == "image" and key.startswith("encounter/")
    elif kind == "waiting_text":
        ok = key.isdigit()
    elif kind == "loot":
        ok = key.isdigit() or key.startswith(("encounter/", "location/"))
    elif kind == "merchant":
        ok = key.isdigit()
    else:
        ok = "#" in key and npc_id is not None and key.split("#", 1)[0] == npc_id
    if not ok or (kind == "npc_line") != (npc_id is not None) and not improvised:
        raise ValueError("Invalid element key")


MAX_UPCOMING_DEPTH = 2  # le court terme probable (ART-15) : la scène en cours et deux suites au plus


def element_ready(element: PreparedElement) -> bool:
    """Prêt à jouer : contenu prêt et, pour un élément qui a un fichier (voix, image, musique), ce fichier. Une narration
    ou une réplique corrigée à la main a perdu sa voix enregistrée : la table lit son texte en direct, elle est prête."""
    if element.status != "ready":
        return False
    if element.kind not in REPLACEABLE or (element.media or {}).get("assets"):
        return True
    return element.corrected and element.kind in SPOKEN_KINDS and any(
        isinstance(value, str) and value.strip() for value in (element.text or {}).values())


def element_id(owner_id, kind, key):
    """Identifiant déterministe (stable d'une préparation à l'autre et d'un export à l'import)."""
    slug = owner_id.split("/", 1)[1][:80].strip("-_")
    digest = hashlib.sha256(f"{owner_id}|{kind}|{key}".encode()).hexdigest()[:10]
    return f"prepared/{slug}-{kind.replace('_', '-')}-{digest}"


def bounded(value, limit=MAX_ELEMENT_BYTES):
    try:
        size = len(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode())
    except (TypeError, ValueError):
        raise DomainError("validation_error") from None
    if size > limit:
        raise DomainError("validation_error")
    return value


def iso(value):
    from .house_rules import iso as house_iso
    return house_iso(value)


def view(element: PreparedElement) -> dict:
    return {"id": element.id, "universe_id": element.universe_id, "owner_id": element.owner_id, "kind": element.kind,
            "key": element.key, "position": element.position, "npc_id": element.npc_id, "text": element.text,
            "data": element.data, "media": element.media, "origin": element.origin, "license": element.license,
            "status": element.status, "error_code": element.error_code, "corrected": element.corrected,
            "source_hash": element.source_hash, "generator": element.generator, "author_sub": element.author_sub,
            "improvised": element.improvised_session is not None,
            "improvised_session": element.improvised_session, "improvised_by": element.improvised_by,
            "revision": element.revision, "created_at": iso(element.created_at), "updated_at": iso(element.updated_at)}


def mark_view(mark: Improvisation) -> dict:
    return {"resource_id": mark.resource_id, "campaign_ref": mark.campaign_ref, "session_ref": mark.session_ref,
            "author_kind": mark.author_kind, "author_sub": mark.author_sub, "created_at": iso(mark.created_at)}


def entity_material(entity: Entity | None) -> dict | None:
    if entity is None:
        return None
    return {"id": entity.id, "type": entity.type, "name": entity.name, "body": entity.body, "data": entity.data,
            "tags": entity.tags, "revision": entity.revision}


def prepared_schema(session):
    """Les tables de la préparation n'existent qu'à partir du schéma 11 (`rpg-codex migrate`)."""
    if current_version_in_session(session) < 11:
        raise DomainError("schema_not_initialized")


def loot_schema(session, kind="loot"):
    """Le type « loot » n'est admis qu'à partir du schéma 17, « merchant » du schéma 18 (`rpg-codex migrate`)."""
    if current_version_in_session(session) < {"loot": 17, "merchant": 18}[kind]:
        raise DomainError("schema_not_initialized")


def enqueue(session, universe_id, owner_id, reason="saved"):
    """Place une scène ou l'univers dans la file de préparation (sans effet avant le schéma 11).

    Une version de campagne (mémoire de campagne) n'est jamais préparée : le contenu préparé appartient à l'univers de
    base, que le Studio édite ; une version n'en reçoit pas de copie."""
    if current_version_in_session(session) < 11 or session.get(UniverseVersion, universe_id) is not None:
        return
    row = session.get(PreparationRequest, (universe_id, owner_id))
    if row is None:
        row = PreparationRequest(universe_id=universe_id, owner_id=owner_id, reason=reason)
    else:
        row.requested_revision += 1
        row.reason, row.requested_at = reason, utc_now()
    session.add(row)


def scenes_using(session, universe_id, entity):
    """Scènes dont la préparation lit cette entité : lieu ou PNJ présent, acte de la scène, scénario de cet acte."""
    scenes = list(session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type == "scene")))
    if entity.type == "scenario":
        acts = {act.id for act in session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type == "act"))
                if (act.data or {}).get("scenario_id") == entity.id}
        return [scene.id for scene in scenes if (scene.data or {}).get("act_id") in acts]
    found = []
    for scene in scenes:
        data = scene.data or {}
        if (data.get("location_id") == entity.id or entity.id in (data.get("npc_ids") or [])
                or data.get("act_id") == entity.id):
            found.append(scene.id)
    return found


def encounters_of(session, scene):
    """Rencontres d'une scène, dans leur ordre : leur butin se prépare avec la scène (BU-8)."""
    rows = session.exec(select(Entity).where(Entity.universe_id == scene.universe_id, Entity.type == "encounter"))
    return sorted((row for row in rows if (row.data or {}).get("scene_id") == scene.id),
                  key=lambda row: ((row.data or {}).get("position", 0), row.id))


class PreparationMixin:
    """Méthodes de l'AccessService pour la préparation du scénario (mêmes contrôles d'acteur que les entités)."""

    # ---------- déclenchement automatique ----------
    def _prepare_after_entity(self, session, entity):
        if entity.type == "scene":
            enqueue(session, entity.universe_id, entity.id)
        elif entity.type in ("npc", "location", "act", "scenario"):
            for scene_id in scenes_using(session, entity.universe_id, entity):
                enqueue(session, entity.universe_id, scene_id, "dependency")
        elif entity.type == "encounter" and (entity.data or {}).get("scene_id"):
            enqueue(session, entity.universe_id, entity.data["scene_id"], "dependency")  # son butin se prépare avec la scène

    def _prepare_after_universe(self, session, universe_id):
        """L'univers (nom, description) entre dans toutes les préparations : son stock et toutes ses scènes repassent en
        file. L'agent compare ses empreintes et n'appelle le modèle que pour ce qui a vraiment changé."""
        enqueue(session, universe_id, universe_id)
        for scene_id in session.exec(select(Entity.id).where(Entity.universe_id == universe_id, Entity.type == "scene")).all():
            enqueue(session, universe_id, scene_id, "dependency")

    def _forget_entity(self, session, universe_id, entity):
        """Entité supprimée : ses éléments préparés (scène), sa marque d'improvisation et son suivi d'usage partent avec."""
        if current_version_in_session(session) < 11:
            return
        if entity.type == "scene":
            for element in session.exec(select(PreparedElement).where(PreparedElement.universe_id == universe_id,
                                                                      PreparedElement.owner_id == entity.id)):
                session.delete(element)
            request = session.get(PreparationRequest, (universe_id, entity.id))
            if request is not None:
                session.delete(request)
        if entity.type == "encounter" and (entity.data or {}).get("scene_id"):
            enqueue(session, universe_id, entity.data["scene_id"], "dependency")  # l'agent retire son butin
        mark = session.get(Improvisation, (universe_id, entity.id))
        if mark is not None:
            session.delete(mark)
        for usage in session.exec(select(ScenarioUsage).where(ScenarioUsage.universe_id == universe_id).where(
                (ScenarioUsage.resource_id == entity.id) | (ScenarioUsage.scenario_id == entity.id))):
            session.delete(usage)

    # ---------- agent de préparation (scope de service codex:prepare) ----------
    def _preparer(self, actor):
        self._actor(actor, "prepare")
        if actor.token_use != "service":
            raise DomainError("forbidden")  # l'agent de préparation est un service ; un humain corrige, il ne « prépare » pas

    def _owner_entity(self, session, universe_id, owner_id):
        """Rattachement d'un élément : une scène de l'univers, ou l'univers lui-même (stock de textes d'attente)."""
        if not isinstance(owner_id, str) or not re.fullmatch(rf"{SLUG}/{SLUG}", owner_id):
            raise DomainError("validation_error")
        if owner_id == universe_id:
            return None
        entity = session.get(Entity, {"id": owner_id, "universe_id": universe_id})
        if entity is None or entity.type != "scene":
            raise DomainError("not_found")
        return entity

    def _loot_anchor(self, session, universe_id, scene, key):
        """Butin préparé d'une scène (BU-8) : une de ses rencontres, son lieu, ou une cachette numérotée."""
        loot_schema(session)
        if key.startswith("encounter/"):
            encounter = session.get(Entity, {"id": key, "universe_id": universe_id})
            ok = encounter is not None and encounter.type == "encounter" and (encounter.data or {}).get("scene_id") == scene.id
        elif key.startswith("location/"):
            ok = (scene.data or {}).get("location_id") == key
        else:
            ok = key.isdigit()
        if not ok:
            raise DomainError("validation_error")

    def preparation_queue(self, actor, *, limit=20, offset=0):
        """Scènes et univers à (re)préparer, du plus ancien au plus récent."""
        self._preparer(actor)
        with self.repository.transaction() as session:
            prepared_schema(session)
            rows = session.exec(select(PreparationRequest).where(
                PreparationRequest.requested_revision > PreparationRequest.processed_revision).order_by(
                PreparationRequest.requested_at, PreparationRequest.universe_id, PreparationRequest.owner_id)).all()
            values = [{"universe_id": row.universe_id, "owner_id": row.owner_id, "revision": row.requested_revision,
                       "reason": row.reason, "requested_at": iso(row.requested_at)} for row in rows]
            return self._page(values, limit, offset, "en")

    def preparation_material(self, actor, universe_id, owner_id):
        """Tout ce dont l'agent a besoin pour préparer une scène (vue MJ complète) ou le stock de l'univers."""
        self._preparer(actor)
        with self.repository.transaction() as session:
            prepared_schema(session)
            universe = self.repository._universe(session, universe_id)
            scene = self._owner_entity(session, universe_id, owner_id)
            request = session.get(PreparationRequest, (universe_id, owner_id))
            elements = session.exec(select(PreparedElement).where(PreparedElement.universe_id == universe_id,
                PreparedElement.owner_id == owner_id).order_by(PreparedElement.kind, PreparedElement.position, PreparedElement.key))
            result = {"universe": {"id": universe.id, "edition_id": universe.edition_id, "name": universe.name,
                                   "description": universe.description},
                      "owner_id": owner_id, "request_revision": request.requested_revision if request else 0,
                      "scene": None, "location": None, "npcs": [], "encounters": [], "act": None, "scenario": None,
                      "elements": [view(element) for element in elements]}
            if scene is not None:
                get = lambda entity_id: session.get(Entity, {"id": entity_id, "universe_id": universe_id}) if entity_id else None
                act = get(scene.data.get("act_id"))
                result.update(scene=entity_material(scene), location=entity_material(get(scene.data.get("location_id"))),
                              npcs=[entity_material(get(npc_id)) for npc_id in scene.data.get("npc_ids", []) if get(npc_id)],
                              act=entity_material(act),
                              encounters=[entity_material(row) for row in encounters_of(session, scene)],
                              scenario=entity_material(get(act.data.get("scenario_id")) if act is not None else None))
                # Carte qui place le lieu de la scène (Cartes 3D, lot 3) : sans elle, la préparation écrit une 2D de secours.
                place = result["location"] and current_version_in_session(session) >= 23 and session.exec(
                    select(MapPlace.map_id).join(UniverseMap, (UniverseMap.universe_id == MapPlace.universe_id)
                                                 & (UniverseMap.id == MapPlace.map_id))
                    .where(MapPlace.universe_id == universe_id, MapPlace.location_id == result["location"]["id"],
                           UniverseMap.level == "place")).first()
                result["location_map"] = place or None
                # Voix confirmées des PNJ présents (identité des PNJ) : leurs répliques s'enregistrent avec elles.
                result["identities"] = {npc_id: self._identity_material(session, universe_id, npc_id)
                                        for npc_id in scene.data.get("npc_ids", []) if get(npc_id)}
                if current_version_in_session(session) >= 24:
                    # Bibliothèque musicale de l'univers (Musique générée, lot 2) : chercher avant de demander (lot 3).
                    from .music import library
                    result["music"] = library(session, universe_id)
            return result

    def _propose_themes(self, session, actor, universe_id, scene, themes):
        """Thèmes sensibles proposés pour le scénario de la scène (GF-5), réunis avec ceux des autres scènes dans
        `proposed_sensitive_themes`. Jamais dans la déclaration du créateur (`sensitive_themes`) : dès qu'elle existe,
        la proposition est ignorée (`kept`). Écrit sans provenance « IA » (la protection des textes du créateur reste)
        et sans relancer la préparation des scènes."""
        if session.get(UniverseVersion, universe_id) is not None:
            raise DomainError("not_found")  # la préparation ne vise que l'univers de base
        act = session.get(Entity, {"id": scene.data.get("act_id"), "universe_id": universe_id})
        scenario = session.get(Entity, {"id": (act.data or {}).get("scenario_id"), "universe_id": universe_id}) if act else None
        if scenario is None:
            return None
        data = scenario.data or {}
        if "sensitive_themes" in data:
            return "kept"
        known = set(data.get("proposed_sensitive_themes") or []) | set(themes)
        union = [theme for theme in SENSITIVE_THEMES if theme in known]
        if union == data.get("proposed_sensitive_themes"):
            return "unchanged"
        before = snapshot(scenario)
        scenario.data = {**data, "proposed_sensitive_themes": union}
        scenario.revision += 1
        scenario.updated_at = utc_now()
        session.add(scenario)
        self.repository._enqueue_index(session, scenario)
        self.repository._journal(session, universe_id, scenario, "update", before)
        return "proposed"

    def store_prepared_elements(self, actor, universe_id, owner_id, submit: PreparationSubmit):
        """Enregistre ce que l'agent a préparé. Un élément corrigé à la main n'est jamais réécrit ni retiré (PS-6)."""
        self._preparer(actor)
        submit = PreparationSubmit.model_validate(submit.model_dump())
        for value in submit.elements:
            bounded({"text": value.text.model_dump() if value.text else None, "data": value.data, "media": value.media})
        with self.repository.transaction() as session:
            prepared_schema(session)
            self.repository._universe(session, universe_id)
            scene = self._owner_entity(session, universe_id, owner_id)
            allowed = SCENE_KINDS if scene is not None else UNIVERSE_KINDS
            report = {"owner_id": owner_id, "written": [], "unchanged": [], "skipped_corrected": [], "retired": [],
                      "pending": False, "sensitive_themes": None}
            if submit.sensitive_themes is not None:
                if scene is None:
                    raise DomainError("validation_error")
                report["sensitive_themes"] = self._propose_themes(session, actor, universe_id, scene, submit.sensitive_themes)
            generator = submit.generator.model_dump() if submit.generator else None
            for value in submit.elements:
                if value.kind not in allowed:
                    raise DomainError("validation_error")
                if value.kind == "loot" or value.kind == "image" and value.key.startswith("encounter/"):
                    self._loot_anchor(session, universe_id, scene, value.key)
                elif value.kind == "merchant":
                    loot_schema(session, "merchant")
                ident = element_id(owner_id, value.kind, value.key)
                row = session.get(PreparedElement, (ident, universe_id))
                if row is not None and row.corrected:
                    report["skipped_corrected"].append(ident)
                    continue
                if row is not None and row.improvised_session is not None:
                    raise DomainError("conflict")  # un élément improvisé n'appartient pas au plan de préparation
                fields = {"position": value.position, "npc_id": value.npc_id,
                          "text": value.text.model_dump(exclude_none=True) if value.text else None,
                          # Un butin « à revoir » sans contenu antérieur (sortie manquante, échec du modèle) reste vide.
                          "data": value.data if value.status == "error" and not value.data else loot_data(value.kind, value.data),
                          "media": value.media, "origin": value.origin,
                          "license": value.license.model_dump(exclude_none=True) if value.license else None,
                          "status": value.status, "error_code": value.error_code, "source_hash": value.source_hash}
                if row is not None and all(getattr(row, name) == child for name, child in fields.items()):
                    report["unchanged"].append(ident)
                    continue
                if row is None:
                    row = PreparedElement(id=ident, universe_id=universe_id, owner_id=owner_id, kind=value.kind, key=value.key,
                                          author_sub=actor.sub, **fields)
                else:
                    for name, child in fields.items():
                        setattr(row, name, child)
                    row.revision += 1
                    row.updated_at = utc_now()
                row.author_sub, row.generator = actor.sub, generator
                session.add(row)
                report["written"].append(ident)
            for ref in submit.retire:
                ident = element_id(owner_id, ref.kind, ref.key)
                row = session.get(PreparedElement, (ident, universe_id))
                if row is None or row.improvised_session is not None:
                    continue
                if row.corrected:
                    report["skipped_corrected"].append(ident)
                    continue
                session.delete(row)
                report["retired"].append(ident)
            request = session.get(PreparationRequest, (universe_id, owner_id))
            if request is not None:
                if submit.request_revision == 0:
                    request.requested_at = utc_now()  # échec de l'agent : la demande repasse en fin de file
                    session.add(request)
                if submit.request_revision > request.processed_revision:
                    request.processed_revision = min(submit.request_revision, request.requested_revision)
                    request.processed_at = utc_now()
                    session.add(request)
                report["pending"] = request.requested_revision > request.processed_revision
            session.flush()
            return report

    # ---------- créateur et MJ (vue MJ complète) ----------
    def _element(self, session, universe_id, element_id_):
        if not isinstance(element_id_, str) or not re.fullmatch(rf"prepared/{SLUG}", element_id_):
            raise DomainError("validation_error")
        row = session.get(PreparedElement, (element_id_, universe_id))
        if row is None:
            raise DomainError("not_found")
        return row

    def _element_of(self: Any, session, universe_id, campaign_ref, element_id_):
        """L'élément de la base, sinon celui de la version de la campagne (marchand de la créatrice, improvisation)."""
        version = self._route(universe_id, campaign_ref)
        if version != universe_id and isinstance(element_id_, str) and session.get(PreparedElement, (element_id_, universe_id)) is None:
            return self._element(session, version, element_id_)
        return self._element(session, universe_id, element_id_)

    def _shown(self: Any, row, universe_id):
        """Vue d'un élément de la version de la campagne, sous l'identifiant de l'univers de base."""
        return self._unroute(view(row), row.universe_id, universe_id)

    def list_prepared_elements(self, actor, universe_id, *, campaign_ref=None, owner_id=None, kind=None, status=None,
                               improvised=None, limit=50, offset=0):
        """`status` : in_progress, ready, error, ou corrected (corrigés à la main)."""
        self._actor(actor, "read")
        if kind is not None and kind not in KINDS or status is not None and status not in (*STATUSES, "corrected"):
            raise DomainError("validation_error")
        if improvised is not None and type(improvised) is not bool:
            raise DomainError("validation_error")
        version = self._route(universe_id, campaign_ref)  # improvisations en direct de la campagne (lot 6)
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            query = select(PreparedElement).where(PreparedElement.universe_id == universe_id)
            if owner_id is not None:
                query = query.where(PreparedElement.owner_id == owner_id)
            if kind is not None:
                query = query.where(PreparedElement.kind == kind)
            if status == "corrected":
                query = query.where(PreparedElement.corrected == True)  # noqa: E712 - expression SQL
            elif status is not None:
                query = query.where(PreparedElement.status == status)
            if improvised is not None:
                query = query.where(PreparedElement.improvised_session.is_not(None) if improvised
                                    else PreparedElement.improvised_session.is_(None))
            values = [view(row) for row in session.exec(query)]
            if version != universe_id:
                live = select(PreparedElement).where(PreparedElement.universe_id == version)
                if owner_id is not None:
                    live = live.where(PreparedElement.owner_id == (version if owner_id == universe_id else owner_id))
                if kind is not None:
                    live = live.where(PreparedElement.kind == kind)
                for row in session.exec(live):  # improvisations en direct et marchands de la créatrice, propres à la campagne
                    if improvised is not None and (row.improvised_session is not None) != improvised:
                        continue
                    if status == "corrected" and not row.corrected or status in STATUSES and row.status != status:
                        continue
                    values.append(self._unroute(view(row), version, universe_id))
            values.sort(key=lambda item: (item["owner_id"], item["kind"], item["position"], item["key"]))
            return self._page(values, limit, offset, "en")

    def get_prepared_element(self, actor, universe_id, element_id_, *, campaign_ref=None):
        self._actor(actor, "read")
        version = self._route(universe_id, campaign_ref)
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            if version != universe_id and session.get(PreparedElement, (element_id_, universe_id)) is None:
                return self._unroute(view(self._element(session, version, element_id_)), version, universe_id)
            return view(self._element(session, universe_id, element_id_))

    def correct_prepared_element(self, actor, universe_id, element_id_, patch: PreparedCorrection, *, campaign_ref=None):
        """Correction à la main (non bloquante, pendant ou après la génération) : l'élément est verrouillé (PS-5, PS-6)."""
        self._actor(actor, "write")
        patch = PreparedCorrection.model_validate(patch.model_dump())
        bounded({"text": patch.text.model_dump() if patch.text else None, "data": patch.data, "media": patch.media})
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = self._element_of(session, universe_id, campaign_ref, element_id_)
            if row.revision != patch.expected_revision:
                raise DomainError("conflict")
            if patch.text is not None:
                text = patch.text.model_dump(exclude_none=True)
                if row.kind in SPOKEN_KINDS and patch.media is None and text != row.text:
                    row.media = None  # la voix enregistrée ne dit plus ce texte : la table le lira en direct
                row.text = text
            if patch.data is not None:
                row.data = loot_data(row.kind, patch.data)
            if patch.media is not None:
                row.media = patch.media
            if row.improvised_session is None:
                row.origin = patch.origin
            row.license = patch.license.model_dump(exclude_none=True) if patch.license else None
            row.corrected, row.status, row.error_code = True, "ready", None
            row.author_sub = actor.sub
            row.revision += 1
            row.updated_at = utc_now()
            session.add(row)
            return self._shown(row, universe_id)

    def prepared_media_target(self, actor, universe_id, element_id_, expected_revision, mime, *, campaign_ref=None):
        """Avant l'envoi d'un fichier de remplacement à rpg-media : droit d'écriture, révision attendue, type d'élément et
        format. Rend (élément, type d'asset media). La correction elle-même revérifie la révision."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = self._element(session, universe_id, element_id_)
            if row.revision != expected_revision:
                raise DomainError("conflict")
            kind, mimes = REPLACEABLE.get(row.kind, (None, ()))
            if kind is None or mime not in mimes:
                raise DomainError("validation_error")
            return view(row), kind

    @routed
    def create_merchant(self: Any, actor, universe_id, value: MerchantCreate, *, campaign_ref=None):
        """Marchand préparé par la créatrice (BU-15) : élément de la scène, clé `<n>` (premier numéro libre), corrigé à la
        main dès sa création, donc jamais réécrit ni retiré par l'agent de préparation (PS-6). Écrit dans la version de la
        campagne quand `campaign_ref` en désigne une."""
        self._actor(actor, "write")
        value = MerchantCreate.model_validate(value.model_dump())
        data = bounded(loot_data("merchant", value.model_dump(exclude={"owner_id"})))
        with self.repository.transaction() as session:
            prepared_schema(session)
            loot_schema(session, "merchant")
            self._full(session, actor, universe_id, campaign_ref, "write")
            scene = session.get(Entity, {"id": value.owner_id, "universe_id": universe_id})
            if scene is None and not value.owner_id.startswith("universe/"):
                raise DomainError("not_found")
            if scene is None or scene.type != "scene":  # le stock de l'univers ne porte pas de marchand
                raise DomainError("validation_error")
            rows = session.exec(select(PreparedElement).where(
                PreparedElement.universe_id == universe_id, PreparedElement.owner_id == value.owner_id,
                PreparedElement.kind == "merchant")).all()
            taken = {row.key for row in rows}
            key = next((str(number) for number in range(1, 1000) if str(number) not in taken), None)
            if key is None:
                raise DomainError("validation_error")
            row = PreparedElement(id=element_id(value.owner_id, "merchant", key), universe_id=universe_id,
                                  owner_id=value.owner_id, kind="merchant", key=key, position=min(len(rows), MAX_POSITION),
                                  data=data, origin="creator", status="ready", corrected=True, author_sub=actor.sub)
            session.add(row)
            session.flush()
            return view(row)

    def delete_prepared_element(self: Any, actor, universe_id, element_id_, expected_revision, *, campaign_ref=None):
        """Suppression par la créatrice d'un marchand qu'elle a préparé ; les autres éléments se corrigent ou se regénèrent."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = self._element_of(session, universe_id, campaign_ref, element_id_)
            if row.kind != "merchant" or row.origin != "creator" or row.improvised_session is not None:
                raise DomainError("validation_error")
            if row.revision != expected_revision:
                raise DomainError("conflict")
            session.delete(row)

    def regenerate_prepared_element(self, actor, universe_id, element_id_, request: PreparedRegenerate, *, campaign_ref=None):
        """Seule voie de regénération d'un élément corrigé : la demande explicite du créateur (PS-6)."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = self._element_of(session, universe_id, campaign_ref, element_id_)
            if row.kind == "merchant" and row.origin == "creator":
                raise DomainError("validation_error")  # le marchand de la créatrice n'a pas de matière d'IA à refaire
            if row.revision != request.expected_revision or row.improvised_session is not None:
                raise DomainError("conflict")
            row.corrected, row.status, row.error_code, row.source_hash = False, "in_progress", None, None
            row.author_sub = actor.sub
            row.revision += 1
            row.updated_at = utc_now()
            session.add(row)
            enqueue(session, universe_id, row.owner_id, "regenerate")
            return view(row)

    def preparation_progress(self, actor, universe_id, *, scenario_id=None, campaign_ref=None):
        """Avancement par scène pour le Studio : `todo` (à faire), `in_progress` (en cours), `ready` (prête),
        `review` (à revoir : au moins un élément en erreur)."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            entities = {row.id: row for row in session.exec(select(Entity).where(Entity.universe_id == universe_id))}
            if scenario_id is not None and (scenario_id not in entities or entities[scenario_id].type != "scenario"):
                raise DomainError("not_found")
            acts = {key for key, row in entities.items() if row.type == "act" and row.data.get("scenario_id") == scenario_id}
            scenes = sorted((row for row in entities.values() if row.type == "scene" and (
                scenario_id is None or row.data.get("act_id") in acts)), key=lambda row: (row.data.get("act_id"), row.data.get("position", 0), row.id))
            elements = {}
            for row in session.exec(select(PreparedElement).where(PreparedElement.universe_id == universe_id,
                                                                  PreparedElement.improvised_session.is_(None))):
                elements.setdefault(row.owner_id, []).append(row)
            requests = {row.owner_id: row for row in session.exec(select(PreparationRequest).where(
                PreparationRequest.universe_id == universe_id))}

            def state(owner_id):
                rows = elements.get(owner_id, [])
                request = requests.get(owner_id)
                pending = request is not None and request.requested_revision > request.processed_revision
                counts = {}
                for row in rows:
                    counts[row.kind] = counts.get(row.kind, 0) + 1
                if any(row.status == "error" for row in rows):
                    value = "review"
                elif not rows:
                    value = "todo"
                elif pending or any(row.status == "in_progress" for row in rows):
                    value = "in_progress"
                else:
                    value = "ready"
                return {"owner_id": owner_id, "state": value, "pending": pending, "counts": counts,
                        "corrected": sum(row.corrected for row in rows), "errors": sum(row.status == "error" for row in rows)}

            items = [state(scene.id) for scene in scenes]
            totals = {}
            for item in items:
                totals[item["state"]] = totals.get(item["state"], 0) + 1
            return {"universe_id": universe_id, "scenario_id": scenario_id, "scenes": items,
                    "universe_stock": state(universe_id), "totals": totals}

    # ---------- improvisation en partie (PS-12, PS-13) ----------
    def _in_campaign(self, session, actor, universe_id, campaign_ref, operation):
        if campaign_ref is None:
            raise DomainError("validation_error")  # une improvisation vient toujours d'une partie
        return self._full(session, actor, universe_id, campaign_ref, operation)

    @routed
    def add_improvised_element(self, actor, universe_id, value: ImprovisedElementCreate, *, campaign_ref=None):
        """Écrit dans la version de la campagne quand elle en a une : ni la base ni une autre campagne ne le voient."""
        self._actor(actor, "write")
        value = ImprovisedElementCreate.model_validate(value.model_dump())
        bind(session_id=value.session_ref)  # partie d'origine, dans le contexte de l'action (journaux)
        if value.owner_id == self._public_universe(universe_id):
            value = value.model_copy(update={"owner_id": universe_id})  # stock de l'univers de la version
        bounded({"text": value.text.model_dump() if value.text else None, "data": value.data, "media": value.media})
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._in_campaign(session, actor, universe_id, campaign_ref, "write")
            scene = self._owner_entity(session, universe_id, value.owner_id)
            if value.kind in ELEMENT_DATA and scene is None:
                raise DomainError("validation_error")  # butin et marchand appartiennent à une scène, pas au stock de l'univers
            if value.kind in ELEMENT_DATA:
                loot_schema(session, value.kind)
            key = value.key or "live-" + uuid.uuid4().hex[:12]
            data = loot_data(value.kind, value.data)
            text = value.text.model_dump(exclude_none=True) if value.text else None
            existing = session.get(PreparedElement, (element_id(value.owner_id, value.kind, key), universe_id))
            if existing is not None:
                if (existing.improvised_session, existing.npc_id, existing.text, existing.data, existing.media) != (
                        value.session_ref, value.npc_id, text, data, value.media):
                    raise DomainError("conflict")
                return view(existing)
            position = len(session.exec(select(PreparedElement.id).where(PreparedElement.universe_id == universe_id,
                PreparedElement.owner_id == value.owner_id, PreparedElement.kind == value.kind)).all())
            row = PreparedElement(id=element_id(value.owner_id, value.kind, key), universe_id=universe_id,
                                  owner_id=value.owner_id, kind=value.kind, key=key, position=min(position, MAX_POSITION),
                                  npc_id=value.npc_id, text=text, data=data, media=value.media, origin="improvised", status="ready",
                                  author_sub=actor.sub, improvised_session=value.session_ref, improvised_by=value.author_kind)
            session.add(row)
            session.flush()
            return view(row)

    @routed
    def mark_improvised(self, actor, universe_id, mark: ImprovisationMark, *, campaign_ref=None):
        """Marque une entité inventée en partie (PNJ, lieu, scène…) « improvisé en partie », avec sa session d'origine."""
        self._actor(actor, "write")
        mark = ImprovisationMark.model_validate(mark.model_dump())
        bind(session_id=mark.session_ref)
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._in_campaign(session, actor, universe_id, campaign_ref, "write")
            if session.get(Entity, {"id": mark.resource_id, "universe_id": universe_id}) is None:
                raise DomainError("not_found")
            row = session.get(Improvisation, (universe_id, mark.resource_id))
            if row is not None:
                return mark_view(row)  # la première session d'origine fait foi
            row = Improvisation(universe_id=universe_id, resource_id=mark.resource_id, campaign_ref=campaign_ref,
                                session_ref=mark.session_ref, author_kind=mark.author_kind, author_sub=actor.sub)
            session.add(row)
            session.flush()
            return mark_view(row)

    @routed
    def unmark_improvised(self, actor, universe_id, resource_id, *, campaign_ref=None):
        """Le créateur a trié l'improvisation : elle devient un élément ordinaire de l'univers."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = session.get(Improvisation, (universe_id, resource_id))
            if row is None:
                raise DomainError("not_found")
            session.delete(row)

    @routed
    def list_improvisations(self, actor, universe_id, *, campaign_ref=None, session_ref=None, limit=50, offset=0):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            query = select(Improvisation).where(Improvisation.universe_id == universe_id)
            if session_ref is not None:
                query = query.where(Improvisation.session_ref == session_ref)
            rows = session.exec(query.order_by(Improvisation.created_at, Improvisation.resource_id))
            return self._page([mark_view(row) for row in rows], limit, offset, "en")

    def _improvised_ids(self, session, universe_id):
        if current_version_in_session(session) < 11:
            return set()
        return set(session.exec(select(Improvisation.resource_id).where(Improvisation.universe_id == universe_id)).all())

    def _public_universe(self, universe_id):
        with self.repository.transaction() as session:
            return self._prepared_universe(session, universe_id)

    def _prepared_universe(self, session, universe_id):
        """Les éléments préparés appartiennent à l'univers de base, même pour une campagne servie par sa version."""
        version = self._version_of(session, universe_id)
        return version.base_id if version is not None else universe_id

    # ---------- ce qui arrive bientôt (CDC Accès rapide aux tables, lot 5 : ART-14, ART-15, ART-17) ----------
    @routed
    def upcoming(self, actor, universe_id, scene_id, *, campaign_ref=None, depth=1):
        """Scènes proches du groupe : la scène en cours (distance 0) et ses suites jusqu'à `depth`, par ses issues écrites,
        sinon la scène suivante de son acte. Pour chacune : PNJ, rencontres et éléments préparés, ce qui est prêt et ce
        que les joueurs de cette campagne n'ont pas encore vu (`secret`). Vue MJ complète, jamais projetée aux joueurs."""
        self._actor(actor, "read")
        if type(depth) is not int or not 0 <= depth <= MAX_UPCOMING_DEPTH:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._in_campaign(session, actor, universe_id, campaign_ref, "read")
            start = session.get(Entity, {"id": scene_id, "universe_id": universe_id}) if isinstance(scene_id, str) else None
            if start is None or start.type != "scene":
                raise DomainError("not_found")
            entities = {row.id: row for row in session.exec(select(Entity).where(Entity.universe_id == universe_id))}
            horizon, frontier = {scene_id: 0}, [scene_id]
            for distance in range(1, depth + 1):
                frontier = [nxt for current in frontier for nxt in self._next_scenes(entities, entities[current])
                            if nxt not in horizon]
                for nxt in frontier:
                    horizon.setdefault(nxt, distance)
            base = self._prepared_universe(session, universe_id)
            secret = lambda row: self._revealed(session, universe_id, campaign_ref, row) is None
            scenes = []
            for current, distance in horizon.items():
                scene = entities[current]
                elements = list(session.exec(select(PreparedElement).where(
                    PreparedElement.universe_id.in_({base, universe_id}), PreparedElement.owner_id == current).order_by(
                    PreparedElement.kind, PreparedElement.position, PreparedElement.key)))
                npcs = [entities[npc] for npc in scene.data.get("npc_ids", []) if npc in entities]
                scenes.append({
                    "id": current, "distance": distance, "secret": secret(scene),
                    "location_id": scene.data.get("location_id"),
                    "prepared": [{"id": row.id, "kind": row.kind, "key": row.key, "npc_id": row.npc_id, "status": row.status,
                                  "ready": element_ready(row), "media": (row.media or {}).get("assets", []),
                                  "corrected": row.corrected, "improvised": row.improvised_session is not None}
                                 for row in elements],
                    "npcs": [{"id": npc.id, "secret": secret(npc), **self._faces(session, base, npc.id)} for npc in npcs],
                    "encounters": [{"id": row.id, "secret": secret(row),
                                    "battlemap": next((e.id for e in elements if e.kind == "image" and e.key == row.id), None),
                                    "creatures": [self._creature(session, base, creature)
                                                  for creature in row.data.get("creatures", [])]}
                                   for row in encounters_of(session, scene)]})
            return {"universe_id": universe_id, "campaign_ref": campaign_ref, "scene_id": scene_id, "depth": depth,
                    "scenes": scenes}

    @staticmethod
    def _next_scenes(entities, scene):
        """Suites d'une scène : ses issues écrites, sinon la scène suivante de son acte."""
        issues = [issue.get("next_scene_id") for issue in scene.data.get("issues") or []]
        found = [nxt for nxt in dict.fromkeys(issues) if nxt in entities and entities[nxt].type == "scene"]
        if found or issues:
            return found
        act = scene.data.get("act_id")
        siblings = sorted((row for row in entities.values() if row.type == "scene" and row.data.get("act_id") == act),
                          key=lambda row: (row.data.get("position", 0), row.id))
        after = [row.id for row in siblings if (row.data.get("position", 0), row.id) > (scene.data.get("position", 0), scene.id)]
        return after[:1]

    def _faces(self, session, base, owner_id):
        """Portrait, voix et cri que la table utilisera (identité des PNJ : celui du PNJ, sinon de son type confirmé)."""
        identity = self._identity_material(session, base, owner_id) or {}
        effective = identity.get("effective") or {}
        return {facet: (effective.get(facet) or {}).get("asset_ref") for facet in ("portrait", "voice", "cry")}

    def _creature(self, session, base, creature):
        ref = (creature.get("rules_ref") or {}).get("ref") or ""
        type_id = "monster/" + ref.split("/", 1)[1] if ref.startswith("rules:monster/") else None
        faces = self._faces(session, base, creature.get("npc_id") or type_id) if (creature.get("npc_id") or type_id) else {
            "portrait": None, "voice": None, "cry": None}
        return {"type_id": type_id, "count": creature.get("count", 1), "npc_id": creature.get("npc_id"), **faces}

    # ---------- suivi d'usage par scénario (PS-15) ----------
    @routed
    def record_usage(self, actor, universe_id, record: UsageRecord, *, campaign_ref=None):
        """La table (ou le MJ) note les éléments joués dans le scénario en cours de cette campagne."""
        self._actor(actor, "write")
        record = UsageRecord.model_validate(record.model_dump())
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._in_campaign(session, actor, universe_id, campaign_ref, "write")
            scenario = session.get(Entity, {"id": record.scenario_id, "universe_id": universe_id})
            if scenario is None or scenario.type != "scenario":
                raise DomainError("not_found")
            prepared = self._prepared_universe(session, universe_id)
            for resource_id in dict.fromkeys(record.resource_ids):
                known = (session.get(Entity, {"id": resource_id, "universe_id": universe_id}) is not None
                         or session.get(PreparedElement, (resource_id, prepared)) is not None
                         or session.get(PreparedElement, (resource_id, universe_id)) is not None)  # ajout en direct
                if not known:
                    raise DomainError("not_found")
                row = session.get(ScenarioUsage, (universe_id, campaign_ref, record.scenario_id, resource_id))
                if row is None:
                    row = ScenarioUsage(universe_id=universe_id, campaign_ref=campaign_ref, scenario_id=record.scenario_id,
                                        resource_id=resource_id, used_by=actor.sub)
                else:
                    row.uses += 1
                    row.used_by, row.last_used_at = actor.sub, utc_now()
                session.add(row)
            session.flush()
            return self._usage(session, universe_id, campaign_ref, record.scenario_id, "en")

    @routed
    def scenario_usage(self, actor, universe_id, scenario_id, *, campaign_ref=None, lang="en"):
        """Éléments utilisés et inutilisés de l'univers pour ce scénario de cette campagne (suggestions hors scénario)."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            prepared_schema(session)
            self._in_campaign(session, actor, universe_id, campaign_ref, "read")
            scenario = session.get(Entity, {"id": scenario_id, "universe_id": universe_id})
            if scenario is None or scenario.type != "scenario":
                raise DomainError("not_found")
            return self._usage(session, universe_id, campaign_ref, scenario_id, lang)

    def _usage(self, session, universe_id, campaign_ref, scenario_id, lang):
        used = {row.resource_id: row for row in session.exec(select(ScenarioUsage).where(
            ScenarioUsage.universe_id == universe_id, ScenarioUsage.campaign_ref == campaign_ref,
            ScenarioUsage.scenario_id == scenario_id))}
        entities = list(session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id)))
        acts = {row.id for row in entities if row.type == "act" and row.data.get("scenario_id") == scenario_id}
        scenes = [row for row in entities if row.type == "scene" and row.data.get("act_id") in acts]
        in_scenario = {row.id for row in scenes}
        for row in scenes:
            in_scenario.update(row.data.get("npc_ids", []))
            if row.data.get("location_id"):
                in_scenario.add(row.data["location_id"])
        improvised = self._improvised_ids(session, universe_id)
        name = lambda row: (row.name or {}).get(lang) or (row.name or {}).get("en" if lang == "fr" else "fr")
        unused = {kind: [] for kind in USAGE_TYPES}
        for row in entities:
            if row.type in USAGE_TYPES and row.id not in used:
                unused[row.type].append({"id": row.id, "name": name(row), "in_scenario": row.id in in_scenario,
                                         "improvised": row.id in improvised})
        for values in unused.values():
            values.sort(key=lambda item: (not item["in_scenario"], item["id"]))
        prepared = session.exec(select(PreparedElement).where(
                PreparedElement.universe_id == self._prepared_universe(session, universe_id)).order_by(
            PreparedElement.owner_id, PreparedElement.kind, PreparedElement.position))
        unused_prepared = [row.id for row in prepared if row.owner_id in in_scenario and row.id not in used]
        return {"universe_id": universe_id, "campaign_ref": campaign_ref, "scenario_id": scenario_id,
                "used": [{"resource_id": row.resource_id, "uses": row.uses, "first_used_at": iso(row.first_used_at),
                          "last_used_at": iso(row.last_used_at)} for row in sorted(used.values(), key=lambda row: row.resource_id)],
                "unused": unused, "unused_prepared": unused_prepared}
