"""Bibliothèque musicale de l'univers (CDC « Musique générée en local » v1.1, lot 2 : MG-4, MG-5, MG-10, §9, §13 ;
docs/music.md).

- **Demande** (`request_universe_music`) : la préparation du scénario (service `codex:prepare`, lot 3) ou le créateur dans
  le Studio demande un morceau (description, style, scène d'origine). Le codex soumet lui-même le job `music` de rpg-media
  avec son jeton `media:prepare` (et `media:generate`, exigé à la soumission) : rpg-media ne laisse lire un job qu'à son
  demandeur. Une autre graine donne d'autres versions : c'est « une autre version » (MG-5). PC de calcul absent :
  `service_unavailable`, la bibliothèque libre reste la source (jamais de blocage).
- **Suivi** : à chaque lecture de la bibliothèque, le codex relit au plus quelques jobs en attente (30 s entre deux
  lectures d'un même job). Job fini : chaque version devient un morceau « à écouter » ; job en échec : la demande garde son
  code. La scène d'origine repart en préparation (`reason: music`).
- **Écoute et choix** (MG-5) : seul un humain du Studio (jeton utilisateur, hors passerelle Claude) garde, rejette ou
  remet « à écouter » un morceau ; jamais un outil MCP. Garder une version rejette les autres versions encore « à
  écouter » de la même demande (le créateur peut revenir sur ce choix).
- **Jouable sans validation** (MG-10) : un morceau « à écouter » se joue au pupitre, marqué comme tel ; un morceau rejeté
  n'est jamais proposé ni relayé à la table, seul le créateur peut encore l'écouter dans le Studio.
- **MJ seul** : la bibliothèque (descriptions, scènes d'origine) se lit en vue MJ complète ; un joueur reçoit `forbidden`.

La bibliothèque appartient à l'univers de base : une campagne qui joue sur sa version de l'univers lit celle de la base.

**Chansons du monde du jeu** (lot 5 : MG-12 à MG-14, §7) — en option, instrumental par défaut :
- Le créateur demande une chanson dans le Studio (`request_universe_song` : description, style, scène, langue FR ou
  EN). Elle attend ses paroles (`writing`) : rien ne part à rpg-media.
- La préparation (rpg-gm-agents, `songs_to_write` puis `store_song_lyrics`) écrit les paroles depuis le lore et déclare
  les thèmes sensibles qu'elles touchent. Les **lignes** connues ici sont les thèmes retirés du scénario de la scène
  (`lines`) ; des paroles qui en touchent une sont refusées (`failed`, `lyrics_touch_a_line`), jamais proposées.
- Le créateur, seul humain du Studio, valide (`approve`), redemande une écriture avec une consigne (`rewrite`) ou
  abandonne. La validation relit les lignes du scénario (refus `lyrics_touch_a_line`), puis soumet le job chanté avec
  l'empreinte des paroles validées : rpg-media refuse toute chanson sans elle. Valider de nouveau : une autre version.
- Les versions arrivent « à écouter » avec `song` (`id`, `lang`, `lyrics`, `themes`) : la table ne propose pas au
  pupitre une chanson dont un thème est une ligne d'un joueur de la campagne, même posée après coup (MG-14).
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import desc
from sqlmodel import select

from .house_rules import iso
from .identities import architect, human_creator
from .models import Entity, MusicRequest, MusicTrack, Song, utc_now
from .preparation import enqueue
from .repository import DomainError, current_version_in_session
from .schemas import SLUG, SensitiveThemeId, StrictModel

SCHEMA = 24
SONG_SCHEMA = 25
SONG_VERSIONS = 2  # versions d'une chanson (MG-6) : chantées, plus longues à écouter que les morceaux
MAX_PENDING = 10  # demandes en attente par univers : la carte est partagée avec les voix et les images
MAX_TRACKS = 500
CHECKS_PER_READ = 5  # jobs relus par lecture de la bibliothèque
CHECK_EVERY = timedelta(seconds=30)
STATUS_ORDER = {"kept": 0, "to_review": 1, "rejected": 2}
TRACK_ID = re.compile(r"music/[0-9a-f]{12}")
SONG_ID = re.compile(r"song/[0-9a-f]{12}")
MAX_WRITING = 10  # chansons qui attendent leurs paroles, par univers
SceneId = Annotated[str, StringConstraints(pattern=rf"^scene/{SLUG}$", max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class MusicRequestCreate(StrictModel):
    """Ce que la scène demande (MG-2) et le style de l'univers (MG-7 ; docs/music.md de rpg-media)."""
    description: Text
    style: Text | None = None
    scene_id: SceneId | None = None
    bpm: int | None = Field(default=None, ge=40, le=220)
    versions: int = Field(default=3, ge=2, le=3)


class MusicDecision(StrictModel):
    expected_revision: int = Field(ge=1)
    status: Literal["kept", "rejected", "to_review"]


class SongCreate(StrictModel):
    """Une chanson du monde du jeu (MG-12) : chant de taverne, hymne d'une faction, complainte ; FR ou EN (§7)."""
    description: Text
    style: Text | None = None
    scene_id: SceneId | None = None
    lang: Literal["fr", "en"] = "fr"
    note: Text | None = None  # consigne du créateur pour l'écriture


class SongLyrics(StrictModel):
    """Paroles écrites par la préparation et thèmes sensibles qu'elles touchent ; ou l'échec de l'écriture."""
    expected_revision: int = Field(ge=1)
    lyrics: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None = None
    themes: list[SensitiveThemeId] = Field(default_factory=list, max_length=14)
    error_code: Literal["lyrics_touch_a_line", "generation_failed"] | None = None

    @model_validator(mode="after")
    def lyrics_or_error(self):
        if (self.lyrics is None) == (self.error_code is None):
            raise ValueError("lyrics or error_code")
        return self


class SongDecision(StrictModel):
    expected_revision: int = Field(ge=1)
    action: Literal["approve", "rewrite", "abandon"]
    note: Text | None = None


def music_schema(session):
    """La bibliothèque musicale n'existe qu'à partir du schéma 24 (`rpg-codex migrate`)."""
    if current_version_in_session(session) < SCHEMA:
        raise DomainError("schema_not_initialized")


def track_view(track: MusicTrack) -> dict:
    return {"id": track.id, "request_id": track.request_id, "asset_ref": track.asset_ref, "title": track.title,
            "description": track.description, "style": track.style, "scene_id": track.scene_id,
            "duration_seconds": track.duration_seconds, "version": track.version, "version_count": track.version_count,
            "provider": track.provider, "model": track.model, "license": track.license, "status": track.status,
            "decided_by": track.decided_by, "decided_at": iso(track.decided_at) if track.decided_at else None,
            "song": track.song, "revision": track.revision, "created_at": iso(track.created_at),
            "updated_at": iso(track.updated_at)}


def request_view(row: MusicRequest) -> dict:
    return {"id": row.id, "job_ref": row.job_ref, "scene_id": row.scene_id, "description": row.description,
            "style": row.style, "bpm": row.bpm, "versions": row.versions, "seed": row.seed, "status": row.status,
            "error_code": row.error_code, "requested_by": row.requested_by, "song_id": row.song_id,
            "created_at": iso(row.created_at)}


def song_view(row: Song) -> dict:
    return {"id": row.id, "scene_id": row.scene_id, "description": row.description, "style": row.style,
            "lang": row.lang, "note": row.note, "status": row.status, "lyrics": row.lyrics, "themes": row.themes,
            "error_code": row.error_code, "requested_by": row.requested_by, "approved_by": row.approved_by,
            "approved_at": iso(row.approved_at) if row.approved_at else None, "revision": row.revision,
            "created_at": iso(row.created_at), "updated_at": iso(row.updated_at)}


def scene_lines(session, universe_id, scene_id) -> list[str]:
    """Lignes connues du codex pour une scène : les thèmes que le créateur a retirés de son scénario (GF, `removed`).
    Les lignes des joueurs, propres à chaque campagne, sont appliquées par la table au pupitre."""
    get = lambda ident: session.get(Entity, {"id": ident, "universe_id": universe_id}) if ident else None  # noqa: E731
    scene = get(scene_id)
    act = get((scene.data or {}).get("act_id")) if scene is not None else None
    scenario = get((act.data or {}).get("scenario_id")) if act is not None else None
    themes = (scenario.data or {}).get("sensitive_themes") or [] if scenario is not None else []
    return sorted({item["theme"] for item in themes if isinstance(item, dict) and item.get("treatment") == "removed"})


def library(session, universe_id, *, scene_id=None, include_rejected=False) -> dict:
    tracks = select(MusicTrack).where(MusicTrack.universe_id == universe_id)
    requests = select(MusicRequest).where(MusicRequest.universe_id == universe_id, MusicRequest.status != "done")
    if scene_id is not None:
        tracks, requests = tracks.where(MusicTrack.scene_id == scene_id), requests.where(MusicRequest.scene_id == scene_id)
    if not include_rejected:
        tracks = tracks.where(MusicTrack.status != "rejected")
    items = sorted(session.exec(tracks.order_by(desc(MusicTrack.created_at)).limit(MAX_TRACKS)),
                   key=lambda t: (STATUS_ORDER[t.status], -t.created_at.timestamp(), t.request_id, t.version))
    result = {"items": [track_view(track) for track in items],
              "requests": [request_view(row) for row in session.exec(requests.order_by(desc(MusicRequest.created_at)))]}
    if current_version_in_session(session) >= SONG_SCHEMA:
        songs = select(Song).where(Song.universe_id == universe_id, Song.status != "abandoned")
        if scene_id is not None:
            songs = songs.where(Song.scene_id == scene_id)
        result["songs"] = [song_view(row) for row in session.exec(songs.order_by(desc(Song.created_at)).limit(MAX_TRACKS))]
    return result


class MusicMixin:
    """Méthodes de l'AccessService pour la bibliothèque musicale de l'univers."""
    music_media = None  # client rpg-media `media:generate media:prepare media:read` (core/media.py, PreparedMedia), posé par le runtime
    music_provider = "default"  # `fake-music` sur les piles de test (CODEX_MUSIC_PROVIDER)
    # Fournis par AccessService (contrôles d'acteur et de contexte communs à toutes les ressources).
    repository: Any
    _origin: str
    _actor: Any
    _preparer: Any
    _full: Any
    _version_of: Any

    def _music_base(self, session, actor, universe_id, campaign_ref, operation):
        """Vue MJ complète de l'univers de base, ou l'agent de préparation ; jamais une version de campagne."""
        music_schema(session)
        if architect(actor):
            self._preparer(actor)
            universe = self.repository._universe(session, universe_id)
        else:
            universe = self._full(session, actor, universe_id, campaign_ref, operation)
        if self._version_of(session, universe_id) is not None:
            raise DomainError("not_found")
        return universe

    @staticmethod
    def _track(session, universe_id, track_id):
        if not isinstance(track_id, str) or not TRACK_ID.fullmatch(track_id):
            raise DomainError("validation_error")
        track = session.get(MusicTrack, (track_id, universe_id))
        if track is None:
            raise DomainError("not_found")
        return track

    def list_universe_music(self, actor, universe_id, *, campaign_ref=None, scene_id=None, include_rejected=False):
        self._actor(actor, "prepare" if architect(actor) else "read")
        if scene_id is not None and not re.fullmatch(rf"scene/{SLUG}", scene_id) or type(include_rejected) is not bool:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, campaign_ref, "read")
        self._follow_music_jobs(universe_id)
        with self.repository.transaction() as session:
            # Droits relus dans la transaction de lecture : elle porte le filtre d'une campagne partagée (sharing.py).
            self._music_base(session, actor, universe_id, campaign_ref, "read")
            return library(session, universe_id, scene_id=scene_id, include_rejected=include_rejected)

    def _follow_music_jobs(self, universe_id):
        """Relit quelques jobs en attente ; rpg-media injoignable : la demande reste en attente, rien n'est bloqué."""
        media = self.music_media
        if media is None:
            return
        with self.repository.transaction() as session:
            due = utc_now() - CHECK_EVERY
            rows = [row for row in session.exec(select(MusicRequest).where(
                MusicRequest.universe_id == universe_id, MusicRequest.status == "pending").order_by(MusicRequest.checked_at))
                if row.checked_at is None or _aware(row.checked_at) < due][:CHECKS_PER_READ]
            pending = [(row.id, row.job_ref) for row in rows]
            for row in rows:
                # Relue avant l'appel : rpg-media lent ou en panne n'est pas réinterrogé à chaque lecture, et une
                # lecture concurrente ne relit pas le même job.
                row.checked_at = utc_now()
                session.add(row)
        for request_id, job_ref in pending:
            try:
                job = media.music_job(job_ref)
                assets = []
                if job["status"] == "done":
                    for ident in job["asset_ids"]:
                        try:
                            assets.append((ident, media.music_asset(ident, universe_id)))
                        except DomainError as error:
                            if error.code != "not_found":
                                raise
            except DomainError:
                continue
            self._store_music_job(universe_id, request_id, job, assets)

    def _store_music_job(self, universe_id, request_id, job, assets):
        with self.repository.transaction() as session:
            row = session.exec(select(MusicRequest).where(MusicRequest.universe_id == universe_id,
                                                          MusicRequest.id == request_id).with_for_update()).first()
            if row is None or row.status != "pending":
                return  # une autre lecture a déjà rangé ce job
            if job["status"] == "done" and assets:
                for version, (ident, meta) in enumerate(assets, start=1):
                    ref = "media:asset/" + ident
                    if session.exec(select(MusicTrack).where(MusicTrack.universe_id == universe_id,
                                                             MusicTrack.asset_ref == ref)).first() is not None:
                        continue
                    sung = row.song  # paroles et thèmes validés, jamais ceux d'une réécriture faite depuis
                    session.add(MusicTrack(id="music/" + secrets.token_hex(6), universe_id=universe_id,
                                           request_id=row.id, asset_ref=ref, version=version, version_count=len(assets),
                                           title=f"{row.description} — version {version}", description=row.description,
                                           style=row.style, scene_id=row.scene_id, song=sung, **meta))
                row.status = "done"
            elif job["status"] in ("done", "failed"):
                row.status, row.error_code = "failed", job.get("error_code") or "no_version"
            if row.status != "pending":
                row.revision += 1
                row.updated_at = utc_now()
                self._music_scene(session, universe_id, row.scene_id)
            session.add(row)

    @staticmethod
    def _music_scene(session, universe_id, scene_id):
        """La scène d'origine repart en préparation : l'agent y place le morceau gardé (lot 3)."""
        if scene_id and session.get(Entity, {"id": scene_id, "universe_id": universe_id}) is not None:
            enqueue(session, universe_id, scene_id, reason="music")

    def request_universe_music(self, actor, universe_id, value: MusicRequestCreate, *, campaign_ref=None):
        """Nouvelle demande (ou « une autre version » : même description, autre graine). Agent de préparation ou
        personne qui écrit dans l'univers."""
        self._actor(actor, "prepare" if architect(actor) else "write")
        value = MusicRequestCreate.model_validate(value.model_dump())
        if self.music_media is None:
            raise DomainError("service_unavailable")
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, campaign_ref, "write")
            if value.scene_id is not None:
                scene = session.get(Entity, {"id": value.scene_id, "universe_id": universe_id})
                if scene is None or scene.type != "scene":
                    raise DomainError("not_found")
            waiting = session.exec(select(MusicRequest).where(MusicRequest.universe_id == universe_id,
                                                              MusicRequest.status == "pending")).all()
            if len(waiting) >= MAX_PENDING:
                raise DomainError("conflict")
        seed = secrets.randbelow(2**31)
        music = {"description": value.description, "style": value.style, "lang": "fr", "versions": value.versions,
                 "seed": seed, "bpm": value.bpm, "scene_ref": "codex:" + value.scene_id if value.scene_id else None}
        job_ref = self.music_media.submit_music(universe_id, {key: item for key, item in music.items() if item is not None},
                                                self.music_provider)
        with self.repository.transaction() as session:
            row = MusicRequest(id="music-request/" + secrets.token_hex(6), universe_id=universe_id, job_ref=job_ref,
                               scene_id=value.scene_id, description=value.description, style=value.style, bpm=value.bpm,
                               versions=value.versions, seed=seed, requested_by=actor.sub)
            session.add(row)
            session.flush()
            return request_view(row)

    def decide_universe_music(self, actor, universe_id, track_id, decision: MusicDecision, *, campaign_ref=None):
        """Garder, rejeter ou remettre « à écouter » (MG-5) : un humain du Studio seulement, jamais une IA."""
        self._actor(actor, "write")
        decision = MusicDecision.model_validate(decision.model_dump())
        if not human_creator(actor) or self._origin != "manual":
            raise DomainError("forbidden")
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, campaign_ref, "write")
            track = self._track(session, universe_id, track_id)
            if track.revision != decision.expected_revision:
                raise DomainError("conflict")
            now = utc_now()
            changed = [track]
            if decision.status == "kept":
                changed += [other for other in session.exec(select(MusicTrack).where(
                    MusicTrack.universe_id == universe_id, MusicTrack.request_id == track.request_id,
                    MusicTrack.status == "to_review", MusicTrack.id != track.id))]
            for row in changed:
                row.status = decision.status if row is track else "rejected"
                row.decided_by, row.decided_at = (actor.sub, now) if row.status != "to_review" else (None, None)
                row.revision += 1
                row.updated_at = now
                session.add(row)
            self._music_scene(session, universe_id, track.scene_id)
            session.flush()
            return track_view(track)

    # --- Chansons du monde du jeu (lot 5) -------------------------------------------------------------------------

    @staticmethod
    def _song(session, universe_id, song_id, *, lock=False):
        if not isinstance(song_id, str) or not SONG_ID.fullmatch(song_id):
            raise DomainError("validation_error")
        query = select(Song).where(Song.universe_id == universe_id, Song.id == song_id)
        row = session.exec(query.with_for_update() if lock else query).first()
        if row is None:
            raise DomainError("not_found")
        return row

    @staticmethod
    def _touch(row: Song, **changes):
        for key, value in changes.items():
            setattr(row, key, value)
        row.revision += 1
        row.updated_at = utc_now()

    def request_universe_song(self, actor, universe_id, value: SongCreate, *, campaign_ref=None):
        """Une chanson attend ses paroles (MG-13) : agent de préparation ou personne qui écrit dans l'univers."""
        self._actor(actor, "prepare" if architect(actor) else "write")
        value = SongCreate.model_validate(value.model_dump())
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, campaign_ref, "write")
            if current_version_in_session(session) < SONG_SCHEMA:
                raise DomainError("schema_not_initialized")
            if value.scene_id is not None:
                scene = session.get(Entity, {"id": value.scene_id, "universe_id": universe_id})
                if scene is None or scene.type != "scene":
                    raise DomainError("not_found")
            writing = session.exec(select(Song).where(Song.universe_id == universe_id, Song.status == "writing")).all()
            if len(writing) >= MAX_WRITING:
                raise DomainError("conflict")
            row = Song(id="song/" + secrets.token_hex(6), universe_id=universe_id, scene_id=value.scene_id,
                       description=value.description, style=value.style, lang=value.lang, note=value.note,
                       requested_by=actor.sub)
            session.add(row)
            session.flush()
            return song_view(row)

    def songs_to_write(self, actor, *, limit=10):
        """Chansons qui attendent leurs paroles, de la plus ancienne à la plus récente, avec les lignes à éviter."""
        self._preparer(actor)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            if current_version_in_session(session) < SONG_SCHEMA:
                return {"items": []}
            rows = session.exec(select(Song).where(Song.status == "writing").order_by(Song.updated_at, Song.id).limit(limit))
            return {"items": [{**song_view(row), "universe_id": row.universe_id, "previous_lyrics": row.previous_lyrics,
                               "lines": scene_lines(session, row.universe_id, row.scene_id)} for row in rows]}

    def store_song_lyrics(self, actor, universe_id, song_id, value: SongLyrics):
        """Paroles écrites par la préparation, jamais par une autre main (MG-13). Paroles qui touchent une ligne du
        scénario : refusées, la chanson échoue avec `lyrics_touch_a_line` (MG-14)."""
        self._preparer(actor)
        value = SongLyrics.model_validate(value.model_dump())
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, None, "write")
            row = self._song(session, universe_id, song_id, lock=True)
            if row.status != "writing" or row.revision != value.expected_revision:
                raise DomainError("conflict")
            touched = set(value.themes) & set(scene_lines(session, universe_id, row.scene_id))
            if value.error_code or touched:
                self._touch(row, status="failed", error_code=value.error_code or "lyrics_touch_a_line", lyrics=None,
                            themes=[])
            else:
                self._touch(row, status="to_validate", error_code=None, lyrics=value.lyrics,
                            themes=[theme for theme in dict.fromkeys(value.themes)])
            session.add(row)
            session.flush()
            return song_view(row)

    def decide_universe_song(self, actor, universe_id, song_id, decision: SongDecision, *, campaign_ref=None):
        """Valider (puis générer), redemander une écriture ou abandonner : un humain du Studio seulement (MG-13)."""
        self._actor(actor, "write")
        decision = SongDecision.model_validate(decision.model_dump())
        if not human_creator(actor) or self._origin != "manual":
            raise DomainError("forbidden")
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, campaign_ref, "write")
            row = self._song(session, universe_id, song_id, lock=True)
            if row.revision != decision.expected_revision:
                raise DomainError("conflict")
            if decision.action == "abandon":
                self._touch(row, status="abandoned")
            elif decision.action == "rewrite":
                if row.status == "writing":
                    raise DomainError("conflict")
                self._touch(row, status="writing", note=decision.note or row.note, previous_lyrics=row.lyrics,
                            lyrics=None, themes=[], error_code=None, approved_by=None, approved_at=None)
            else:
                if row.status not in ("to_validate", "approved") or not row.lyrics:
                    raise DomainError("conflict")
                if set(row.themes) & set(scene_lines(session, universe_id, row.scene_id)):
                    raise DomainError("lyrics_touch_a_line")
                if self.music_media is None:
                    raise DomainError("service_unavailable")
                waiting = session.exec(select(MusicRequest).where(MusicRequest.universe_id == universe_id,
                                                                  MusicRequest.status == "pending")).all()
                if len(waiting) >= MAX_PENDING:
                    raise DomainError("conflict")
            session.add(row)
            session.flush()
            if decision.action != "approve":
                return song_view(row)
            song = {"id": row.id, "lyrics": row.lyrics, "lang": row.lang, "description": row.description,
                    "style": row.style, "scene_id": row.scene_id, "revision": row.revision, "themes": list(row.themes)}
        # Hors transaction : l'appel à rpg-media ne garde pas de verrou ouvert.
        now, seed = utc_now(), secrets.randbelow(2**31)
        approval = {"by": actor.sub, "at": iso(now),
                    "lyrics_sha256": hashlib.sha256(song["lyrics"].encode()).hexdigest()}
        music = {"description": song["description"], "style": song["style"], "lang": song["lang"],
                 "versions": SONG_VERSIONS, "seed": seed,
                 "scene_ref": "codex:" + song["scene_id"] if song["scene_id"] else None,
                 "song": {"lyrics": song["lyrics"], "lang": song["lang"], "approval": approval}}
        job_ref = self.music_media.submit_music(universe_id, {key: item for key, item in music.items() if item is not None},
                                                self.music_provider)
        with self.repository.transaction() as session:
            row = self._song(session, universe_id, song_id, lock=True)
            # Le job est soumis avec les paroles validées par cet humain : il est toujours suivi (jamais orphelin). Si la
            # chanson a changé pendant l'appel (réécrite, abandonnée), son statut reste celui que le créateur a choisi.
            if row.revision == song["revision"]:
                self._touch(row, status="approved", approved_by=actor.sub, approved_at=now)
                session.add(row)
            session.add(MusicRequest(id="music-request/" + secrets.token_hex(6), universe_id=universe_id,
                                     job_ref=job_ref, scene_id=song["scene_id"], description=song["description"],
                                     style=song["style"], versions=SONG_VERSIONS, seed=seed, requested_by=actor.sub,
                                     song_id=row.id, song={"id": song["id"], "lang": song["lang"],
                                                           "lyrics": song["lyrics"], "themes": song["themes"]}))
            session.flush()
            return song_view(row)

    def universe_music_asset(self, actor, universe_id, track_id, *, campaign_ref=None) -> str:
        """Référence du fichier à relayer. Un morceau rejeté ne s'écoute plus que dans le Studio, par un humain."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._music_base(session, actor, universe_id, campaign_ref, "read")
            track = self._track(session, universe_id, track_id)
            if track.status == "rejected" and not human_creator(actor):
                raise DomainError("not_found")
            return track.asset_ref

    def rejected_music(self, universe_id, asset_ref) -> bool:
        """Un fichier préparé qui est un morceau rejeté n'est jamais relayé à la table (MG-5)."""
        with self.repository.transaction() as session:
            if current_version_in_session(session) < SCHEMA:
                return False
            return session.exec(select(MusicTrack).where(MusicTrack.universe_id == universe_id,
                                                         MusicTrack.asset_ref == asset_ref,
                                                         MusicTrack.status == "rejected")).first() is not None


def _aware(value):
    from datetime import timezone
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
