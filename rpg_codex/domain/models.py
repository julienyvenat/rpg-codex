from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Float, Integer, String, ForeignKeyConstraint, Index, JSON, LargeBinary, UniqueConstraint, text
from sqlmodel import Field, SQLModel

DEFAULT_WALL_HEIGHT = 3.0  # mètres : hauteur d'un mur sans réglage (CDC « Hauteur et altitude », HA-7)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Versioned(SQLModel):
    revision: int = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class SchemaVersion(SQLModel, table=True):
    __tablename__ = "codex_schema_version"
    version: int = Field(primary_key=True)
    applied_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class ReservedId(SQLModel, table=True):
    """Ids are unique per universe (never reused, even after deletion); a universe reserves itself under its own id."""
    __tablename__ = "codex_reserved_id"
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, max_length=200)
    deleted: bool = False


class Universe(Versioned, table=True):
    __tablename__ = "codex_universe"
    __table_args__ = (CheckConstraint("revision >= 1"),)
    id: str = Field(primary_key=True, max_length=200)
    owner_sub: str = Field(max_length=200)
    edition_id: str = Field(max_length=100)
    name: dict = Field(sa_column=Column(JSON, nullable=False))
    description: dict | None = Field(default=None, sa_column=Column(JSON))
    # Système de règles absent de la plateforme, nommé par le créateur (édition « text-only » seulement, migration 13).
    rules_system: str | None = Field(default=None, max_length=100)
    # Systèmes compatibles (SR-6), `edition_id` compris : la campagne en choisit un à sa création (migration 29).
    editions: list | None = Field(default=None, sa_column=Column(JSON))
    # Fiche de la bibliothèque publique (CDC « Partage d'univers », PU-22, migration 32) : genres et illustration
    # (`media:asset/<uuid>`), posés par le créateur.
    genre: list | None = Field(default=None, sa_column=Column(JSON))
    cover: str | None = Field(default=None, max_length=60)



class TextOnlyWait(SQLModel, table=True):  # type: ignore[call-arg]
    """Univers de base en texte seul qui attend son système (SR-9) : depuis quand, pour ne le rattacher qu'à une édition
    publiée ensuite par rpg-rules, jamais à une édition qui existait déjà quand le créateur a choisi le texte seul."""
    __tablename__ = "codex_text_only_wait"
    universe_id: str = Field(primary_key=True, max_length=200)
    since: datetime = Field(sa_type=DateTime(timezone=True))


class RulesEditionSeen(SQLModel, table=True):  # type: ignore[call-arg]
    """Éditions de rpg-rules vues par le codex et date de première vue (celles du premier passage : `EARLIEST`)."""
    __tablename__ = "codex_rules_edition"
    edition_id: str = Field(primary_key=True, max_length=128)
    first_seen_at: datetime = Field(sa_type=DateTime(timezone=True))

class Entity(Versioned, table=True):
    __tablename__ = "codex_entity"
    __table_args__ = (
        UniqueConstraint("universe_id", "id"),
        CheckConstraint("type IN ('location','npc','faction','item','ability','lore','scenario','act','scene','encounter','clue','race','calendar')", name="codex_entity_type_allowed"),
        CheckConstraint("visibility IN ('gm','players')"),
        CheckConstraint("revision >= 1"),
    )
    # Identity is (universe_id, id): the same local id may exist in several universes.
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    type: str = Field(index=True)
    name: dict = Field(sa_column=Column(JSON, nullable=False))
    body: dict | None = Field(default=None, sa_column=Column(JSON))
    visibility: str = "gm"
    field_visibility: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    data: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    tags: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    sources: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class Relation(Versioned, table=True):
    __tablename__ = "codex_relation"
    __table_args__ = (
        ForeignKeyConstraint(["universe_id", "source_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        ForeignKeyConstraint(["universe_id", "target_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        UniqueConstraint("universe_id", "kind", "source_id", "target_id"),
        CheckConstraint("kind IN ('contains','member_of','located_in','knows','allied_with','opposed_to','related_to')"),
        CheckConstraint("visibility IN ('gm','players')"),
        CheckConstraint("source_id <> target_id"),
        CheckConstraint("revision >= 1"),
        Index("codex_one_location_parent", "universe_id", "target_id", unique=True,
              sqlite_where=text("kind = 'contains'"), postgresql_where=text("kind = 'contains'")),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    source_id: str
    target_id: str
    kind: str
    visibility: str = "gm"
    field_visibility: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


class UniverseGMGrant(SQLModel, table=True):
    __tablename__ = "codex_gm_grant"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    user_sub: str = Field(primary_key=True, max_length=200)
    can_edit: bool = False
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class UniverseServiceGrant(SQLModel, table=True):
    __tablename__ = "codex_service_grant"
    id: str = Field(default_factory=lambda: "service-grant/" + str(uuid4()), unique=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    service_sub: str = Field(primary_key=True, max_length=200)
    campaign_ref: str = Field(primary_key=True, max_length=200)
    operations: list = Field(sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class CampaignUniverse(SQLModel, table=True):
    __tablename__ = "codex_campaign_universe"
    campaign_ref: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class Share(SQLModel, table=True):  # type: ignore[call-arg]
    """Niveau de partage d'un univers (``resource_id`` vide) ou d'un de ses scénarios, partagé à part (CDC « Partage
    d'univers », PU-1, PU-3). Sans ligne : privé. Règles dans domain/sharing.py."""
    __tablename__ = "codex_share"
    __table_args__ = (CheckConstraint("level IN ('private','people','public')", name="codex_share_level"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    resource_id: str = Field(primary_key=True, default="", max_length=200)
    level: str = "private"
    # Ligne de l'univers seulement : ceux qui le reçoivent peuvent s'en faire une copie à eux (PU-14).
    copy_allowed: bool = Field(default=False, sa_column_kwargs={"server_default": text("false")})
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    # Retiré par la modération (PU-24, migration 32) : privé, plus jamais `public` tant que le retrait tient.
    withdrawn_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class ShareRecipient(SQLModel, table=True):  # type: ignore[call-arg]
    """Personne choisie qui reçoit l'univers ou le scénario (niveau ``people``)."""
    __tablename__ = "codex_share_recipient"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    resource_id: str = Field(primary_key=True, default="", max_length=200)
    user_sub: str = Field(primary_key=True, max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class SharedCampaign(SQLModel, table=True):  # type: ignore[call-arg]
    """Campagne d'un membre qui a reçu l'univers : elle ne lit que sa version, copiée sans les scénarios qui ne lui sont
    pas partagés ; ``linked_by`` est son MJ au rattachement, celui pour qui ces scénarios sont choisis."""
    __tablename__ = "codex_shared_campaign"
    campaign_ref: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    linked_by: str = Field(max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class World(SQLModel, table=True):  # type: ignore[call-arg]
    """Version commune d'un univers : monde partagé par plusieurs campagnes (CDC « Partage d'univers », PU-8).
    Règles dans domain/world.py."""
    __tablename__ = "codex_world"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    id: str = Field(primary_key=True, max_length=200)
    name: str = Field(max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class WorldCampaign(SQLModel, table=True):  # type: ignore[call-arg]
    """Campagne reliée à un monde partagé ; ``seen_seq`` : dernier événement officiel dont son MJ a été prévenu."""
    __tablename__ = "codex_world_campaign"
    campaign_ref: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    world_id: str = Field(max_length=200)
    seen_seq: int = 0
    linked_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class WorldEvent(SQLModel, table=True):  # type: ignore[call-arg]
    """Événement marquant d'une campagne pour le monde partagé (PU-9 à PU-12) : proposé (IA ou MJ), validé par le MJ de
    la campagne (officiel, ou en conflit tranché par le créateur), écarté ou rejeté. ``seq`` : ordre des officiels."""
    __tablename__ = "codex_world_event"
    __table_args__ = (
        CheckConstraint("status IN ('proposed','dismissed','official','conflict','rejected')", name="codex_world_event_status"),
        UniqueConstraint("universe_id", "origin_campaign_ref", "origin_key"),
        UniqueConstraint("universe_id", "world_id", "seq"),
    )
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    id: str = Field(primary_key=True, max_length=200)
    world_id: str = Field(max_length=200, index=True)
    origin_campaign_ref: str = Field(max_length=200)
    origin_key: str | None = Field(default=None, max_length=200)  # entrée de la mémoire d'où vient la proposition
    status: str = "proposed"
    title: str = Field(max_length=200)
    summary: str = Field(max_length=2000)  # ce qui s'est passé, pour les MJ des autres campagnes
    rumor: str = Field(max_length=1000)  # ce qu'en entendent les joueurs des autres campagnes
    resource_ids: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    conflict_with: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    seq: int | None = None
    proposed_by: str = Field(max_length=200)
    validated_by: str | None = Field(default=None, max_length=200)
    decided_by: str | None = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class UniverseCopy(SQLModel, table=True):  # type: ignore[call-arg]
    """Univers qu'un membre s'est fait en copiant un univers partagé (PU-14) : il est à lui, ``base_id`` est l'univers
    copié et ``creator_sub`` le créateur d'origine, crédité sur la copie (PU-13). Cycle de vie dans domain/sharing.py."""
    __tablename__ = "codex_universe_copy"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    base_id: str = Field(foreign_key="codex_universe.id", index=True, max_length=200)
    creator_sub: str = Field(max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class CopyBaseline(SQLModel, table=True):  # type: ignore[call-arg]
    """Contenu de l'univers copié tel que la copie l'a vu en dernier (copie, mise à jour acceptée ou refusée) : base ≠
    référence, mise à jour à proposer (PU-15). Même rôle que ``VersionBaseline`` pour une version de campagne."""
    __tablename__ = "codex_copy_baseline"
    __table_args__ = (CheckConstraint("kind IN ('entity','relation')", name="codex_copy_baseline_kind"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe_copy.universe_id", max_length=200)
    resource_id: str = Field(primary_key=True, max_length=200)
    kind: str
    content: dict = Field(sa_column=Column(JSON, nullable=False))


class Revelation(SQLModel, table=True):
    __tablename__ = "codex_revelation"
    __table_args__ = (
        ForeignKeyConstraint(["campaign_ref", "universe_id"],
                             ["codex_campaign_universe.campaign_ref", "codex_campaign_universe.universe_id"]),
        UniqueConstraint("campaign_ref", "universe_id", "resource_id", "scope", "field_path"),
        CheckConstraint("scope IN ('presence','all_fields','field')"),
        CheckConstraint("(scope = 'field' AND field_path <> '') OR (scope <> 'field' AND field_path = '')"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(index=True)
    campaign_ref: str = Field(index=True, max_length=200)
    resource_id: str = Field(index=True, max_length=200)
    scope: str
    # Normalized empty string for presence/global avoids NULL uniqueness ambiguity.
    field_path: str = ""
    revealed_by: str = Field(max_length=200)
    revealed_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class ScenarioPosition(SQLModel, table=True):
    __tablename__ = "codex_scenario_position"
    __table_args__ = (
        ForeignKeyConstraint(["universe_id", "entity_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        ForeignKeyConstraint(["universe_id", "parent_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        UniqueConstraint("universe_id", "parent_id", "child_type", "position"),
        CheckConstraint("child_type IN ('act','scene','encounter','clue')"),
        CheckConstraint("position >= 0"),
    )
    entity_id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, index=True)
    parent_id: str = Field(index=True, max_length=200)
    child_type: str
    position: int


class Provenance(SQLModel, table=True):
    """Provenance of a universe, entity or relation (CDC « Créer un univers par chat », UC-9).

    ``created_*`` never changes after creation; ``updated_*`` describes the latest write. ``origin`` is ``ai`` for a write
    made through the MCP tools (an AI acting for the member) and ``manual`` for the Studio/REST forms."""
    __tablename__ = "codex_provenance"
    __table_args__ = (
        CheckConstraint("created_origin IN ('ai','manual')", name="codex_provenance_created_origin"),
        CheckConstraint("updated_origin IN ('ai','manual')", name="codex_provenance_updated_origin"),
    )
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    resource_id: str = Field(primary_key=True, max_length=200)
    created_origin: str
    created_by: str = Field(max_length=200)
    created_conversation: str | None = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    updated_origin: str
    updated_by: str = Field(max_length=200)
    updated_conversation: str | None = Field(default=None, max_length=200)
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class UniverseMap(Versioned, table=True):
    """Carte d'un univers (CDC « Créer un univers par chat », lot 6) : image générée par rpg-media, PNG importé ou scène
    Foundry VTT. L'image est conservée ici, réencodée ; une carte au plus est la carte du monde (``world``), lue par la table (UC-21)."""
    __tablename__ = "codex_map"
    __table_args__ = (
        UniqueConstraint("universe_id", "id"),
        CheckConstraint("source IN ('generated','png','foundry','uvtt','scene3d')", name="codex_map_source"),
        CheckConstraint("way IN ('2d','3d')", name="codex_map_way"),
        CheckConstraint("visibility IN ('gm','players')", name="codex_map_visibility"),
        CheckConstraint("mime IN ('image/png','image/jpeg','image/webp')", name="codex_map_mime"),
        CheckConstraint("width > 0 AND height > 0", name="codex_map_size"),
        CheckConstraint("level IN ('world','region','place')", name="codex_map_level"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True, max_length=200)
    name: dict = Field(sa_column=Column(JSON, nullable=False))
    source: str
    visibility: str = "gm"
    world: bool = False
    # Carte du monde et voyages, lot 0 (MO-1, MO-3) : niveau ``world`` (la carte du monde, ``world`` vrai), ``region`` ou
    # ``place`` ; zones de la carte (``maps.Area`` : contour, terre connue au départ, carte plus détaillée qu'elle ouvre).
    level: str = Field(default="place", sa_column=Column(String(10), nullable=False, server_default="place"))
    areas: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, server_default="[]"))
    mime: str = Field(max_length=20)
    width: int
    height: int
    sha256: str = Field(max_length=64)
    image: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    # Origine : {"asset_ref", "prompt", "provider"} (générée), {"filename"} (PNG), {"scene", "grid", "notes"} (Foundry).
    origin: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    # Murs, portes, fenêtres et lumières (CDC « Murs, portes, vision et éclairage », lot 0) : listes validées par
    # ``maps.Wall`` et ``maps.Light``, coordonnées en fractions de l'image ; secrets et difficultés réservés au MJ.
    walls: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    lights: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # Terrain difficile (CDC « Mesure des distances », lot 4, MD-15) : contours validés par ``maps.DifficultTerrain``.
    difficult_terrain: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # Hauteur et altitude (CDC « Hauteur et altitude », lot 2, HA-5, HA-7) : zones validées par ``maps.ElevationZone`` et
    # hauteur par défaut des murs, en mètres.
    elevation_zones: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    wall_height: float = Field(default=DEFAULT_WALL_HEIGHT, sa_column=Column(Float, nullable=False))
    # Décors et cartes de combat en 3D, lot 1 (DC-1, DC-3 à DC-5, DC-22) : voie 3D ou 2D, version du contenu (+1 à chaque
    # paquet accepté), membre qui a créé la carte ou envoyé le dernier paquet (vide pour les cartes d'avant la migration 34)
    # et description de la carte 3D (``maps3d``) ; ses fichiers sont dans ``codex_map_file``.
    way: str = Field(default="2d", sa_column=Column(String(2), nullable=False, server_default="2d"))
    version: int = Field(default=1, sa_column=Column(Integer, nullable=False, server_default="1"))
    author: str | None = Field(default=None, sa_column=Column(String(200), nullable=True))
    scene3d: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))


class CampaignMaps(SQLModel, table=True):  # type: ignore[call-arg]
    """Versions de carte épinglées par une campagne (CDC « Cartes 3D », lot 3, DC-17) : ``pins`` ``{id de carte: version}`` au
    dernier ``POST /universes/{slug}/campaigns`` (début de séance). Sans ligne, la campagne lit toujours la dernière version."""
    __tablename__ = "codex_campaign_maps"
    campaign_ref: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    pins: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    pinned_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class MapSnapshot(SQLModel, table=True):  # type: ignore[call-arg]
    """Contenu d'une carte telle qu'elle était à une version, gardé tant qu'une campagne l'a épinglée (les fichiers du paquet
    de cette version restent dans ``codex_map_file``). ``fields`` : tout ce qu'un paquet remplace, image exceptée."""
    __tablename__ = "codex_map_snapshot"
    universe_id: str = Field(primary_key=True, max_length=200)
    map_id: str = Field(primary_key=True, max_length=200)
    version: int = Field(primary_key=True)
    fields: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    image: bytes = Field(sa_column=Column(LargeBinary, nullable=False))


class MapFile(SQLModel, table=True):  # type: ignore[call-arg]
    """Fichier du paquet d'une carte 3D (ambiance, calque, scène, rendu de contrôle), par version de la carte. Stocké, jamais
    exécuté (DC-2) ; ``visibility`` ``gm`` : jamais servi à un joueur (DC-19, DC-20)."""
    __tablename__ = "codex_map_file"
    __table_args__ = (
        CheckConstraint("visibility IN ('all','gm')", name="codex_map_file_visibility"),
        CheckConstraint("size >= 0", name="codex_map_file_size"),
    )
    universe_id: str = Field(primary_key=True, max_length=200)
    map_id: str = Field(primary_key=True, max_length=200)
    version: int = Field(primary_key=True)
    path: str = Field(primary_key=True, max_length=200)
    sha256: str = Field(max_length=64)
    mime: str = Field(max_length=40)
    size: int
    visibility: str = Field(max_length=3)
    content: bytes = Field(sa_column=Column(LargeBinary, nullable=False))


class MapPlace(SQLModel, table=True):
    """Position d'un lieu sur une carte, en fraction de la largeur et de la hauteur (0 à 1) ; un lieu par carte au plus."""
    __tablename__ = "codex_map_place"
    __table_args__ = (
        ForeignKeyConstraint(["universe_id", "map_id"], ["codex_map.universe_id", "codex_map.id"]),
        ForeignKeyConstraint(["universe_id", "location_id"], ["codex_entity.universe_id", "codex_entity.id"]),
        CheckConstraint("x >= 0 AND x <= 1 AND y >= 0 AND y <= 1", name="codex_map_place_bounds"),
    )
    universe_id: str = Field(primary_key=True, max_length=200)
    map_id: str = Field(primary_key=True, max_length=200)
    location_id: str = Field(primary_key=True, max_length=200, index=True)
    x: float
    y: float
    # Connu de tous dès le départ de chaque campagne (Carte du monde, lot 0, MO-1) ; sinon secret jusqu'à sa découverte.
    known: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=text("false")))


class PlaceKnowledge(SQLModel, table=True):
    """Ce que le groupe d'une campagne sait d'un lieu en plus des révélations (Carte du monde, MO-9, MO-13) : ``heard``
    (entendu : nom et emplacement approximatif) ou ``visited`` (visité : nom et position exacte). Rangé sous l'univers de
    base de la carte, comme ses lieux placés ; effacé avec le lieu ou avec le rattachement de la campagne."""
    __tablename__ = "codex_place_knowledge"
    __table_args__ = (
        CheckConstraint("state IN ('heard','visited')", name="codex_place_knowledge_state"),
    )
    campaign_ref: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, max_length=200)
    location_id: str = Field(primary_key=True, max_length=200)
    state: str = Field(max_length=10)
    updated_by: str = Field(max_length=200)
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class HouseRule(Versioned, table=True):
    """Règle maison d'un univers (moteur de règles, lot 8) ; cycle de vie dans domain/house_rules.py."""
    __tablename__ = "codex_house_rule"
    __table_args__ = (
        UniqueConstraint("universe_id", "id"),
        CheckConstraint("mode IN ('replace','extend','add')", name="codex_house_rule_mode"),
        CheckConstraint("status IN ('proposed','validated','rejected','superseded','withdrawn')", name="codex_house_rule_status"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    target: str = Field(max_length=200, index=True)
    mode: str
    recipe: dict = Field(sa_column=Column(JSON, nullable=False))
    title: dict = Field(sa_column=Column(JSON, nullable=False))
    text: dict | None = Field(default=None, sa_column=Column(JSON))
    status: str = "proposed"
    author_sub: str = Field(max_length=200)
    validator_sub: str | None = Field(default=None, max_length=200)
    validated_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    history: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class RandomTable(Versioned, table=True):
    """Table aléatoire d'un univers (CDC « Tables aléatoires », lot 0, §9) : proposée par l'IA ou écrite par le MJ, tirée
    par rpg-rules. Les tables de base (origine « règles ») restent dans rpg-rules. Règles dans domain/random_tables.py."""
    __tablename__ = "codex_random_table"
    __table_args__ = (
        UniqueConstraint("universe_id", "id"),
        CheckConstraint("category IN ('encounter','loot','name','rumor','event','other')", name="codex_random_table_category"),
        CheckConstraint("origin IN ('ai','gm')", name="codex_random_table_origin"),
        CheckConstraint("status IN ('proposed','corrected')", name="codex_random_table_status"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    name: dict = Field(sa_column=Column(JSON, nullable=False))
    category: str = Field(max_length=40)
    dice: dict | None = Field(default=None, sa_column=Column(JSON))
    rows: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    origin: str = Field(max_length=10)
    status: str = Field(max_length=20)
    author_sub: str = Field(max_length=200)
    updated_by: str = Field(max_length=200)
    # Table personnelle (TA-13) : sa campagne ; elle n'existe que pour son auteur et les services de cette campagne. Vide : table
    # de l'univers, qui se partage et se copie avec lui.
    campaign_ref: str | None = Field(default=None, max_length=200)


class MusicRequest(Versioned, table=True):  # type: ignore[call-arg]
    """Demande de morceaux générés pour l'univers (CDC « Musique générée en local », lot 2) : le codex soumet le job
    `music` de rpg-media et le suit jusqu'à ses versions. Règles dans domain/music.py."""
    __tablename__ = "codex_music_request"
    __table_args__ = (
        CheckConstraint("status IN ('pending','done','failed')", name="codex_music_request_status"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=60)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    job_ref: str = Field(max_length=80)
    scene_id: str | None = Field(default=None, max_length=200)
    description: str = Field(max_length=500)
    style: str | None = Field(default=None, max_length=500)
    bpm: int | None = None
    versions: int = 3
    seed: int
    status: str = Field(default="pending", max_length=10)
    error_code: str | None = Field(default=None, max_length=60)
    requested_by: str = Field(max_length=200)
    checked_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    song_id: str | None = Field(default=None, max_length=60)  # chanson validée (lot 5), sinon instrumental
    song: dict | None = Field(default=None, sa_column=Column(JSON))  # paroles et thèmes validés, figés à la soumission


class Song(Versioned, table=True):  # type: ignore[call-arg]
    """Chanson du monde du jeu (CDC « Musique générée en local », lot 5, MG-12 à MG-14) : paroles écrites par la
    préparation depuis le lore, validées par le créateur avant toute génération. Règles dans domain/music.py."""
    __tablename__ = "codex_song"
    __table_args__ = (
        CheckConstraint("status IN ('writing','to_validate','approved','failed','abandoned')", name="codex_song_status"),
        CheckConstraint("lang IN ('fr','en')", name="codex_song_lang"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=60)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    scene_id: str | None = Field(default=None, max_length=200)
    description: str = Field(max_length=500)
    style: str | None = Field(default=None, max_length=500)
    lang: str = Field(max_length=2)
    note: str | None = Field(default=None, max_length=500)
    status: str = Field(default="writing", max_length=12)
    lyrics: str | None = Field(default=None, max_length=4000)
    previous_lyrics: str | None = Field(default=None, max_length=4000)
    themes: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    error_code: str | None = Field(default=None, max_length=60)
    requested_by: str = Field(max_length=200)
    approved_by: str | None = Field(default=None, max_length=200)
    approved_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class MusicTrack(Versioned, table=True):  # type: ignore[call-arg]
    """Morceau de la bibliothèque musicale de l'univers (MG-4, §9) : une version d'une demande, à écouter, gardée ou
    rejetée par le créateur (MG-5, MG-10). Le fichier reste dans rpg-media."""
    __tablename__ = "codex_music_track"
    __table_args__ = (
        UniqueConstraint("universe_id", "asset_ref"),
        CheckConstraint("status IN ('to_review','kept','rejected')", name="codex_music_track_status"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=60)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    request_id: str = Field(max_length=60)
    asset_ref: str = Field(max_length=80)
    version: int
    version_count: int
    title: str = Field(max_length=600)
    description: str = Field(max_length=500)
    style: str | None = Field(default=None, max_length=500)
    scene_id: str | None = Field(default=None, max_length=200)
    duration_seconds: float | None = None
    provider: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    license: dict | None = Field(default=None, sa_column=Column(JSON))
    status: str = Field(default="to_review", max_length=10)
    decided_by: str | None = Field(default=None, max_length=200)
    decided_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    song: dict | None = Field(default=None, sa_column=Column(JSON))  # chanson : {id, lang, lyrics, themes} (lot 5)


class UniverseVersion(SQLModel, table=True):
    """Version d'un univers propre à une campagne (mémoire de campagne, MC-12) ; cycle de vie dans domain/versions.py.

    La version est un univers interne complet (entités, relations, positions) que le codex sert à la place de la base
    dès qu'une requête porte le `campaign_ref` de la campagne ; elle n'est jamais adressée directement."""
    __tablename__ = "codex_universe_version"
    __table_args__ = (UniqueConstraint("base_id", "campaign_ref"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    base_id: str = Field(foreign_key="codex_universe.id", index=True, max_length=200)
    campaign_ref: str = Field(max_length=200)
    # Campagne dont la version a servi de point de départ ; None : repartie de l'univers de base (MC-13).
    source_campaign_ref: str | None = Field(default=None, max_length=200)
    created_by: str = Field(max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class VersionBaseline(SQLModel, table=True):
    """Contenu de la base pour un élément tel qu'une version l'a vu en dernier (copie, remontée, mise à jour acceptée
    ou refusée). Version ≠ référence : changement local à remonter ; base ≠ référence : mise à jour à proposer."""
    __tablename__ = "codex_version_baseline"
    __table_args__ = (CheckConstraint("kind IN ('entity','relation')", name="codex_version_baseline_kind"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe_version.universe_id", max_length=200)
    resource_id: str = Field(primary_key=True, max_length=200)
    kind: str
    content: dict = Field(sa_column=Column(JSON, nullable=False))


class PreparedElement(Versioned, table=True):
    """Élément préparé avant la partie (CDC Préparation du scénario, lot 0) ; règles dans domain/preparation.py.

    Rattaché à une scène (`scene/<slug>`) ou à l'univers (stock de textes d'attente). `corrected` : corrigé à la main,
    jamais regénéré automatiquement (PS-6). Toujours « MJ seul » : jamais servi dans une vue joueur."""
    __tablename__ = "codex_prepared_element"
    __table_args__ = (
        UniqueConstraint("universe_id", "owner_id", "kind", "key"),
        CheckConstraint("kind IN ('narration','image','music','npc_line','waiting_text','loot','merchant')", name="codex_prepared_kind"),
        CheckConstraint("status IN ('in_progress','ready','error')", name="codex_prepared_status"),
        CheckConstraint("origin IN ('generated','sound_bank','creator','improvised')", name="codex_prepared_origin"),
        CheckConstraint("revision >= 1"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    owner_id: str = Field(max_length=200, index=True)
    kind: str
    key: str = Field(max_length=200)
    position: int = 0
    npc_id: str | None = Field(default=None, max_length=200)
    text: dict | None = Field(default=None, sa_column=Column(JSON))
    data: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    media: dict | None = Field(default=None, sa_column=Column(JSON))
    origin: str = "generated"
    license: dict | None = Field(default=None, sa_column=Column(JSON))
    status: str = "in_progress"
    error_code: str | None = Field(default=None, max_length=100)
    corrected: bool = False
    source_hash: str | None = Field(default=None, max_length=64)
    generator: dict | None = Field(default=None, sa_column=Column(JSON))
    author_sub: str = Field(max_length=200)
    improvised_session: str | None = Field(default=None, max_length=200)
    improvised_by: str | None = None


class PreparationRequest(SQLModel, table=True):
    """File de préparation : une ligne par scène ou univers à (re)préparer ; traitée quand processed < requested."""
    __tablename__ = "codex_preparation_request"
    __table_args__ = (CheckConstraint("requested_revision >= processed_revision"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    owner_id: str = Field(primary_key=True, max_length=200)
    requested_revision: int = 1
    processed_revision: int = 0
    reason: str = Field(default="saved", max_length=40)
    requested_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    processed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class Improvisation(SQLModel, table=True):
    """Marque « improvisé en partie » d'une entité de l'univers (PS-13), avec la session d'origine et l'auteur."""
    __tablename__ = "codex_improvisation"
    __table_args__ = (CheckConstraint("author_kind IN ('human_gm','ai_gm')", name="codex_improvisation_author"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    resource_id: str = Field(primary_key=True, max_length=200)
    campaign_ref: str = Field(max_length=200)
    session_ref: str = Field(max_length=200)
    author_kind: str
    author_sub: str = Field(max_length=200)
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class ScenarioUsage(SQLModel, table=True):
    """Suivi d'usage : élément de l'univers joué dans un scénario d'une campagne (suggestions hors scénario, PS-15)."""
    __tablename__ = "codex_scenario_usage"
    __table_args__ = (CheckConstraint("uses >= 1"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    campaign_ref: str = Field(primary_key=True, max_length=200)
    scenario_id: str = Field(primary_key=True, max_length=200)
    resource_id: str = Field(primary_key=True, max_length=200)
    uses: int = 1
    used_by: str = Field(max_length=200)
    first_used_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    last_used_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class PendingChange(SQLModel, table=True):
    """Modification de l'IA d'un élément corrigé à la main, en attente du choix du créateur (univers par chat, UC-8).

    `before` et `after` sont les contenus éditables avant et après (`after` vide : suppression ; `before` vide et
    `base_revision` 0 : création) ; `patch` est l'écriture à rejouer, telle que validée à la proposition, sur la révision
    `base_revision`. Règles dans domain/pending.py.

    Partage d'univers, lot 2 (PU-17) : même file pour les PROPOSITIONS d'un contributeur (création comprise) ; `origin`
    est la provenance de l'écriture proposée (« ai » ou « manual »), rejouée telle quelle à la validation."""
    __tablename__ = "codex_pending_change"
    __table_args__ = (
        CheckConstraint("resource_kind IN ('universe','entity','relation','map')", name="codex_pending_kind"),
        CheckConstraint("operation IN ('create','update','delete')", name="codex_pending_operation"),
        CheckConstraint("status IN ('pending','accepted','rejected','superseded')", name="codex_pending_status"),
    )
    id: str = Field(primary_key=True, max_length=200)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", index=True)
    resource_id: str = Field(max_length=200, index=True)
    resource_kind: str
    operation: str
    base_revision: int
    before: dict = Field(sa_column=Column(JSON, nullable=False))
    after: dict | None = Field(default=None, sa_column=Column(JSON))
    patch: dict | None = Field(default=None, sa_column=Column(JSON))
    status: str = "pending"
    proposed_by: str = Field(max_length=200)
    conversation_id: str | None = Field(default=None, max_length=200)
    proposed_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    decided_by: str | None = Field(default=None, max_length=200)
    decided_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    origin: str = Field(default="ai", max_length=20)
    proposed_by_name: str | None = Field(default=None, max_length=100)


class HistoryEntry(SQLModel, table=True):  # type: ignore[call-arg]
    """Historique des modifications de l'univers de base (partage d'univers, lot 2 : PU-19) : une ligne par élément
    écrit, avec son auteur, l'avant et l'après ; un retour en arrière est une nouvelle ligne (`restored_from`).

    Les versions de campagne n'y entrent pas. Une carte y figure sans son image (`before` des cartes sans
    `image_base64`, `after` vide) et ne se rétablit pas depuis l'historique."""
    __tablename__ = "codex_history"
    __table_args__ = (
        CheckConstraint("resource_kind IN ('universe','entity','relation','map')", name="codex_history_kind"),
        CheckConstraint("operation IN ('create','update','delete')", name="codex_history_operation"),
        Index("ix_codex_history_resource", "universe_id", "resource_id"),
    )
    seq: int | None = Field(default=None, primary_key=True)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True, max_length=200)
    resource_id: str = Field(max_length=200)
    resource_kind: str
    operation: str
    before: dict | None = Field(default=None, sa_column=Column(JSON))
    after: dict | None = Field(default=None, sa_column=Column(JSON))
    revision: int | None = None  # révision laissée par l'écriture (None : suppression)
    actor_sub: str = Field(max_length=200)
    actor_name: str | None = Field(default=None, max_length=100)
    origin: str = Field(max_length=20)
    proposed_by: str | None = Field(default=None, max_length=200)  # contributeur dont la proposition a été validée
    proposed_by_name: str | None = Field(default=None, max_length=100)
    restored_from: int | None = None
    at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class WriteJournal(SQLModel, table=True):
    """Journal des écritures de l'IA par conversation, pour les annuler (univers par chat, UC-10).

    Une ligne par élément écrit ; `group_id` regroupe les lignes d'un même appel d'outil (unité d'annulation)."""
    __tablename__ = "codex_write_journal"
    __table_args__ = (
        CheckConstraint("resource_kind IN ('universe','entity','relation','map')", name="codex_journal_kind"),
        CheckConstraint("operation IN ('create','update','delete')", name="codex_journal_operation"),
    )
    seq: int | None = Field(default=None, primary_key=True)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True, max_length=200)
    conversation_id: str = Field(index=True, max_length=200)
    group_id: str = Field(max_length=64)
    resource_id: str = Field(max_length=200)
    resource_kind: str
    operation: str
    before: dict | None = Field(default=None, sa_column=Column(JSON))
    before_provenance: dict | None = Field(default=None, sa_column=Column(JSON))
    after_revision: int | None = None
    actor_sub: str = Field(max_length=200)
    at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    undone_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    undone_by: str | None = Field(default=None, max_length=200)
    # Révision laissée par l'annulation (None : élément supprimé) ; une annulation plus ancienne repart de celle-ci.
    undone_revision: int | None = None


class UniverseTask(SQLModel, table=True):
    """Tâche de la liste de l'univers (UC-17, UC-18) : portrait ou voix d'un PNJ, image d'un lieu.

    Les scènes à préparer viennent de la file de préparation ; ces tâches-ci ont leur propre file, traitée par
    l'agent de rpg-gm-agents (scope codex:prepare) quand processed_revision < requested_revision."""
    __tablename__ = "codex_universe_task"
    __table_args__ = (
        CheckConstraint("kind IN ('npc_portrait','npc_voice','location_image','npc_lines','creature_cry','random_tables',"
                        "'art_direction')",
                        name="codex_task_kind"),
        CheckConstraint("status IN ('queued','in_progress','ready','error')", name="codex_task_status"),
        CheckConstraint("requested_revision >= processed_revision"),
    )
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    kind: str = Field(primary_key=True, max_length=40)
    target_id: str = Field(primary_key=True, max_length=200)
    status: str = "queued"
    requested_revision: int = 1
    processed_revision: int = 0
    reason: str = Field(default="created", max_length=40)
    error_code: str | None = Field(default=None, max_length=100)
    result: dict | None = Field(default=None, sa_column=Column(JSON))
    worker_sub: str | None = Field(default=None, max_length=200)
    requested_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class NpcIdentity(Versioned, table=True):
    """Identité audiovisuelle d'un PNJ (`npc/<slug>`) ou d'un type de créature (`monster/<slug>`, pour
    `rules:monster/<slug>`) : CDC « Identité visuelle et sonore des PNJ », lots 2 et 4. Règles dans domain/identities.py.

    `portrait`, `voice` et `cry` : propositions de l'architecte et choix confirmé du créateur ; `lines` : répliques
    fétiches. Les fichiers restent dans rpg-media (références `media:asset/…`)."""
    __tablename__ = "codex_npc_identity"
    __table_args__ = (CheckConstraint("revision >= 1"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    owner_id: str = Field(primary_key=True, max_length=200)
    speaks: bool | None = None
    portrait: dict | None = Field(default=None, sa_column=Column(JSON))
    voice: dict | None = Field(default=None, sa_column=Column(JSON))
    cry: dict | None = Field(default=None, sa_column=Column(JSON))
    lines: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))



class VisualEffectAssociation(Versioned, table=True):
    """Association élément → effet visuel modifiée dans le Studio (CDC « Effets visuels de combat », lot 4, EV-9).

    `element` est la clé de l'élément (`ref`, sinon `label:<libellé>`, sinon `kind`) ; sans ligne, l'association reste
    générée (lot 1). Règles dans domain/visual_effects.py."""
    __tablename__ = "codex_visual_effect"
    __table_args__ = (CheckConstraint("revision >= 1"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    element: str = Field(primary_key=True, max_length=320)
    kind: str = Field(max_length=40)
    label: str | None = Field(default=None, max_length=200)
    effect: str = Field(max_length=40)
    params: dict = Field(sa_column=Column(JSON, nullable=False))
    updated_by: str = Field(max_length=200)


class ArtDirection(Versioned, table=True):
    """Fiche « direction artistique » d'un univers (CDC « Direction artistique par univers », lot 0). `effects`
    date du CDC « Effets visuels de combat » (EV-10) ; les autres parties sont décrites dans domain/art_direction.py.
    `status` : `proposed` (IA) ou `modified` (créateur), vide tant que seuls les effets sont réglés."""
    __tablename__ = "codex_art_direction"
    __table_args__ = (CheckConstraint("revision >= 1"),)
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    effects: dict | None = Field(default=None, sa_column=Column(JSON))
    status: str | None = Field(default=None, max_length=20)
    images: dict | None = Field(default=None, sa_column=Column(JSON))
    sound: dict | None = Field(default=None, sa_column=Column(JSON))
    voice: dict | None = Field(default=None, sa_column=Column(JSON))
    interface: dict | None = Field(default=None, sa_column=Column(JSON))
    gm_notes: dict | None = Field(default=None, sa_column=Column(JSON))
    updated_by: str = Field(max_length=200)

class StylePrecision(Versioned, table=True):
    """Précision de style d'un PNJ, d'un lieu ou d'une scène (CDC « Direction artistique par univers », lot 3, DAU-12).

    À part des données de l'élément : un joueur peut lire un élément révélé, jamais sa précision (§7). `mode` :
    `complete` (s'ajoute à la partie « images » de la fiche) ou `replace` (la remplace pour cet élément). Règles dans
    domain/art_direction.py."""
    __tablename__ = "codex_style_precision"
    __table_args__ = (CheckConstraint("revision >= 1"), CheckConstraint("mode IN ('complete','replace')"))
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id", max_length=200)
    element_id: str = Field(primary_key=True, max_length=200)
    mode: str = Field(max_length=20)
    text: dict = Field(sa_column=Column(JSON, nullable=False))
    updated_by: str = Field(max_length=200)

from pgvector.sqlalchemy import Vector
from sqlalchemy.types import TypeDecorator


class VectorValue(TypeDecorator):
    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(Vector() if dialect.name == "postgresql" else JSON())

    def process_result_value(self, value, dialect):
        return [float(number) for number in value] if value is not None else None


class DocumentSegment(SQLModel, table=True):
    __tablename__ = "codex_document_segment"
    __table_args__ = (CheckConstraint("revision >= 1"), CheckConstraint("embedding_dimension >= 0"),
                      CheckConstraint("lang IN ('en','fr','und')"))
    id: str = Field(primary_key=True, max_length=64)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True)
    resource_id: str = Field(index=True, max_length=200)
    field_path: str = Field(max_length=300)
    lang: str
    revision: int
    body_text: str
    embedding_model: str = Field(max_length=100)
    embedding_dimension: int
    embedding: list[float] | None = Field(default=None, sa_column=Column(VectorValue()))


class IndexJob(SQLModel, table=True):
    __tablename__ = "codex_index_job"
    __table_args__ = (UniqueConstraint("universe_id", "resource_id", "revision"),
                      CheckConstraint("operation IN ('upsert','delete')"),
                      CheckConstraint("state IN ('queued','done','stale','error')"))
    id: str = Field(primary_key=True, max_length=64)
    universe_id: str = Field(foreign_key="codex_universe.id", index=True)
    resource_id: str = Field(index=True, max_length=200)
    revision: int
    operation: str = "upsert"
    state: str = "queued"
    attempts: int = 0
    error_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


class EmbeddingConsent(SQLModel, table=True):
    __tablename__ = "codex_embedding_consent"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    external_allowed: bool = False
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))


DocumentSegment.__table__.append_constraint(
    CheckConstraint("embedding IS NULL OR vector_dims(embedding) = embedding_dimension",
                    name="codex_embedding_dimension_allowed").ddl_if(dialect="postgresql")
)


class ArchiveExtension(SQLModel, table=True):
    __tablename__ = "codex_archive_extension"
    universe_id: str = Field(primary_key=True, foreign_key="codex_universe.id")
    resource_key: str = Field(primary_key=True, max_length=400)
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
