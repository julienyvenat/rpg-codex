"""Identité audiovisuelle des PNJ et des types de créatures (CDC « Identité visuelle et sonore des PNJ », lots 2 et 4).

Le bloc identité d'un PNJ (`npc/<slug>`) ou d'un type de créature (`monster/<slug>`, pour `rules:monster/<slug>`) porte
trois volets — portrait, voix, cri — et les répliques fétiches. Les fichiers restent dans rpg-media ; le codex garde
leurs références `media:asset/…` et le cycle de vie :

- **Proposé / confirmé** (ID-3) : l'architecte d'univers de rpg-gm-agents (scope de service `codex:prepare`) ou le
  créateur proposent des candidats ; **seul un humain**, depuis le Studio (REST, jamais un outil MCP ni la passerelle
  Claude), en confirme un. Relancer = préciser la description et remettre la tâche de génération en file.
- **Remplacement** (ID-4) : le choix confirmé reste en place, consultable, jusqu'à la confirmation d'un nouveau candidat.
- **Type de créature** (ID-5) : un PNJ dont le stat block repose sur `rules:monster/<slug>` hérite de chaque volet
  confirmé du type qu'il n'a pas lui-même ; une créature qui ne parle pas (`speaks: false`) a un cri (ID-10).
- **Jeton détouré** (ID-12, v1.2) : à la confirmation d'un portrait, sa version sans fond (rpg-media, rembg sur le PC de
  calcul local) est rangée à côté du choix confirmé (`token`) ; le créateur la régénère ou la remplace par son fichier.
  Un nouveau portrait confirmé efface l'ancien jeton. Le jeton est relayé comme le portrait confirmé.
- **Portrait animé** (ID-14, v1.2) : chaque réplique fétiche enregistrée avec la voix du PNJ, quand il a un portrait
  confirmé (le sien ou celui de son type), est confiée à rpg-media (job `animation`, la nuit, jamais en direct) ; la
  réplique garde le job, le portrait et l'audio animés (`animation`), puis la vidéo. `animated` dit à la table que la
  réplique a une animation pour le portrait et l'audio actuels ; sinon la table montre le portrait fixe.
- **Visibilité** (ID-2) : prompts, descriptions, transcriptions et répliques sont « MJ seul ». Un joueur ne reçoit que la
  présence d'un portrait confirmé, et seulement pour un PNJ dont la fiche lui est révélée.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlmodel import select

from .models import Entity, NpcIdentity, PreparedElement, UniverseVersion, utc_now
from .preparation import ElementLicense, bounded, enqueue, iso, scenes_using
from .repository import DomainError, current_version_in_session
from .schemas import SLUG, Localized, StrictModel
from .tasks import request_task

FACETS = ("portrait", "voice", "cry")
FACET_TASKS = {"portrait": "npc_portrait", "voice": "npc_voice", "cry": "creature_cry"}
MAX_CANDIDATES = 10
MAX_LINES = 50
# Répliques fétiches du CDC (§4) ; l'architecte peut en ajouter d'autres sous une clé libre.
SIGNATURE_KEYS = ("greeting", "farewell", "threat", "refusal", "bargain", "fear", "thanks", "anger", "rumor", "dont_know")
OWNER = re.compile(rf"(npc|monster)/{SLUG}")
MediaRef = Annotated[str, StringConstraints(
    pattern=r"^media:asset/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", max_length=60)]
Facet = Literal["portrait", "voice", "cry"]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
LineKey = Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=60)]
JobRef = Annotated[str, StringConstraints(
    pattern=r"^media:job/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", max_length=60)]
MAX_ANIMATIONS = 100  # soumissions par écriture (répliques d'un PNJ, ou des PNJ d'un type de créature)


class Candidate(StrictModel):
    """Proposition d'un volet : l'asset produit et ce qu'il faut pour le refaire (prompt, seed, modèle, transcription)."""
    asset_ref: MediaRef
    prompt: str | None = Field(default=None, min_length=1, max_length=4000)
    seed: int | None = Field(default=None, ge=0, le=2 ** 63 - 1)
    model: str | None = Field(default=None, min_length=1, max_length=120)
    provider: str | None = Field(default=None, min_length=1, max_length=60)
    transcript: str | None = Field(default=None, min_length=1, max_length=2000)
    lang: Literal["en", "fr"] | None = None
    params: dict | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    license: ElementLicense | None = None


class IdentityProposal(StrictModel):
    """Candidats d'un volet (au plus 5 par envoi) ; `description` : celle qui a servi à les générer."""
    facet: Facet
    description: Description | None = None
    candidates: list[Candidate] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def coherent(self):
        for candidate in self.candidates:
            if self.facet == "voice" and candidate.transcript is None:
                raise ValueError("A reference voice keeps its transcript")
            if self.facet == "cry" and candidate.license is None:
                raise ValueError("A creature cry keeps its source and license")
        return self


class PortraitToken(StrictModel):
    """Jeton détouré du portrait confirmé `of` : fait par rpg-media (`cutout`) ou envoyé par le créateur (`upload`)."""
    asset_ref: MediaRef
    of: MediaRef
    source: Literal["cutout", "upload"]
    model: str | None = Field(default=None, min_length=1, max_length=120)


class IdentityConfirm(StrictModel):
    expected_revision: int = Field(ge=1)
    facet: Facet
    candidate_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,6}$")]


class IdentityPatch(StrictModel):
    """Réglages du créateur : créature qui parle ou non, descriptions plus précises, volets à relancer.
    `expected_revision` vaut 0 pour une identité qui n'existe pas encore."""
    expected_revision: int = Field(ge=0)
    speaks: bool | None = None
    descriptions: dict[Facet, Description] = Field(default_factory=dict)
    relaunch: list[Facet] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.relaunch)) != len(self.relaunch):
            raise ValueError("Duplicate facet")
        return self


class LineIn(StrictModel):
    """Réplique fétiche : texte, audio enregistré avec la voix `voice_asset_ref` (absent : lue en direct ou en texte)."""
    key: LineKey
    text: Localized
    asset_ref: MediaRef | None = None
    voice_asset_ref: MediaRef | None = None

    @model_validator(mode="after")
    def recorded(self):
        if (self.asset_ref is None) != (self.voice_asset_ref is None):
            raise ValueError("A recorded line names the voice it was recorded with")
        return self


class LineAnimation(StrictModel):
    """Portrait animé d'une réplique (ID-14) : le job rpg-media, le portrait et l'audio animés, puis la vidéo ou l'échec.
    Tenu par le codex seul, jamais écrit par un appelant (il fait l'aller-retour de l'archive)."""
    job_ref: JobRef
    of: MediaRef
    audio: MediaRef
    asset_ref: MediaRef | None = None
    failed: bool | None = None


class LinesSubmit(StrictModel):
    lines: list[LineIn] = Field(default_factory=list, max_length=MAX_LINES)
    retire: list[LineKey] = Field(default_factory=list, max_length=MAX_LINES)

    @model_validator(mode="after")
    def unique(self):
        keys = [line.key for line in self.lines] + list(self.retire)
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate line")
        return self


def identity_schema(session):
    if current_version_in_session(session) < 14:
        raise DomainError("schema_not_initialized")


def monster_owner(entity: Entity | None) -> str | None:
    """Type de créature d'un PNJ : `monster/<slug>` de la base de son stat block."""
    ref = (((entity.data or {}).get("stat_block") or {}).get("base") or {}).get("ref") if entity is not None else None
    return "monster/" + ref.split("/", 1)[1] if isinstance(ref, str) and ref.startswith("rules:monster/") else None


def architect(actor) -> bool:
    """L'architecte d'univers : un service portant `codex:prepare` (sans lui, un service écrit comme un MJ délégué)."""
    try:
        return actor.token_use == "service" and actor.require("codex:prepare") is None
    except Exception:
        return False


def facet_status(value: dict | None) -> str:
    if not value or not value.get("candidates") and not value.get("confirmed"):
        return "none"
    return "proposed" if value.get("candidates") else "confirmed"


def facet_view(value: dict | None) -> dict:
    value = value or {}
    return {"status": facet_status(value), "description": value.get("description"),
            "candidates": value.get("candidates", []), "confirmed": value.get("confirmed"),
            "confirmed_by": value.get("confirmed_by"), "confirmed_at": value.get("confirmed_at"), "token": value.get("token")}


def human_creator(actor) -> bool:
    """Un humain du Studio : jeton utilisateur, hors passerelle Claude (limitée à un univers). Seul lui confirme (ID-3)."""
    return actor.token_use == "user" and actor.universe_scope is None


def line_view(line: dict, current: str | None, portrait: str | None = None) -> dict:
    """`current` : la voix que la table utilise (celle du PNJ, sinon celle de son type de créature) ; `portrait` : son
    portrait confirmé. `animated` : une animation est faite ou en cours pour ce portrait et cet audio (ID-14)."""
    status = "text_only" if not line.get("asset_ref") else "ready" if line.get("voice_asset_ref") == current else "stale"
    animation = line.get("animation") or {}
    animated = (status == "ready" and portrait is not None and animation.get("of") == portrait
                and animation.get("audio") == line["asset_ref"] and not animation.get("failed"))
    return {**line, "status": status, "animated": animated}


def failed_here(line: dict, portrait: str) -> bool:
    """L'animation de cette réplique a échoué pour ce portrait et cet audio (ID-14)."""
    animation = line.get("animation") or {}
    return bool(animation.get("failed")) and animation.get("of") == portrait and animation.get("audio") == line.get("asset_ref")


def identity_view(row: NpcIdentity | None, owner_id: str, inherited: NpcIdentity | None = None) -> dict:
    """Vue MJ complète ; `effective` : ce que la table utilisera (volet du PNJ, sinon celui de son type confirmé)."""
    own = {facet: facet_view(getattr(row, facet) if row else None) for facet in FACETS}
    effective = {}
    for facet in FACETS:
        if own[facet]["confirmed"]:
            effective[facet] = {**own[facet]["confirmed"], "from": owner_id}
            source = own[facet]
        elif inherited is not None and (getattr(inherited, facet) or {}).get("confirmed"):
            effective[facet] = {**getattr(inherited, facet)["confirmed"], "from": inherited.owner_id}
            source = getattr(inherited, facet)
        else:
            effective[facet] = None
        if facet == "portrait" and effective[facet] is not None:
            effective[facet]["token"] = source.get("token")
    speaks = row.speaks if row is not None and row.speaks is not None else (
        inherited.speaks if inherited is not None and inherited.speaks is not None else owner_id.startswith("npc/"))
    return {"owner_id": owner_id, "kind": owner_id.split("/", 1)[0], "speaks": speaks,
            "speaks_set": row.speaks if row is not None else None, **own,
            "lines": [line_view(line, (effective["voice"] or {}).get("asset_ref"), (effective["portrait"] or {}).get("asset_ref"))
                      for line in (row.lines if row else [])],
            "type_id": inherited.owner_id if inherited is not None else None, "effective": effective,
            "revision": row.revision if row else 0, "updated_at": iso(row.updated_at) if row else None}


class IdentitiesMixin:
    """Méthodes de l'AccessService pour le bloc identité (mêmes contrôles d'acteur que la préparation)."""
    animation_provider = "default"  # `fake-animation` sur les piles de test (CODEX_ANIMATION_PROVIDER)

    # ---------- utilitaires ----------
    def _identity_owner(self, session, universe_id, owner_id):
        """`npc/<slug>` : un PNJ de l'univers ; `monster/<slug>` : un type de créature (référence rules de l'édition)."""
        if not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id) or len(owner_id) > 200:
            raise DomainError("validation_error")
        if owner_id.startswith("monster/"):
            return None
        entity = session.get(Entity, {"id": owner_id, "universe_id": universe_id})
        if entity is None or entity.type != "npc":
            raise DomainError("not_found")
        return entity

    def _identity_rows(self, session, universe_id, owner_id, entity):
        row = session.get(NpcIdentity, (universe_id, owner_id))
        type_id = monster_owner(entity)
        inherited = session.get(NpcIdentity, (universe_id, type_id)) if type_id else None
        return row, inherited

    def _identity_full(self, session, universe_id, owner_id, entity):
        row, inherited = self._identity_rows(session, universe_id, owner_id, entity)
        result = identity_view(row, owner_id, inherited)
        if entity is not None:
            result["type_id"] = monster_owner(entity)
        # Répliques de scénario : éléments préparés des scènes (préparation du scénario), toujours MJ seul.
        result["scenario_lines"] = [
            {"id": element.id, "owner_id": element.owner_id, "key": element.key, "text": element.text,
             "media": element.media, "status": element.status}
            for element in session.exec(select(PreparedElement).where(
                PreparedElement.universe_id == universe_id, PreparedElement.kind == "npc_line",
                PreparedElement.npc_id == owner_id, PreparedElement.improvised_session.is_(None)).order_by(
                PreparedElement.owner_id, PreparedElement.key))] if entity is not None else []
        return result

    def _player_sees(self, session, version_id, owner_id, campaign_ref, entity):
        """Fiche du PNJ révélée au joueur : dans la version de sa campagne (mémoire de campagne), sinon dans la base."""
        if entity is None:
            return False
        if version_id != entity.universe_id:
            entity = session.get(Entity, {"id": owner_id, "universe_id": version_id})
        return entity is not None and self._revealed(session, version_id, campaign_ref, entity) is not None

    def _identity_writer(self, session, actor, universe_id, campaign_ref):
        """Écriture : l'architecte (service `codex:prepare`) ou un rédacteur de la vue complète ; jamais une version."""
        if architect(actor):
            self._preparer(actor)
            self.repository._universe(session, universe_id)
        else:
            self._full(session, actor, universe_id, campaign_ref, "write")
        if session.get(UniverseVersion, universe_id) is not None:
            raise DomainError("forbidden")  # l'identité appartient à l'univers de base

    @staticmethod
    def _identity_row(session, universe_id, owner_id):
        row = session.get(NpcIdentity, (universe_id, owner_id))
        if row is None:
            row = NpcIdentity(universe_id=universe_id, owner_id=owner_id)
            row.revision = 0
        return row

    @staticmethod
    def _bump(session, row):
        row.revision = (row.revision or 0) + 1
        row.updated_at = utc_now()
        session.add(row)
        session.flush()

    # ---------- lecture ----------
    def get_identity(self, actor, universe_id, owner_id, *, campaign_ref=None):
        """Vue MJ complète, ou projection joueur : la seule présence d'un portrait confirmé d'un PNJ révélé."""
        self._actor(actor, "read")
        version_id = self._route(universe_id, campaign_ref)
        with self.repository.transaction() as session:
            identity_schema(session)
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            entity = self._identity_owner(session, universe_id, owner_id)
            if mode == "full":
                return self._identity_full(session, universe_id, owner_id, entity)
            if not self._player_sees(session, version_id, owner_id, campaign_ref, entity):
                raise DomainError("not_found")
            row, inherited = self._identity_rows(session, universe_id, owner_id, entity)
            view = identity_view(row, owner_id, inherited)
            return {"owner_id": owner_id, "has_portrait": view["effective"]["portrait"] is not None}

    def identity_media(self, actor, universe_id, owner_id, facet, item, *, campaign_ref=None):
        """Référence de l'asset à relayer : candidat (`<n>`), choix confirmé (`confirmed`), réplique (`line:<clé>`) ou
        portrait animé d'une réplique (`animation:<clé>`, ID-14). Un joueur n'obtient que le portrait confirmé d'un PNJ
        révélé, et son jeton (`token`)."""
        self._actor(actor, "read")
        if facet not in (*FACETS, "line", "animation") or not isinstance(item, str):
            raise DomainError("validation_error")
        version_id = self._route(universe_id, campaign_ref)
        with self.repository.transaction() as session:
            identity_schema(session)
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            entity = self._identity_owner(session, universe_id, owner_id)
            row, inherited = self._identity_rows(session, universe_id, owner_id, entity)
            if mode != "full":
                if facet != "portrait" or item not in ("confirmed", "token") or not self._player_sees(
                        session, version_id, owner_id, campaign_ref, entity):
                    raise DomainError("not_found")
            view = identity_view(row, owner_id, inherited)
            if facet == "animation":
                animation = next((line["animation"] for line in view["lines"] if line["key"] == item and line["animated"]), None)
                if animation is None:
                    raise DomainError("not_found")
                if animation.get("asset_ref"):
                    return animation["asset_ref"]
                job_ref = animation["job_ref"]
                found = None
            elif facet == "line":
                found = [line["asset_ref"] for line in view["lines"] if line["key"] == item and line.get("asset_ref")]
            elif item == "confirmed":
                found = [view["effective"][facet]["asset_ref"]] if view["effective"][facet] else []
            elif item == "token" and facet == "portrait":
                token = (view["effective"]["portrait"] or {}).get("token")
                found = [token["asset_ref"]] if token else []
            else:
                found = [value["asset_ref"] for value in view[facet]["candidates"] if value["id"] == item]
            if found is not None:
                if not found:
                    raise DomainError("not_found")
                return found[0]
        return self._animation_video(universe_id, owner_id, job_ref)

    # ---------- portrait animé (ID-14) ----------
    def _animation_video(self, universe_id, owner_id, job_ref):
        """La vidéo d'un job d'animation, relue chez rpg-media hors transaction puis gardée ; en attente : `not_found`."""
        if self.music_media is None:
            raise DomainError("not_found")
        job = self.music_media.music_job(job_ref)
        if job["status"] not in ("done", "failed"):
            raise DomainError("not_found")
        video = "media:asset/" + job["asset_ids"][0] if job["status"] == "done" and job["asset_ids"] else None
        with self.repository.transaction() as session:
            row = session.get(NpcIdentity, (universe_id, owner_id))
            if row is not None:
                # Ni la révision ni la date ne changent : c'est l'état d'un job, pas une modification du créateur.
                row.lines = [{**line, "animation": {**line["animation"], **({"asset_ref": video} if video else {"failed": True})}}
                             if (line.get("animation") or {}).get("job_ref") == job_ref else line for line in row.lines]
                session.add(row)
        if video is None:
            raise DomainError("not_found")
        return video

    def _animate_lines(self, universe_id, owner_ids):
        """Après l'écriture des répliques ou la confirmation d'un portrait : soumet l'animation de chaque réplique prête
        qui n'en a pas pour le portrait et l'audio actuels. rpg-media injoignable ou sans PC de calcul : rien n'est
        bloqué, les répliques restent lisibles avec le portrait fixe ; la prochaine écriture réessaie."""
        media = self.music_media
        if media is None:
            return
        with self.repository.transaction() as session:
            due = []
            for owner_id in owner_ids:
                entity = session.get(Entity, {"id": owner_id, "universe_id": universe_id}) if owner_id.startswith("npc/") else None
                row, inherited = self._identity_rows(session, universe_id, owner_id, entity)
                view = identity_view(row, owner_id, inherited)
                portrait = (view["effective"]["portrait"] or {}).get("asset_ref")
                # Une animation en échec pour ce portrait et cet audio (visage introuvable…) n'est pas redemandée :
                # seuls un nouveau portrait ou un nouvel enregistrement relancent.
                due += [(owner_id, line["key"], portrait, line["asset_ref"]) for line in view["lines"]
                        if portrait is not None and line["status"] == "ready" and not line["animated"]
                        and not failed_here(line, portrait)]
        submitted = []
        for owner_id, key, portrait, audio in due[:MAX_ANIMATIONS]:
            try:
                submitted.append((owner_id, key, {"job_ref": media.submit_animation(universe_id, portrait, audio,
                                                                                    self.animation_provider),
                                                  "of": portrait, "audio": audio}))
            except DomainError as error:
                if error.code == "service_unavailable":
                    break
        if not submitted:
            return
        with self.repository.transaction() as session:
            for owner_id, key, animation in submitted:
                row = session.get(NpcIdentity, (universe_id, owner_id))
                if row is not None:
                    row.lines = [{**line, "animation": animation}
                                 if line["key"] == key and line.get("asset_ref") == animation["audio"] else line
                                 for line in row.lines]
                    session.add(row)

    def _portrait_heirs(self, session, universe_id, owner_id):
        """Le PNJ, ou pour un type de créature chaque PNJ qui en reprend le portrait faute d'en avoir un."""
        if not owner_id.startswith("monster/"):
            return [owner_id]
        return [owner_id, *(npc.id for npc in session.exec(select(Entity).where(Entity.universe_id == universe_id,
                                                                               Entity.type == "npc"))
                            if monster_owner(npc) == owner_id and not ((getattr(session.get(NpcIdentity, (universe_id, npc.id)),
                                                                                "portrait", None) or {}).get("confirmed")))]

    def list_identities(self, actor, universe_id, *, campaign_ref=None):
        """Pour le Studio : PNJ et types de créatures de l'univers (stat blocks et rencontres), avec l'état de chaque volet."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            identity_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            rows = {row.owner_id: row for row in session.exec(select(NpcIdentity).where(NpcIdentity.universe_id == universe_id))}
            owners = {}
            for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id,
                                                            Entity.type.in_(("npc", "encounter"))).order_by(Entity.id)):
                if entity.type == "npc":
                    owners[entity.id] = (entity.name, entity)
                    refs = [monster_owner(entity)]
                else:
                    refs = ["monster/" + creature["rules_ref"]["ref"].split("/", 1)[1]
                            for creature in (entity.data or {}).get("creatures", [])]
                for ref in refs:
                    if ref:
                        owners.setdefault(ref, ({"en": ref.split("/", 1)[1], "fr": None}, None))
            for owner_id in rows:
                if owner_id.startswith("monster/"):
                    owners.setdefault(owner_id, ({"en": owner_id.split("/", 1)[1], "fr": None}, None))
            items = []
            for owner_id in sorted(owners, key=lambda value: (value.startswith("monster/"), value)):
                name, entity = owners[owner_id]
                type_id = monster_owner(entity)
                view = identity_view(rows.get(owner_id), owner_id, rows.get(type_id) if type_id else None)
                items.append({"owner_id": owner_id, "kind": view["kind"], "name": name, "speaks": view["speaks"],
                              "type_id": type_id, "revision": view["revision"],
                              **{facet: view[facet]["status"] for facet in FACETS},
                              "inherited": [facet for facet in FACETS if view["effective"][facet]
                                            and view["effective"][facet]["from"] != owner_id]})
            return {"universe_id": universe_id, "items": items, "total": len(items)}

    # ---------- écriture ----------
    def identity_upload_target(self, actor, universe_id, owner_id, *, campaign_ref=None):
        """Avant l'envoi à rpg-media d'un fichier du créateur : droit d'écriture humain sur l'univers de base."""
        self._actor(actor, "write")
        if actor.token_use != "user":
            raise DomainError("forbidden")
        with self.repository.transaction() as session:
            identity_schema(session)
            self._identity_writer(session, actor, universe_id, campaign_ref)
            self._identity_owner(session, universe_id, owner_id)

    def portrait_token_source(self, actor, universe_id, owner_id, *, campaign_ref=None) -> str:
        """Avant de demander ou d'envoyer un jeton (ID-12) : droit d'écriture humain, portrait confirmé de ce PNJ ou type."""
        if not human_creator(actor):
            raise DomainError("forbidden")  # ni un service ni la passerelle Claude
        self.identity_upload_target(actor, universe_id, owner_id, campaign_ref=campaign_ref)
        with self.repository.transaction() as session:
            row = session.get(NpcIdentity, (universe_id, owner_id))
            confirmed = ((row.portrait if row is not None else None) or {}).get("confirmed")
            if not confirmed:
                raise DomainError("not_found")
            return confirmed["asset_ref"]

    def set_portrait_token(self, actor, universe_id, owner_id, token: PortraitToken, *, campaign_ref=None):
        """Range le jeton du portrait confirmé ; `conflict` si ce portrait a été remplacé entre-temps."""
        self._actor(actor, "write")
        token = PortraitToken.model_validate(token.model_dump())
        if not human_creator(actor):
            raise DomainError("forbidden")
        with self.repository.transaction() as session:
            identity_schema(session)
            self._identity_writer(session, actor, universe_id, campaign_ref)
            entity = self._identity_owner(session, universe_id, owner_id)
            row = session.get(NpcIdentity, (universe_id, owner_id))
            facet = dict((row.portrait if row is not None else None) or {})
            if (facet.get("confirmed") or {}).get("asset_ref") != token.of:
                raise DomainError("conflict")
            facet["token"] = token.model_dump(mode="json", exclude_none=True)
            row.portrait = facet
            self._bump(session, row)
            return self._identity_full(session, universe_id, owner_id, entity)

    def propose_identity(self, actor, universe_id, owner_id, proposal: IdentityProposal, *, campaign_ref=None):
        """Ajoute des candidats à un volet (l'architecte, ou le créateur qui importe son propre fichier)."""
        self._actor(actor, "prepare" if architect(actor) else "write")
        proposal = IdentityProposal.model_validate(proposal.model_dump())
        bounded(proposal.model_dump(mode="json"))
        with self.repository.transaction() as session:
            identity_schema(session)
            self._identity_writer(session, actor, universe_id, campaign_ref)
            entity = self._identity_owner(session, universe_id, owner_id)
            row = self._identity_row(session, universe_id, owner_id)
            facet = dict(getattr(row, proposal.facet) or {})
            serial = facet.get("serial", 0)
            candidates = list(facet.get("candidates", []))
            for candidate in proposal.candidates:
                serial += 1
                candidates.append({"id": str(serial), **candidate.model_dump(mode="json", exclude_none=True),
                                   "proposed_by": actor.sub, "proposed_at": iso(utc_now())})
            facet.update(serial=serial, candidates=candidates[-MAX_CANDIDATES:])
            if proposal.description is not None:
                facet["description"] = proposal.description
            setattr(row, proposal.facet, facet)
            self._bump(session, row)
            return self._identity_full(session, universe_id, owner_id, entity)

    def confirm_identity(self, actor, universe_id, owner_id, confirm: IdentityConfirm, *, campaign_ref=None):
        """Le créateur humain retient un candidat (ID-3) : seulement depuis le Studio, jamais par une IA."""
        self._actor(actor, "write")
        confirm = IdentityConfirm.model_validate(confirm.model_dump())
        # REST du Studio seulement : un outil MCP d'écriture de l'IA (`as_author("ai")`) ne confirme jamais.
        if not human_creator(actor) or self._origin != "manual":
            raise DomainError("forbidden")
        with self.repository.transaction() as session:
            identity_schema(session)
            self._identity_writer(session, actor, universe_id, campaign_ref)
            entity = self._identity_owner(session, universe_id, owner_id)
            row = session.get(NpcIdentity, (universe_id, owner_id))
            if row is None:
                raise DomainError("not_found")
            if row.revision != confirm.expected_revision:
                raise DomainError("conflict")
            facet = dict(getattr(row, confirm.facet) or {})
            chosen = [value for value in facet.get("candidates", []) if value["id"] == confirm.candidate_id]
            if not chosen:
                raise DomainError("not_found")
            facet.update(confirmed=chosen[0], candidates=[], confirmed_by=actor.sub, confirmed_at=iso(utc_now()))
            facet.pop("token", None)  # jeton de l'ancien portrait : le Studio en demande un nouveau (ID-12)
            setattr(row, confirm.facet, facet)
            self._bump(session, row)
            if confirm.facet == "voice":
                # Nouvelle voix : les répliques fétiches et de scénario sont à réenregistrer avec elle (parcours, étape 4),
                # pour ce PNJ ou, pour un type de créature, pour chaque PNJ qui en hérite la voix.
                speakers = [entity] if entity is not None else [
                    npc for npc in session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type == "npc"))
                    if monster_owner(npc) == owner_id and not ((getattr(session.get(NpcIdentity, (universe_id, npc.id)), "voice",
                                                                         None) or {}).get("confirmed"))]
                request_task(session, universe_id, "npc_lines", owner_id, "voice_confirmed")
                for speaker in speakers:
                    if speaker.id != owner_id:
                        request_task(session, universe_id, "npc_lines", speaker.id, "voice_confirmed")
                    for scene_id in scenes_using(session, universe_id, speaker):
                        enqueue(session, universe_id, scene_id, "dependency")
            heirs = self._portrait_heirs(session, universe_id, owner_id) if confirm.facet == "portrait" else []
            view = self._identity_full(session, universe_id, owner_id, entity)
        self._animate_lines(universe_id, heirs)
        return view

    def update_identity(self, actor, universe_id, owner_id, patch: IdentityPatch, *, campaign_ref=None):
        """Parle ou non, descriptions plus précises ; `relaunch` remet les volets choisis en génération (ID-3, ID-4)."""
        self._actor(actor, "write")
        patch = IdentityPatch.model_validate(patch.model_dump())
        with self.repository.transaction() as session:
            identity_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            if session.get(UniverseVersion, universe_id) is not None:
                raise DomainError("forbidden")
            entity = self._identity_owner(session, universe_id, owner_id)
            row = self._identity_row(session, universe_id, owner_id)
            if row.revision != patch.expected_revision:
                raise DomainError("conflict")
            if "speaks" in patch.model_fields_set:
                row.speaks = patch.speaks
            for name, description in patch.descriptions.items():
                setattr(row, name, {**(getattr(row, name) or {}), "description": description})
            for name in patch.relaunch:
                request_task(session, universe_id, FACET_TASKS[name], owner_id, "relaunch")
            self._bump(session, row)
            return self._identity_full(session, universe_id, owner_id, entity)

    def set_identity_lines(self, actor, universe_id, owner_id, submit: LinesSubmit, *, campaign_ref=None):
        """Répliques fétiches. Le texte changé par un humain perd son audio et repart en enregistrement."""
        self._actor(actor, "prepare" if architect(actor) else "write")
        submit = LinesSubmit.model_validate(submit.model_dump())
        bounded(submit.model_dump(mode="json"))
        with self.repository.transaction() as session:
            identity_schema(session)
            self._identity_writer(session, actor, universe_id, campaign_ref)
            entity = self._identity_owner(session, universe_id, owner_id)
            row = self._identity_row(session, universe_id, owner_id)
            lines = {line["key"]: line for line in row.lines}
            human = actor.token_use == "user"
            rerecord = False
            for value in submit.lines:
                line = value.model_dump(mode="json", exclude_none=True)
                line["text"] = value.text.model_dump(exclude_none=True)
                previous = lines.get(value.key)
                if human and value.asset_ref is None and previous and previous.get("asset_ref") and previous["text"] == line["text"]:
                    line.update(asset_ref=previous["asset_ref"], voice_asset_ref=previous["voice_asset_ref"])
                if previous and previous.get("animation") and line.get("asset_ref") == previous.get("asset_ref"):
                    line["animation"] = previous["animation"]  # même audio : son animation reste (ID-14)
                rerecord |= human and "asset_ref" not in line
                lines[value.key] = line
            for key in submit.retire:
                lines.pop(key, None)
            if len(lines) > MAX_LINES:
                raise DomainError("validation_error")
            order = {key: index for index, key in enumerate(SIGNATURE_KEYS)}
            row.lines = sorted(lines.values(), key=lambda line: (order.get(line["key"], len(order)), line["key"]))
            if rerecord:
                request_task(session, universe_id, "npc_lines", owner_id, "lines_changed")
            self._bump(session, row)
            view = self._identity_full(session, universe_id, owner_id, entity)
        self._animate_lines(universe_id, [owner_id])
        return view

    # ---------- matériel de l'agent et suppression ----------
    def _identity_material(self, session, universe_id, owner_id):
        if current_version_in_session(session) < 14 or not OWNER.fullmatch(owner_id or ""):
            return None
        entity = session.get(Entity, {"id": owner_id, "universe_id": universe_id})
        if owner_id.startswith("npc/") and (entity is None or entity.type != "npc"):
            return None
        return self._identity_full(session, universe_id, owner_id, entity if owner_id.startswith("npc/") else None)

    @staticmethod
    def _forget_identity(session, universe_id, entity_id):
        if current_version_in_session(session) < 14:
            return
        row = session.get(NpcIdentity, (universe_id, entity_id))
        if row is not None:
            session.delete(row)
