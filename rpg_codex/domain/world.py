"""Monde partagé, lot 3 (CDC « Partage d'univers, monde partagé et co-création », PU-5 à PU-12).

- Le créateur relie plusieurs campagnes de son univers à une **version commune**, un monde partagé (PU-8). Chaque
  campagne garde sa version de l'univers et ses scénarios (PU-5) : le monde partagé ne porte que ses événements officiels.
- Un **événement marquant** est proposé par l'IA à partir de la mémoire de campagne (ou par le MJ lui-même) ; seul le MJ
  humain de la campagne le rend **officiel**, après l'avoir relu et corrigé : rien d'autre ne remonte (PU-9, PU-12).
- Les autres campagnes du monde en tiennent compte à leur séance suivante : leur MJ (humain ou IA) lit les nouvelles
  officielles qu'il n'a pas encore vues, avec la rumeur qu'en entendent leurs joueurs (PU-10).
- Un événement validé qui touche un élément du monde déjà touché par un événement officiel qu'elle n'avait pas encore vu
  est **en conflit** : il ne part dans aucune campagne tant que le créateur n'a pas tranché (PU-11).
- Tout passe par le MJ de la campagne : un joueur, même MJ d'une autre campagne du monde, n'en voit rien (PU-6).
"""
from __future__ import annotations

import re
from uuid import uuid4

from sqlalchemy import func
from sqlmodel import select

from .models import CampaignUniverse, Entity, UniverseVersion, World, WorldCampaign, WorldEvent, utc_now
from .repository import DomainError, current_version_in_session
from .schemas import SLUG
from .sharing import SCENARIO_TYPES

MAX_PROPOSALS = 20
MAX_RESOURCES = 20
TEXTS = {"title": 200, "summary": 2000, "rumor": 1000}
ORIGIN_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")
EVENT_ID = re.compile(r"event/[0-9a-f]{32}")


def _text(value, size):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > size:
        raise DomainError("validation_error")
    return value.strip()


class WorldMixin:
    """Méthodes de l'AccessService pour le monde partagé entre campagnes."""

    @staticmethod
    def _world_ready(session):
        if current_version_in_session(session) < 28:
            raise DomainError("schema_not_initialized")

    @staticmethod
    def _world_id(world_id):
        if not isinstance(world_id, str) or not re.fullmatch("world/" + SLUG, world_id):
            raise DomainError("validation_error")
        return world_id

    def _shared_world(self, session, universe_id, world_id):
        world = session.get(World, (universe_id, self._world_id(world_id)))
        if world is None:
            raise DomainError("not_found")
        return world

    def _world_gm(self, session, actor, universe_id, campaign_ref, operation):
        """Rattachement au monde de la campagne, pour son MJ (humain, ou service délégué pour cette campagne).

        Le créateur lui-même n'y entre que s'il est MJ de la campagne : ce qu'elle propose sans l'avoir validé reste à elle
        (PU-12). Un joueur, ou un MJ d'une autre campagne, reçoit la même réponse qu'une campagne inconnue (PU-6)."""
        self._actor(actor, operation)
        self._campaign(campaign_ref)
        # Droits de lecture sur la campagne, scope de l'opération seul : le MJ IA demande un jeton par outil (codex:write).
        _, mode = self._authorize(session, actor, universe_id, campaign_ref, "read", scope=operation)
        if mode != "full" or actor.campaigns.get(campaign_ref) != "gm" or self._version_of(session, universe_id) is not None:
            raise DomainError("not_found")
        self._world_ready(session)
        # Rôle COURANT de MJ, même en lecture (le créateur n'y passe pas autrement). Un service délégué pour la campagne,
        # même en lecture seule comme le MJ IA, propose et marque les nouvelles vues avec le scope codex:write de son
        # jeton (`_actor`) : rien de cela n'écrit dans l'univers ni dans sa version.
        self._current(actor, campaign_ref, role="gm")
        link = session.get(WorldCampaign, (campaign_ref, universe_id))
        if link is None:
            raise DomainError("not_found")
        return link

    def _visible_ids(self, session, universe_id, campaign_ref, resource_ids):
        """Éléments de l'événement que la campagne connaît (sa version, sans les scénarios qu'elle n'a pas reçus)."""
        if not resource_ids:
            return []
        target = universe_id
        if campaign_ref is not None:
            version = session.exec(select(UniverseVersion).where(
                UniverseVersion.base_id == universe_id, UniverseVersion.campaign_ref == campaign_ref)).first()
            target = version.universe_id if version is not None else universe_id
        found = set(session.exec(select(Entity.id).where(Entity.universe_id == target, Entity.id.in_(resource_ids),
                                                         Entity.type.not_in(SCENARIO_TYPES))))
        return [value for value in resource_ids if value in found]

    def _world_resources(self, session, universe_id, resource_ids):
        """Éléments de l'univers de base que l'événement touche : jamais un élément de scénario (chaque campagne a les
        siens, PU-5) ni un élément inconnu de la base (improvisé dans une seule campagne) ; ils sont écartés en silence."""
        if resource_ids is None:
            return []
        if (not isinstance(resource_ids, list) or len(resource_ids) > MAX_RESOURCES
                or any(not isinstance(value, str) or len(value) > 200 for value in resource_ids)):
            raise DomainError("validation_error")
        return self._visible_ids(session, universe_id, None, list(dict.fromkeys(resource_ids)))

    @staticmethod
    def _next_seq(session, universe_id, world_id):
        last = session.exec(select(func.max(WorldEvent.seq)).where(
            WorldEvent.universe_id == universe_id, WorldEvent.world_id == world_id)).one()
        return (last or 0) + 1

    def _event_view(self, session, row, campaign_ref=None):
        """Événement tel que le voit le créateur (`campaign_ref` absent) ou le MJ d'une campagne du monde, qui ne connaît
        des autres campagnes que leurs événements officiels, sans savoir laquelle les a vécus."""
        value = {"id": row.id, "world_id": row.world_id, "status": row.status, "title": row.title, "summary": row.summary,
                 "rumor": row.rumor, "seq": row.seq, "created_at": row.created_at, "updated_at": row.updated_at}
        if campaign_ref is None:
            value.update(resource_ids=list(row.resource_ids), origin_campaign_ref=row.origin_campaign_ref,
                         conflict_with=list(row.conflict_with))
        else:
            value.update(resource_ids=self._visible_ids(session, row.universe_id, campaign_ref, list(row.resource_ids)),
                         origin="own" if row.origin_campaign_ref == campaign_ref else "other")
        return value

    def _world_event(self, session, universe_id, event_id):
        if not isinstance(event_id, str) or not EVENT_ID.fullmatch(event_id):
            raise DomainError("validation_error")
        row = session.get(WorldEvent, (universe_id, event_id))
        if row is None:
            raise DomainError("not_found")
        return row

    @staticmethod
    def _edit_event(row, edits):
        for field, size in TEXTS.items():
            if edits.get(field) is not None:
                setattr(row, field, _text(edits[field], size))

    # ---- réglages du créateur (PU-8) ----
    def list_worlds(self, actor, universe_id):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            self._world_ready(session)
            links = {}
            for row in session.exec(select(WorldCampaign).where(WorldCampaign.universe_id == universe_id)
                                    .order_by(WorldCampaign.campaign_ref)):
                links.setdefault(row.world_id, []).append(row.campaign_ref)
            conflicts = {}
            for row in session.exec(select(WorldEvent).where(WorldEvent.universe_id == universe_id,
                                                             WorldEvent.status == "conflict")):
                conflicts[row.world_id] = conflicts.get(row.world_id, 0) + 1
            return {"items": [{"world_id": world.id, "name": world.name, "campaigns": links.get(world.id, []),
                               "conflicts": conflicts.get(world.id, 0)}
                              for world in session.exec(select(World).where(World.universe_id == universe_id).order_by(World.id))]}

    def set_world(self, actor, universe_id, world_id, name):
        """Crée ou renomme un monde partagé de l'univers (créateur seul)."""
        self._world_id(world_id)
        name = _text(name, 200)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._world_ready(session)
            world = session.get(World, (universe_id, world_id)) or World(universe_id=universe_id, id=world_id, name=name)
            world.name = name
            session.add(world)
            return {"world_id": world_id, "name": name}

    def link_world_campaign(self, actor, universe_id, world_id, campaign_ref):
        """Relie une campagne de l'univers au monde partagé (PU-8). Elle part de l'état présent du monde : les
        événements officiels déjà connus forment sa chronique, pas ses nouvelles."""
        self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._world_ready(session)
            world = self._shared_world(session, universe_id, world_id)
            if session.get(CampaignUniverse, (campaign_ref, universe_id)) is None:
                raise DomainError("not_found")
            link = session.get(WorldCampaign, (campaign_ref, universe_id))
            if link is not None and link.world_id != world.id:
                raise DomainError("conflict")  # une campagne vit dans un seul monde
            if link is None:
                link = WorldCampaign(campaign_ref=campaign_ref, universe_id=universe_id, world_id=world.id,
                                     seen_seq=self._next_seq(session, universe_id, world.id) - 1)
                session.add(link)
            return {"world_id": world.id, "campaign_ref": campaign_ref}

    def unlink_world_campaign(self, actor, universe_id, world_id, campaign_ref):
        self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._world_ready(session)
            world = self._shared_world(session, universe_id, world_id)
            link = session.get(WorldCampaign, (campaign_ref, universe_id))
            if link is None or link.world_id != world.id:
                raise DomainError("not_found")
            self._leave_world(session, universe_id, campaign_ref)

    @staticmethod
    def _leave_world(session, universe_id, campaign_ref):
        """La campagne quitte le monde : ce qu'elle n'a pas rendu officiel part avec elle (PU-12) ; l'histoire reste."""
        if current_version_in_session(session) < 28:
            return
        link = session.get(WorldCampaign, (campaign_ref, universe_id))
        if link is not None:
            session.delete(link)
        for row in session.exec(select(WorldEvent).where(WorldEvent.universe_id == universe_id,
                                                         WorldEvent.origin_campaign_ref == campaign_ref,
                                                         WorldEvent.status.in_(("proposed", "dismissed")))):
            session.delete(row)

    def world_conflicts(self, actor, universe_id):
        """Événements officiels, en conflit ou rejetés de tous les mondes de l'univers (créateur seul, PU-11)."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            self._world_ready(session)
            rows = session.exec(select(WorldEvent).where(
                WorldEvent.universe_id == universe_id, WorldEvent.status.in_(("official", "conflict", "rejected")))
                .order_by(WorldEvent.created_at, WorldEvent.id))
            items = [self._event_view(session, row) for row in rows]
            return {"items": items, "conflicts": sum(item["status"] == "conflict" for item in items)}

    def resolve_world_event(self, actor, universe_id, event_id, decision, **edits):
        """Le créateur tranche un conflit (PU-11) : l'événement devient officiel (éventuellement réécrit) ou est rejeté."""
        if decision not in ("official", "rejected"):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._world_ready(session)
            row = self._world_event(session, universe_id, event_id)
            if row.status != "conflict":
                raise DomainError("conflict")
            self._edit_event(row, edits)
            row.status, row.decided_by, row.updated_at = decision, actor.sub, utc_now()
            if decision == "official":
                row.seq = self._next_seq(session, universe_id, row.world_id)
            session.add(row)
            return self._event_view(session, row)

    # ---- campagne : MJ humain ou MJ IA délégué ----
    def propose_world_events(self, actor, universe_id, *, campaign_ref, proposals):
        """Propositions d'événements marquants (IA à partir de la mémoire, ou MJ) ; rien ne sort de la campagne avant la
        validation de son MJ. Idempotent par `origin_key` (entrée de la mémoire)."""
        if not isinstance(proposals, list) or not 1 <= len(proposals) <= MAX_PROPOSALS:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            link = self._world_gm(session, actor, universe_id, campaign_ref, "write")
            created, skipped = [], []
            for proposal in proposals:
                if not isinstance(proposal, dict) or set(proposal) - {"title", "summary", "rumor", "resource_ids", "origin_key"}:
                    raise DomainError("validation_error")
                key = proposal.get("origin_key")
                if key is not None and (not isinstance(key, str) or not ORIGIN_KEY.fullmatch(key)):
                    raise DomainError("validation_error")
                texts = {field: _text(proposal.get(field), size) for field, size in TEXTS.items()}
                resources = self._world_resources(session, universe_id, proposal.get("resource_ids"))
                if key is not None and session.exec(select(WorldEvent.id).where(
                        WorldEvent.universe_id == universe_id, WorldEvent.origin_campaign_ref == campaign_ref,
                        WorldEvent.origin_key == key)).first() is not None:
                    skipped.append(key)
                    continue
                row = WorldEvent(universe_id=universe_id, id=f"event/{uuid4().hex}", world_id=link.world_id,
                                 origin_campaign_ref=campaign_ref, origin_key=key, resource_ids=resources,
                                 proposed_by=actor.sub, **texts)
                session.add(row)
                session.flush()
                created.append(self._event_view(session, row, campaign_ref))
            return {"created": created, "skipped": skipped}

    def world_events(self, actor, universe_id, *, campaign_ref):
        """Ce que voit le MJ de la campagne : ses propres événements (à valider, écartés, officiels, en conflit, rejetés)
        et la chronique officielle des autres campagnes du monde."""
        with self.repository.transaction() as session:
            link = self._world_gm(session, actor, universe_id, campaign_ref, "read")
            world = self._shared_world(session, universe_id, link.world_id)
            rows = session.exec(select(WorldEvent).where(WorldEvent.universe_id == universe_id,
                                                         WorldEvent.world_id == link.world_id)
                                .order_by(WorldEvent.created_at, WorldEvent.id))
            items = [self._event_view(session, row, campaign_ref) for row in rows
                     if row.origin_campaign_ref == campaign_ref or row.status == "official"]
            return {"world_id": world.id, "name": world.name, "seen_seq": link.seen_seq, "items": items}

    def validate_world_event(self, actor, universe_id, event_id, *, campaign_ref, decision, **edits):
        """Le MJ humain de la campagne rend l'événement officiel (relu, corrigé) ou l'écarte (PU-9, PU-12).

        Officiel, il part dans les autres campagnes, sauf s'il touche un élément du monde qu'un événement officiel encore
        inconnu de cette campagne a déjà changé : il est alors en conflit, et le créateur tranche (PU-11). Un événement
        d'une autre campagne encore en conflit n'entre pas en compte : il n'est pas publié, rien ne doit le trahir."""
        if decision not in ("official", "dismissed"):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            link = self._world_gm(session, actor, universe_id, campaign_ref, "write")
            if actor.token_use != "user":
                raise DomainError("forbidden")  # le MJ IA propose, seul un MJ humain valide
            row = self._world_event(session, universe_id, event_id)
            if row.origin_campaign_ref != campaign_ref or row.world_id != link.world_id:
                raise DomainError("not_found")
            if row.status != "proposed":
                raise DomainError("conflict")
            self._edit_event(row, edits)
            if edits.get("resource_ids") is not None:
                row.resource_ids = self._world_resources(session, universe_id, edits["resource_ids"])
            row.validated_by, row.updated_at = actor.sub, utc_now()
            if decision == "dismissed":
                row.status = "dismissed"
            else:
                touched = set(row.resource_ids)
                clash = [other.id for other in session.exec(select(WorldEvent).where(
                    WorldEvent.universe_id == universe_id, WorldEvent.world_id == link.world_id,
                    WorldEvent.origin_campaign_ref != campaign_ref, WorldEvent.status == "official",
                    WorldEvent.seq > link.seen_seq)) if touched & set(other.resource_ids)]
                row.conflict_with = sorted(clash)
                row.status = "conflict" if clash else "official"
                row.seq = None if clash else self._next_seq(session, universe_id, link.world_id)
            session.add(row)
            return self._event_view(session, row, campaign_ref)

    def world_news(self, actor, universe_id, *, campaign_ref):
        """Nouvelles du monde pour la séance suivante (PU-10) : événements officiels des autres campagnes que son MJ n'a
        pas encore vus, avec la rumeur pour ses joueurs. `upto_seq` est à rendre à `mark_world_news_seen`."""
        with self.repository.transaction() as session:
            link = self._world_gm(session, actor, universe_id, campaign_ref, "read")
            world = self._shared_world(session, universe_id, link.world_id)
            rows = list(session.exec(select(WorldEvent).where(
                WorldEvent.universe_id == universe_id, WorldEvent.world_id == link.world_id, WorldEvent.status == "official",
                WorldEvent.seq > link.seen_seq).order_by(WorldEvent.seq)))
            items = [self._event_view(session, row, campaign_ref) for row in rows if row.origin_campaign_ref != campaign_ref]
            return {"world_id": world.id, "name": world.name, "upto_seq": max([link.seen_seq, *(row.seq for row in rows)]),
                    "items": items}

    def mark_world_news_seen(self, actor, universe_id, *, campaign_ref, upto_seq):
        if type(upto_seq) is not int or upto_seq < 0:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            link = self._world_gm(session, actor, universe_id, campaign_ref, "write")
            last = self._next_seq(session, universe_id, link.world_id) - 1
            link.seen_seq = max(link.seen_seq, min(upto_seq, last))
            session.add(link)
            return {"world_id": link.world_id, "seen_seq": link.seen_seq}
