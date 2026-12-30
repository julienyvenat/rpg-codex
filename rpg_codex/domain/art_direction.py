"""Fiche « direction artistique » d'un univers (CDC « Direction artistique par univers », lot 0, DAU-1 à DAU-4).

Une partie par type de média : images, son, voix, interface. La partie « effets visuels » existait avant (EV-10) : elle se
lit ici et se modifie toujours dans domain/visual_effects.py. Les deux partagent la ligne et sa révision, que les médias
générés garderont (DAU-8). Une version de campagne a sa propre fiche, copiée à sa création comme le reste de son contenu ;
ses effets restent ceux de l'univers de base. Un joueur ne lit que l'interface : le reste peut trahir un lieu secret (§7).

Lot 2 (DAU-3, DAU-9 à DAU-11) : la tâche `art_direction` de la liste de tâches (domain/tasks.py) est mise en file à la
création de l'univers et à chaque modification importante de la fiche par le créateur. L'architecte de rpg-gm-agents
propose la fiche (`propose_art_direction`, scope `codex:prepare`) et rapporte la planche de référence dans le résultat de
la tâche, rendu ici dans la vue MJ seulement.
"""
from __future__ import annotations

import re

from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlmodel import select

from .identities import MediaRef
from .models import ArtDirection, CampaignUniverse, UniverseTask, UniverseVersion, utc_now
from .repository import DomainError, current_version_in_session
from .schemas import Localized, StrictModel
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
# Nom de police seul : il finira dans une règle CSS (lot 6, qui fixera la liste des polices libres, DAU-20).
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


class ArtDirectionProposal(StrictModel):
    """Fiche proposée par l'architecte (lot 2, DAU-3) : jamais les notes du MJ, qui restent celles du créateur."""
    images: ImagesPart = Field(default_factory=ImagesPart)
    sound: SoundPart = Field(default_factory=SoundPart)
    voice: VoicePart = Field(default_factory=VoicePart)
    interface: InterfacePart = Field(default_factory=InterfacePart)
    expected_revision: int | None = Field(default=None, ge=1)


EMPTY = ArtDirectionSet().model_dump()


def sheet(universe_id, row, effects_row):
    """Fiche complète ; une partie absente garde sa forme, vide : la charte commune s'applique."""
    style = style_view(effects_row)
    del style["revision"]
    parts = {part: (getattr(row, part) if row is not None else None) or EMPTY[part] for part in PARTS}
    return {"universe_id": universe_id, "status": (row.status if row is not None else None) or "none", **parts,
            "effects": style, "revision": row.revision if row is not None else None}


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
    """Une version de campagne part de la fiche de son origine (DAU-4), sans les effets, lus sur l'univers de base."""
    row = session.get(ArtDirection, origin_id)
    if row is not None and row.status is not None:
        session.add(ArtDirection(universe_id=target_id, status=row.status, updated_by=row.updated_by,
                                 **{part: getattr(row, part) for part in PARTS}))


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
            if mode != "full":
                return {"universe_id": universe_id, "interface": (row.interface if row else None) or EMPTY["interface"]}
            return {**sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id))),
                    "board": board(session, universe_id)}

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
            for part in PARTS:
                if part != "gm_notes":
                    setattr(row, part, values[part])
            session.add(row)
            session.flush()
            view = sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id)))
            del view["gm_notes"]  # l'architecte ne lit jamais les notes du MJ
            return {**view, "board": board(session, universe_id)}

    def art_direction_for_generation(self, actor, universe_id, *, campaign_ref=None):
        """Partie « images » et révision que rpg-media applique à chaque génération (lot 1, DAU-5 et DAU-8).

        Réservée à `service/media`, sans grant par univers : rien d'autre que les images ne sort, ni notes du MJ, ni son,
        ni voix. Avec `campaign_ref`, la fiche de la version de la campagne ; vide (version créée avant la fiche de
        base), celle de l'univers de base. `source` dit laquelle a été lue."""
        self._actor(actor, "read")
        if actor.token_use != "service" or actor.sub != MEDIA_SERVICE:
            raise DomainError("not_found")
        if campaign_ref is not None:
            self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            self.repository._universe(session, universe_id)
            if self._version_of(session, universe_id) is not None:
                raise DomainError("not_found")  # toujours l'univers de base, la version se trouve par la campagne
            row, source = session.get(ArtDirection, universe_id), "universe"
            if campaign_ref is not None:
                if session.get(CampaignUniverse, (campaign_ref, universe_id)) is None:
                    raise DomainError("not_found")
                version = session.exec(select(UniverseVersion).where(
                    UniverseVersion.base_id == universe_id, UniverseVersion.campaign_ref == campaign_ref)).first()
                own = session.get(ArtDirection, version.universe_id) if version is not None else None
                if own is not None and own.status is not None:
                    row, source = own, "campaign"
            filled = row is not None and row.status is not None
            return {"universe_id": universe_id, "campaign_ref": campaign_ref, "source": source,
                    "status": row.status if filled else "none", "revision": row.revision if filled else None,
                    "images": (row.images if filled else None) or EMPTY["images"]}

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
                    "board": board(session, universe_id)}
