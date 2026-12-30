"""Fiche « direction artistique » d'un univers (CDC « Direction artistique par univers », lot 0, DAU-1 à DAU-4).

Une partie par type de média : images, son, voix, interface. La partie « effets visuels » existait avant (EV-10) : elle se
lit ici et se modifie toujours dans domain/visual_effects.py. Les deux partagent la ligne et sa révision, que les médias
générés garderont (DAU-8). Une version de campagne a sa propre fiche, copiée à sa création comme le reste de son contenu ;
ses effets restent ceux de l'univers de base. Un joueur ne lit que l'interface : le reste peut trahir un lieu secret (§7).
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlmodel import select

from .identities import MediaRef
from .models import ArtDirection, CampaignUniverse, UniverseVersion, utc_now
from .repository import DomainError
from .schemas import Localized, StrictModel
from .versions import routed
from .visual_effects import Color, style_view

MAX_TEXT = 2000
PARTS = ("images", "sound", "voice", "interface", "gm_notes")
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


EMPTY = ArtDirectionSet().model_dump()


def sheet(universe_id, row, effects_row):
    """Fiche complète ; une partie absente garde sa forme, vide : la charte commune s'applique."""
    style = style_view(effects_row)
    del style["revision"]
    parts = {part: (getattr(row, part) if row is not None else None) or EMPTY[part] for part in PARTS}
    return {"universe_id": universe_id, "status": (row.status if row is not None else None) or "none", **parts,
            "effects": style, "revision": row.revision if row is not None else None}


def copy_to_version(session, origin_id, target_id):
    """Une version de campagne part de la fiche de son origine (DAU-4), sans les effets, lus sur l'univers de base."""
    row = session.get(ArtDirection, origin_id)
    if row is not None and row.status is not None:
        session.add(ArtDirection(universe_id=target_id, status=row.status, updated_by=row.updated_by,
                                 **{part: getattr(row, part) for part in PARTS}))


class ArtDirectionMixin:
    """Méthodes de l'AccessService pour la fiche « direction artistique »."""

    @routed
    def get_art_direction(self, actor, universe_id, *, campaign_ref=None):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            row = session.get(ArtDirection, universe_id)
            if mode != "full":
                return {"universe_id": universe_id, "interface": (row.interface if row else None) or EMPTY["interface"]}
            return sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id)))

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
            if row is None:
                row = ArtDirection(universe_id=universe_id, updated_by=actor.sub)
            else:
                row.revision += 1
                row.updated_at = utc_now()
                row.updated_by = actor.sub
            row.status = status
            for part in PARTS:
                setattr(row, part, values[part])
            session.add(row)
            session.flush()
            return sheet(universe_id, row, session.get(ArtDirection, self._effects_base(session, universe_id)))
