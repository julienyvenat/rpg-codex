"""Partage d'univers, lot 0 (CDC « Partage d'univers, monde partagé et co-création », PU-1 à PU-4).

- Un univers a un niveau de partage choisi par son créateur : ``private`` (par défaut), ``people`` (personnes choisies)
  ou ``public`` (PU-1). Un scénario se partage **à part**, avec les mêmes niveaux (PU-3).
- Le membre qui reçoit l'univers le voit, sans campagne, comme un catalogue : son nom, son créateur, les scénarios qui
  lui sont partagés à part. Pour le faire jouer, il le rattache à sa campagne : elle reçoit **sa version**, copiée sans
  les scénarios (actes, scènes, rencontres, indices) qu'il n'a pas reçus ; il y voit les secrets de l'univers (PU-4).
- Ce que la campagne lit encore sur l'univers de base (cartes, musique, tables…) passe par le même filtre, posé sur la
  session SQL : les éléments retenus n'existent pas pour elle, quelle que soit la façade (REST, MCP, MJ IA).
- Retirer un partage n'empêche que les nouveaux rattachements : une campagne commencée garde sa version (PU-16).

Lot 1 (PU-13 à PU-16) :
- Le créateur est crédité partout (``creator_sub``) : sur l'univers, dans la campagne qui le joue, sur une copie.
- Si le créateur l'autorise (``copy_allowed``), qui reçoit l'univers s'en fait une **copie à soi**, sans les scénarios qu'il
  n'a pas reçus ; l'original n'est jamais touché. La copie garde, par élément, le contenu de l'original qu'elle a vu en
  dernier : ce que le créateur améliore ensuite lui est **proposé**, comme aux campagnes, jamais appliqué d'office.
- Retirer le partage ou la permission ne reprend rien : copies et campagnes commencées restent telles quelles.
"""
from __future__ import annotations

import re

from sqlalchemy import and_, event, not_, or_
from sqlalchemy.orm import Session, with_loader_criteria
from sqlmodel import select

from .models import (DocumentSegment, Entity, Improvisation, IndexJob, MusicRequest, MusicTrack, NpcIdentity, PendingChange,
                     PreparationRequest, PreparedElement, Provenance, Relation, ReservedId, ScenarioPosition, ScenarioUsage, Share,
                     ShareRecipient, SharedCampaign, Song, Universe, UniverseCopy, UniverseTask, WriteJournal, CopyBaseline, HistoryEntry)
from .preparation import enqueue
from .repository import PARENTS, DomainError, current_version_in_session
from .versions import content
from .schemas import SLUG

LEVELS = ("private", "people", "public")
SCENARIO_TYPES = ("scenario", "act", "scene", "encounter", "clue")
WITHHELD = "codex_withheld"  # clé de session.info : {univers de base: ids retenus}
# Toute table de l'univers qui désigne un élément par son id : la ligne disparaît si l'une de ces colonnes est retenue.
HIDDEN_BY = (
    (Entity, ("id",)), (Relation, ("source_id", "target_id")), (ScenarioPosition, ("entity_id", "parent_id")),
    (DocumentSegment, ("resource_id",)), (Provenance, ("resource_id",)), (MusicRequest, ("scene_id",)),
    (MusicTrack, ("scene_id",)), (Song, ("scene_id",)), (PreparedElement, ("owner_id",)), (PreparationRequest, ("owner_id",)),
    (PendingChange, ("resource_id",)), (WriteJournal, ("resource_id",)), (HistoryEntry, ("resource_id",)), (Improvisation, ("resource_id",)),
    (ScenarioUsage, ("scenario_id", "resource_id")), (UniverseTask, ("target_id",)), (NpcIdentity, ("owner_id",)),
    (IndexJob, ("resource_id",)), (ReservedId, ("id",)),  # une version copiée ne réserve pas leurs ids : aucun conflit ne trahit leur existence
)


@event.listens_for(Session, "do_orm_execute")
def _withhold(state):
    """Retire des lectures de la session les éléments d'univers qu'une campagne partagée n'a pas reçus."""
    hidden = state.session.info.get(WITHHELD)
    if not hidden or not state.is_select:
        return
    options = []
    for universe_id, ids in hidden.items():
        if not ids:
            continue
        ids = sorted(ids)
        options += [with_loader_criteria(model, not_(and_(model.universe_id == universe_id, or_(
            *(getattr(model, column).in_(ids) for column in columns)))), include_aliases=True)
            for model, columns in HIDDEN_BY]
    if options:
        state.statement = state.statement.options(*options)


class SharingMixin:
    """Méthodes de l'AccessService pour le partage d'univers et de scénarios."""

    @staticmethod
    def _sharing_ready(session):
        return current_version_in_session(session) >= 27

    @staticmethod
    def _copies_ready(session):
        return current_version_in_session(session) >= 31

    def _creator(self, session, universe):
        """Créateur d'origine, crédité (PU-13) : celui de l'univers copié pour une copie, son propriétaire sinon."""
        copy = session.get(UniverseCopy, universe.id) if self._copies_ready(session) else None
        return copy.creator_sub if copy is not None else universe.owner_sub

    def _receives(self, session, user_sub, universe_id, resource_id=""):
        share = session.get(Share, (universe_id, resource_id))
        if share is None or share.level == "private":
            return False
        return share.level == "public" or session.get(ShareRecipient, (universe_id, resource_id, user_sub)) is not None

    def _recipient(self, session, actor, universe):
        """Membre qui reçoit l'univers : ni son créateur, ni un jeton de service ou de la passerelle Claude."""
        return (actor.token_use == "user" and actor.universe_scope is None and actor.sub != universe.owner_sub
                and self._sharing_ready(session) and self._receives(session, actor.sub, universe.id))

    def _shared_campaign(self, session, campaign_ref, universe_id):
        if campaign_ref is None or not self._sharing_ready(session):
            return None
        return session.get(SharedCampaign, (campaign_ref, universe_id))

    def _withheld(self, session, universe, member_sub):
        """Scénarios de l'univers, avec leurs actes, scènes, rencontres et indices, que ce membre n'a pas reçus à part."""
        if member_sub == universe.owner_sub:
            return set()
        # Colonnes seules : aucune entité n'entre dans la session (une entité chargée échapperait ensuite au filtre).
        rows = {row.id: row for row in session.exec(select(Entity.id, Entity.type, Entity.data).where(
            Entity.universe_id == universe.id, Entity.type.in_(SCENARIO_TYPES)))}
        received, withheld = {}, set()
        for row in rows.values():
            root = row
            for _ in range(len(PARENTS)):
                if root is None or root.type == "scenario":
                    break
                root = rows.get((root.data or {}).get(PARENTS[root.type][0]))
            scenario_id = root.id if root is not None and root.type == "scenario" else None
            if scenario_id not in received:
                received[scenario_id] = scenario_id is not None and self._receives(session, member_sub, universe.id, scenario_id)
            if not received[scenario_id]:
                withheld.add(row.id)
        return withheld

    def _hide(self, session, universe, member_sub):
        hidden = session.info.setdefault(WITHHELD, {})
        hidden[universe.id] = hidden.get(universe.id, set()) | self._withheld(session, universe, member_sub)

    def _catalog_scenarios(self, session, actor, universe, lang):
        """Scénarios partagés à part avec le membre, tels que le choix d'une partie les montre (nom, résumé)."""
        values = []
        for row in session.exec(select(Entity).where(Entity.universe_id == universe.id, Entity.type == "scenario")
                                .order_by(Entity.id)):
            if self._receives(session, actor.sub, universe.id, row.id):
                values.append({**self._localize({"id": row.id, "type": row.type, "name": row.name,
                                                 "data": {"summary": (row.data or {}).get("summary")}}, lang), "lang": lang})
        return values

    # ---- réglages du créateur ----
    @staticmethod
    def _share_target(scenario_id):
        if scenario_id is None:
            return ""
        if not isinstance(scenario_id, str) or not re.fullmatch("scenario/" + SLUG, scenario_id):
            raise DomainError("validation_error")
        return scenario_id

    def _share_resource(self, session, universe_id, resource_id):
        if not self._sharing_ready(session):
            raise DomainError("schema_not_initialized")
        if resource_id and session.get(Entity, {"id": resource_id, "universe_id": universe_id}) is None:
            raise DomainError("not_found")

    def get_sharing(self, actor, universe_id):
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            self._share_resource(session, universe_id, "")
            levels = {row.resource_id: row.level for row in session.exec(select(Share).where(Share.universe_id == universe_id))}
            recipients = {}
            for row in session.exec(select(ShareRecipient).where(ShareRecipient.universe_id == universe_id)
                                    .order_by(ShareRecipient.user_sub)):
                recipients.setdefault(row.resource_id, []).append(row.user_sub)
            scenarios = sorted(resource_id for resource_id in set(levels) | set(recipients) if resource_id)
            return {"universe_id": universe_id, "level": levels.get("", "private"), "recipients": recipients.get("", []),
                    "copy_allowed": self._copy_allowed(session, universe_id),
                    "scenarios": [{"scenario_id": resource_id, "level": levels.get(resource_id, "private"),
                                   "recipients": recipients.get(resource_id, [])} for resource_id in scenarios]}

    @staticmethod
    def _copy_allowed(session, universe_id):
        share = session.get(Share, (universe_id, ""))
        return share is not None and share.copy_allowed

    def set_sharing(self, actor, universe_id, level, *, scenario_id=None, copy_allowed=None):
        """Niveau de partage de l'univers, ou d'un de ses scénarios (partagé à part). Créateur seul (PU-1, PU-3, PU-20).

        `copy_allowed` (univers seulement, PU-14) : ceux qui le reçoivent peuvent s'en faire une copie ; absent, il est gardé."""
        self._actor(actor, "write")
        resource_id = self._share_target(scenario_id)
        if level not in LEVELS or copy_allowed is not None and (type(copy_allowed) is not bool or resource_id):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._share_resource(session, universe_id, resource_id)
            row = session.get(Share, (universe_id, resource_id)) or Share(universe_id=universe_id, resource_id=resource_id)
            row.level = level
            if copy_allowed is not None:
                row.copy_allowed = copy_allowed
            session.add(row)
            result = {"universe_id": universe_id, "scenario_id": scenario_id, "level": level}
            return result if resource_id else {**result, "copy_allowed": row.copy_allowed}

    def add_share_recipient(self, actor, universe_id, user_sub, *, scenario_id=None):
        self._actor(actor, "write")
        resource_id = self._share_target(scenario_id)
        if not isinstance(user_sub, str) or not re.fullmatch("user/" + SLUG, user_sub) or user_sub == actor.sub:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._share_resource(session, universe_id, resource_id)
            if session.get(ShareRecipient, (universe_id, resource_id, user_sub)) is None:
                session.add(ShareRecipient(universe_id=universe_id, resource_id=resource_id, user_sub=user_sub))
            return {"universe_id": universe_id, "scenario_id": scenario_id, "user_sub": user_sub}

    def remove_share_recipient(self, actor, universe_id, user_sub, *, scenario_id=None):
        self._actor(actor, "write")
        resource_id = self._share_target(scenario_id)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            self._share_resource(session, universe_id, resource_id)
            row = session.get(ShareRecipient, (universe_id, resource_id, user_sub)) if isinstance(user_sub, str) else None
            if row is None:
                raise DomainError("not_found")
            session.delete(row)

    @staticmethod
    def _forget_shares(session, universe_id, resource_id):
        """Un scénario supprimé emporte son partage."""
        for model in (Share, ShareRecipient):
            for row in session.exec(select(model).where(model.universe_id == universe_id, model.resource_id == resource_id)):
                session.delete(row)

    # ---- copies à soi (PU-14, PU-15) ----
    def copy_universe(self, actor, universe_id, new_id):
        """Copie à soi d'un univers reçu, si son créateur l'autorise (PU-14) : un univers neuf, à l'acteur, sans les scénarios
        qu'il n'a pas reçus. L'original n'est pas touché ; le créateur d'origine reste crédité (PU-13)."""
        self._actor(actor, "write")
        if not isinstance(new_id, str) or not re.fullmatch("universe/" + SLUG, new_id):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            universe = self.repository._universe(session, universe_id)
            if (not self._copies_ready(session) or actor.token_use != "user" or actor.universe_scope is not None
                    or self._version_of(session, universe_id) is not None):
                raise DomainError("not_found")
            if actor.sub == universe.owner_sub:
                raise DomainError("forbidden")
            if not self._recipient(session, actor, universe):
                raise DomainError("not_found")
            if not self._copy_allowed(session, universe_id):
                raise DomainError("forbidden")
            self._current(actor)
            self._author(session, actor)
            if session.get(Universe, new_id) is not None or session.get(ReservedId, {"id": new_id, "universe_id": new_id}) is not None:
                raise DomainError("conflict")  # les ids d'univers sont globaux : rien ne trahit l'univers d'un autre
            self._hide(session, universe, actor.sub)
            session.add(Universe(id=new_id, owner_sub=actor.sub, edition_id=universe.edition_id, rules_system=universe.rules_system,
                                 name=dict(universe.name), description=dict(universe.description) if universe.description else None))
            session.flush()
            session.add(ReservedId(id=new_id, universe_id=new_id))
            session.add(UniverseCopy(universe_id=new_id, base_id=universe_id, creator_sub=self._creator(session, universe)))
            session.flush()
            entities = self._copy_content(session, universe, new_id)
            for row in entities:
                session.add(CopyBaseline(universe_id=new_id, resource_id=row.id, kind="entity", content=content(row)))
            for row in session.exec(select(Relation).where(Relation.universe_id == new_id)):
                session.add(CopyBaseline(universe_id=new_id, resource_id=row.id, kind="relation", content=content(row)))
            # La copie se prépare comme un univers enregistré au Studio : stock de textes d'attente, puis ses scènes.
            for owner_id in (new_id, *(row.id for row in entities if row.type == "scene")):
                enqueue(session, new_id, owner_id, "copy")
            session.flush()
            return {**self.repository._universe(session, new_id).model_dump(), "creator_sub": self._creator(session, universe),
                    "copied_from": universe_id}

    def _my_copy(self, session, actor, universe_id, operation):
        """Copie de l'acteur (jamais celle d'un autre, pas même l'auteur de l'original), et l'univers copié, retenu comme pour lui."""
        self._actor(actor, operation)
        copy = session.get(UniverseCopy, universe_id) if self._copies_ready(session) else None
        universe = session.get(Universe, universe_id)
        if copy is None or actor.token_use != "user" or actor.universe_scope is not None or actor.sub != universe.owner_sub:
            raise DomainError("not_found")
        if operation == "write":
            self._current(actor)
            self._author(session, actor)
        source = self.repository._universe(session, copy.base_id)
        if self._recipient(session, actor, source):
            self._hide(session, source, actor.sub)
            return copy, True
        return copy, False  # l'univers n'est plus reçu : la copie reste à lui, sans plus rien à lui proposer

    def copy_updates(self, actor, universe_id, *, lang="en"):
        """Améliorations de l'univers copié depuis la copie, proposées à son propriétaire (PU-15), filtrées à ce qu'il reçoit."""
        self._lang(lang)
        with self.repository.transaction() as session:
            copy, received = self._my_copy(session, actor, universe_id, "read")
            items = [{**change, "name": self._localize(change["name"], lang)}
                     for change in self._diff(session, copy, against_base=True)] if received else []
            return {"items": items, "total": len(items), "lang": lang}

    def decide_copy_updates(self, actor, universe_id, *, resource_ids, decision):
        """Accepte (applique à la copie) ou refuse (garde la copie telle quelle) ; jamais imposé, dans les deux cas l'élément
        n'est plus proposé tant que l'original ne change pas à nouveau."""
        if decision not in ("accept", "decline"):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            copy, received = self._my_copy(session, actor, universe_id, "write")
            selected = self._selection(resource_ids, self._diff(session, copy, against_base=True) if received else [])
            elements = self._elements(session, copy.base_id)
            wanted = {change["resource_id"]: (content(elements[change["resource_id"]][1])
                                              if change["resource_id"] in elements else None) for change in selected}
            if decision == "accept":
                self._apply(session, copy.universe_id,
                            [(change["resource_id"], change["kind"], wanted[change["resource_id"]]) for change in selected])
            for change in selected:
                self._rebase(session, copy, change["resource_id"], change["kind"], wanted[change["resource_id"]])
            return {"universe_id": universe_id, "decision": decision, "resource_ids": [change["resource_id"] for change in selected]}
