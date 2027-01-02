"""Fiche « direction artistique » d'un univers (CDC « Direction artistique par univers », lot 0, DAU-1 à DAU-4).

Une partie par type de média : images, son, voix, interface. La partie « effets visuels » existait avant (EV-10) : elle se
lit ici et se modifie toujours dans domain/visual_effects.py. Les deux partagent la ligne et sa révision, que les médias
générés garderont (DAU-8). Une version de campagne a sa propre fiche, copiée à sa création comme le reste de son contenu ;
ses effets restent ceux de l'univers de base. Un joueur ne lit que l'interface : le reste peut trahir un lieu secret (§7).

Lot 2 (DAU-3, DAU-9 à DAU-11) : la tâche `art_direction` de la liste de tâches (domain/tasks.py) est mise en file à la
création de l'univers et à chaque modification importante de la fiche par le créateur. L'architecte de rpg-gm-agents
propose la fiche (`propose_art_direction`, scope `codex:prepare`) et rapporte la planche de référence dans le résultat de
la tâche, rendu ici dans la vue MJ seulement.

Lot 3 (DAU-12) : précision de style d'un PNJ, d'un lieu ou d'une scène, dans sa propre table (jamais dans les données de
l'élément, qu'un joueur lit une fois révélé). Vue MJ seulement ; rpg-media la reçoit avec la partie « images » quand il
génère l'élément (`subject_ref`). Une version de campagne a les siennes, copiées à sa création comme la fiche.

Lot 6 (DAU-17 à DAU-20) : l'accent écrit est vérifié et, au besoin, remplacé par sa teinte voisine conforme ; la police
des titres vient d'une liste fermée (domain/interface_theme.py). Chaque vue ajoute `theme`, tiré de l'interface seule, et
`…/art-direction/theme` le rend aux interfaces des parties (rpg-table, rpg-characters, rpg-hub).
"""
from __future__ import annotations

import re

from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlmodel import select

from .identities import MediaRef
from .interface_theme import TITLE_FONTS, conform, theme
from .models import ArtDirection, CampaignUniverse, Entity, StylePrecision, UniverseTask, UniverseVersion, utc_now
from .repository import DomainError, current_version_in_session
from .schemas import SLUG, Localized, StrictModel
from .preparation import iso
from .tasks import KIND_SCHEMA, request_task, state_of
from .versions import routed
from .visual_effects import Color, style_view

MAX_TEXT = 2000
PARTS = ("images", "sound", "voice", "interface", "gm_notes")
# Parties dont un changement par le créateur demande une nouvelle planche (DAU-11) : ce qu'elle montre.
BOARD_PARTS = ("images", "sound", "interface")
TASK = "art_direction"
# Fichiers de la planche (résultat rapporté par l'architecte) : un PNJ, un lieu, un objet, les versions de l'extrait musical.
BOARD_ITEM = re.compile(r"^(npc|place|item|music-[0-7])$")
ASSET_REF = re.compile(r"^media:asset/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# Seul compte qui lit la fiche pour générer (lot 1, DAU-5) : il n'en reçoit que la partie « images ».
MEDIA_SERVICE = "service/media"
# Interfaces qui lisent le thème d'une partie avec leur jeton de service, sans grant par univers (lot 6) : le thème seul.
THEME_SERVICES = ("service/table", "service/characters")
# Éléments qui prennent une précision de style (lot 3, DAU-12) : ceux dont rpg-media génère l'image.
PRECISION_ELEMENT = re.compile(rf"^(npc|location|scene)/{SLUG}$")
SUBJECT_REF = re.compile(rf"^codex:((?:npc|location|scene)/{SLUG})$")
# Nom de police seul : il finit dans une règle CSS. L'écriture du créateur n'admet que la liste du lot 6 (DAU-20).
FontName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]+(?: [A-Za-z0-9]+)*$", max_length=60)]


class StyleText(Localized):
    @model_validator(mode="after")
    def bounded(self):
        for value in (self.en, self.fr):
            if value is not None and not (value.strip() and len(value) <= MAX_TEXT):
                raise ValueError(f"A text must have 1 to {MAX_TEXT} characters")
        return self


class ImagesPart(StrictModel):
    """PNJ, portraits, scènes, objets et cartes ; les types de vue des cartes restent ceux de la charte (DAU-6)."""
    style: StyleText | None = None
    references: list[MediaRef] = Field(default_factory=list, max_length=8)
    palette: list[Color] = Field(default_factory=list, max_length=8)
    avoid: StyleText | None = None


class SoundPart(StrictModel):
    music: StyleText | None = None
    effects: StyleText | None = None


class VoicePart(StrictModel):
    tone: StyleText | None = None


class InterfacePart(StrictModel):
    """Accent et police des titres (DAU-17). Vide : ceux de la charte commune."""
    accent: Color | None = None
    title_font: FontName | None = None


class ArtDirectionSet(StrictModel):
    """Fiche entière, remplacée d'un bloc. `expected_revision` : absent tant que la fiche n'a pas de révision, sinon la
    révision lue. `proposed` : proposition de l'IA, qui n'écrase jamais une fiche modifiée à la main."""
    images: ImagesPart = Field(default_factory=ImagesPart)
    sound: SoundPart = Field(default_factory=SoundPart)
    voice: VoicePart = Field(default_factory=VoicePart)
    interface: InterfacePart = Field(default_factory=InterfacePart)
    gm_notes: StyleText | None = None
    proposed: bool = False
    expected_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def listed_font(self):
        if self.interface.title_font is not None and self.interface.title_font not in TITLE_FONTS:
            raise ValueError("title_font must be one of: " + ", ".join(TITLE_FONTS))
        return self


class ArtDirectionProposal(StrictModel):
    """Fiche proposée par l'architecte (lot 2, DAU-3) : jamais les notes du MJ, qui restent celles du créateur."""
    images: ImagesPart = Field(default_factory=ImagesPart)
    sound: SoundPart = Field(default_factory=SoundPart)
    voice: VoicePart = Field(default_factory=VoicePart)
    interface: InterfacePart = Field(default_factory=InterfacePart)
    expected_revision: int | None = Field(default=None, ge=1)


class StylePrecisionSet(StrictModel):
    """Précision d'un élément (lot 3) : `complete` s'ajoute à la partie « images » de la fiche, `replace` la remplace pour
    cet élément. `expected_revision` : absent pour une première précision, sinon la révision lue."""
    mode: Literal["complete", "replace"]
    text: StyleText
    expected_revision: int | None = Field(default=None, ge=1)


EMPTY = ArtDirectionSet().model_dump()


def conform_interface(values):
    """Accent remplacé par sa teinte voisine conforme (DAU-19), police hors liste retirée (proposition de l'IA) : ce qui
    a changé, pour la réponse de l'écriture (`adjusted`, absent si rien n'a changé)."""
    interface, adjusted = values["interface"], {}
    if interface.get("accent") is not None:
        applied, reasons = conform(interface["accent"])
        if reasons:
            adjusted["accent"] = {"requested": interface["accent"], "applied": applied, "reasons": reasons}
        interface["accent"] = applied
    if interface.get("title_font") is not None and interface["title_font"] not in TITLE_FONTS:
        adjusted["title_font"] = {"requested": interface["title_font"], "applied": None, "reasons": ["not_listed"]}
        interface["title_font"] = None
    return {"adjusted": adjusted} if adjusted else {}


def sheet(universe_id, row, effects_row):
    """Fiche complète ; une partie absente garde sa forme, vide : la charte commune s'applique."""
    style = style_view(effects_row)
    del style["revision"]
    parts = {part: (getattr(row, part) if row is not None else None) or EMPTY[part] for part in PARTS}
    return {"universe_id": universe_id, "status": (row.status if row is not None else None) or "none", **parts,
            "effects": style, "revision": row.revision if row is not None else None, "theme": theme(parts["interface"])}


def board(session, universe_id):
    """Planche de référence (DAU-9) : la tâche `art_direction` de l'univers de base et son résultat ; None sans tâche."""
    if current_version_in_session(session) < KIND_SCHEMA[TASK]:
        return None
    row = session.get(UniverseTask, (universe_id, TASK, universe_id))
    if row is None:
        return None
    return {"state": state_of(row), "error_code": row.error_code, "result": row.result,
            "updated_at": iso(row.updated_at)}


def copy_to_version(session, origin_id, target_id):
    """Une version de campagne part de la fiche de son origine (DAU-4), sans les effets, lus sur l'univers de base, et de
    ses précisions de style (lot 3)."""
    row = session.get(ArtDirection, origin_id)
    if row is not None and row.status is not None:
        session.add(ArtDirection(universe_id=target_id, status=row.status, updated_by=row.updated_by,
                                 **{part: getattr(row, part) for part in PARTS}))
    if current_version_in_session(session) >= 37:
        copy_precisions(session, origin_id, target_id)


def precision_view(universe_id, element_id, row):
    return {"universe_id": universe_id, "element_id": element_id, "mode": row.mode if row else None,
            "text": row.text if row else None, "revision": row.revision if row else None}


def copy_precisions(session, origin_id, target_id):
    """Une version de campagne part des précisions de son origine, puis les siennes évoluent seules (comme la fiche)."""
    for row in session.exec(select(StylePrecision).where(StylePrecision.universe_id == origin_id)):
        session.add(StylePrecision(**{**row.model_dump(), "universe_id": target_id}))


class ArtDirectionMixin:
    """Méthodes de l'AccessService pour la fiche « direction artistique »."""
    if TYPE_CHECKING:  # fournis par l'AccessService
        repository: Any
        _actor: Any
        _campaign: Any
        _context: Any
        _effects_base: Any
        _full: Any
        _preparer: Any
        _random_tables_material: Any
        _version_of: Any

    @routed
    def get_art_direction(self, actor, universe_id, *, campaign_ref=None):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            row = session.get(ArtDirection, universe_id)
            shown = theme(self._theme_interface(session, universe_id, row))
            if mode != "full":
                interface = (row.interface if row else None) or EMPTY["interface"]
                return {"universe_id": universe_id, "interface": interface, "theme": shown}
            return {**sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id))),
                    "board": board(session, universe_id), "theme": shown}

    def _theme_interface(self, session, universe_id, row):
        """Interface d'où vient le thème : celle de la fiche, ou de la base pour une version de campagne sans fiche remplie
        (même règle que `/theme` et `/generation`)."""
        if row is None or row.status is None:
            version = self._version_of(session, universe_id)
            if version is not None:
                row = session.get(ArtDirection, version.base_id)
        return row.interface if row is not None and row.status is not None else None

    @routed
    def art_direction_board_asset(self, actor, universe_id, item, *, campaign_ref=None):
        """Référence media d'un fichier de la planche (`npc`, `place`, `item`, `music-<n>`), vue MJ seulement."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            if mode != "full":
                raise DomainError("forbidden")
            result = (board(session, universe_id) or {}).get("result") or {}
            if not isinstance(item, str) or not BOARD_ITEM.match(item):
                raise DomainError("not_found")
            if item.startswith("music-"):
                assets = (result.get("music") or {}).get("assets") if isinstance(result.get("music"), dict) else None
                index = int(item.split("-")[1])
                ref = assets[index] if isinstance(assets, list) and index < len(assets) else None
            else:
                ref = result[item].get("asset") if isinstance(result.get(item), dict) else None
            if not isinstance(ref, str) or not ASSET_REF.match(ref):
                raise DomainError("not_found")
            return ref

    def _art_direction_material(self, session, universe_id):
        """Pour l'architecte : le lore (comme pour les tables aléatoires) et la fiche, sans les notes du MJ ni les effets."""
        row = session.get(ArtDirection, universe_id)
        filled = row is not None and row.status is not None
        current = {part: (getattr(row, part) if filled else None) or EMPTY[part] for part in PARTS if part != "gm_notes"}
        return {"lore": self._random_tables_material(session, universe_id)["lore"],
                "art_direction": {"status": row.status if filled else "none", "revision": row.revision if row else None,
                                  "updated_at": iso(row.updated_at) if filled else None, **current}}

    def propose_art_direction(self, actor, universe_id, value: ArtDirectionProposal):
        """Proposition de l'architecte (scope `codex:prepare`) : statut « proposée », notes du MJ gardées. Refusée
        (`conflict`) si le créateur a modifié la fiche : elle n'est jamais remplacée."""
        self._preparer(actor)
        value = ArtDirectionProposal.model_validate(value.model_dump())
        with self.repository.transaction() as session:
            self.repository._universe(session, universe_id)
            if self._version_of(session, universe_id) is not None:
                raise DomainError("not_found")  # une version de campagne n'a pas de tâches
            row = session.get(ArtDirection, universe_id)
            if (row.revision if row else None) != value.expected_revision or row is not None and row.status == "modified":
                raise DomainError("conflict")
            values = value.model_dump(mode="json")
            if row is None:
                row = ArtDirection(universe_id=universe_id, updated_by=actor.sub)
            else:
                row.revision += 1
                row.updated_at = utc_now()
                row.updated_by = actor.sub
            row.status = "proposed"
            adjusted = conform_interface(values)  # police hors liste : celle de la charte, la planche se fait quand même
            for part in PARTS:
                if part != "gm_notes":
                    setattr(row, part, values[part])
            session.add(row)
            session.flush()
            view = sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id)))
            del view["gm_notes"]  # l'architecte ne lit jamais les notes du MJ
            return {**view, "board": board(session, universe_id), **adjusted}

    def art_direction_for_generation(self, actor, universe_id, *, campaign_ref=None, subject_ref=None):
        """Partie « images » et révision que rpg-media applique à chaque génération (lot 1, DAU-5 et DAU-8).

        Réservée à `service/media`, sans grant par univers : rien d'autre que les images ne sort, ni notes du MJ, ni son,
        ni voix. Avec `campaign_ref`, la fiche de la version de la campagne ; vide (version créée avant la fiche de
        base), celle de l'univers de base. `source` dit laquelle a été lue.

        `subject_ref` (lot 3, `codex:npc|location|scene/<slug>`) : l'élément généré ; la réponse ajoute alors sa
        précision (`null` sans précision ou pour un élément inconnu), lue dans la version de la campagne s'il y en a une."""
        self._actor(actor, "read")
        if actor.token_use != "service" or actor.sub != MEDIA_SERVICE:
            raise DomainError("not_found")
        subject = SUBJECT_REF.match(subject_ref) if isinstance(subject_ref, str) else None
        if subject_ref is not None and subject is None:
            raise DomainError("validation_error")
        if campaign_ref is not None:
            self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            row, source, version = self._service_sheet(session, universe_id, campaign_ref)
            filled = row is not None and row.status is not None
            sheet_view = {"universe_id": universe_id, "campaign_ref": campaign_ref, "source": source,
                          "status": row.status if filled else "none", "revision": row.revision if filled else None,
                          "images": (row.images if filled else None) or EMPTY["images"]}
            if subject is None:
                return sheet_view
            # Les précisions de la version lui appartiennent dès sa création (copiées) : jamais de repli sur la base.
            holder, element_id = version.universe_id if version is not None else universe_id, subject.group(1)
            own_precision = session.get(StylePrecision, (holder, element_id)) \
                if session.get(Entity, {"id": element_id, "universe_id": holder}) is not None else None
            return {**sheet_view, "precision": None if own_precision is None else {
                "element_id": element_id, "mode": own_precision.mode, "revision": own_precision.revision,
                "text": own_precision.text}}

    def _service_sheet(self, session, universe_id, campaign_ref):
        """Fiche lue par un compte de service sans grant (media, interfaces) : `universe_id` est toujours l'univers de
        base ; avec `campaign_ref` (campagne liée), celle de la version de la campagne si elle en a une remplie.
        Rend (ligne, source, version)."""
        self.repository._universe(session, universe_id)
        if self._version_of(session, universe_id) is not None:
            raise DomainError("not_found")  # toujours l'univers de base, la version se trouve par la campagne
        row, source, version = session.get(ArtDirection, universe_id), "universe", None
        if campaign_ref is not None:
            if session.get(CampaignUniverse, (campaign_ref, universe_id)) is None:
                raise DomainError("not_found")
            version = session.exec(select(UniverseVersion).where(
                UniverseVersion.base_id == universe_id, UniverseVersion.campaign_ref == campaign_ref)).first()
            own = session.get(ArtDirection, version.universe_id) if version is not None else None
            if own is not None and own.status is not None:
                row, source = own, "campaign"
        return row, source, version

    def art_direction_theme(self, actor, universe_id, *, campaign_ref=None):
        """Thème d'une partie de l'univers (lot 6, DAU-17) : accent vérifié et police des titres, rien d'autre de la fiche.

        Tout lecteur de l'univers dans ce contexte (un joueur compris) ; `service/table` et `service/characters` le lisent
        sans grant, comme rpg-media la partie « images ». `universe_id` est l'univers de base ; avec `campaign_ref`, la
        fiche de la version de la campagne si elle en a une remplie, sinon celle de la base (même règle que
        `/generation`). Sans fiche ou fiche invalide : chaque valeur à `null`, la charte commune."""
        self._actor(actor, "read")
        if not (actor.token_use == "service" and actor.sub in THEME_SERVICES):
            self.get_art_direction(actor, universe_id, campaign_ref=campaign_ref)  # droits de lecture du lecteur
        if campaign_ref is not None:
            self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            # Même fiche pour tous les lecteurs d'une partie : une version de campagne sans fiche prend celle de la base,
            # comme pour rpg-media ; la table et le hub montrent donc le même thème.
            row, _, _ = self._service_sheet(session, universe_id, campaign_ref)
            interface = row.interface if row is not None and row.status is not None else None
        return {"universe_id": universe_id, "campaign_ref": campaign_ref, "theme": theme(interface)}

    # ---- précisions de style par élément (lot 3, DAU-12), vue MJ seulement ----
    def _precision_element(self, session, universe_id, element_id):
        if not isinstance(element_id, str) or not PRECISION_ELEMENT.match(element_id):
            raise DomainError("validation_error")
        self.repository._resource(session, Entity, universe_id, element_id)
        return session.get(StylePrecision, (universe_id, element_id))

    @routed
    def get_style_precision(self, actor, universe_id, element_id, *, campaign_ref=None):
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "read")
            return precision_view(universe_id, element_id, self._precision_element(session, universe_id, element_id))

    @routed
    def set_style_precision(self, actor, universe_id, element_id, value: StylePrecisionSet, *, campaign_ref=None):
        """N'en relance aucune génération : elle s'applique à la prochaine image de l'élément (le choix est au lot 4)."""
        value = StylePrecisionSet.model_validate(value.model_dump())
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = self._precision_element(session, universe_id, element_id)
            if (row.revision if row else None) != value.expected_revision:
                raise DomainError("conflict")
            text = value.text.model_dump(mode="json")
            if row is None:
                row = StylePrecision(universe_id=universe_id, element_id=element_id, mode=value.mode, text=text,
                                     updated_by=actor.sub)
            else:
                row.mode, row.text, row.updated_by = value.mode, text, actor.sub
                row.revision += 1
                row.updated_at = utc_now()
            session.add(row)
            session.flush()
            return precision_view(universe_id, element_id, row)

    @routed
    def delete_style_precision(self, actor, universe_id, element_id, *, expected_revision=None, campaign_ref=None):
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = self._precision_element(session, universe_id, element_id)
            if row is None:
                raise DomainError("not_found")
            if expected_revision is not None and row.revision != expected_revision:
                raise DomainError("conflict")
            session.delete(row)

    @routed
    def set_art_direction(self, actor, universe_id, value: ArtDirectionSet, *, campaign_ref=None):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._full(session, actor, universe_id, campaign_ref, "write")
            row = session.get(ArtDirection, universe_id)
            if (row.revision if row else None) != value.expected_revision:
                raise DomainError("conflict")
            status: Literal["proposed", "modified"] = "proposed" if value.proposed else "modified"
            if value.proposed and row is not None and row.status == "modified":
                raise DomainError("conflict")
            values = value.model_dump(mode="json")
            adjusted = conform_interface(values)
            before = {part: (getattr(row, part) if row is not None and row.status is not None else None) or EMPTY[part]
                      for part in BOARD_PARTS}
            if row is None:
                row = ArtDirection(universe_id=universe_id, updated_by=actor.sub)
            else:
                row.revision += 1
                row.updated_at = utc_now()
                row.updated_by = actor.sub
            row.status = status
            for part in PARTS:
                setattr(row, part, values[part])
            if any(before[part] != values[part] for part in BOARD_PARTS):
                # Nouvelle planche (DAU-11), aussi pour une proposition écrite ici par l'IA du créateur : l'architecte,
                # lui, propose par propose_art_direction et fait la planche dans la même tâche.
                request_task(session, universe_id, TASK, universe_id, "modified")
            session.add(row)
            session.flush()
            return {**sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id))),
                    "board": board(session, universe_id), **adjusted}
