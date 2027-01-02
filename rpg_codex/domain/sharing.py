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
  n'a pas reçus, avec les tables aléatoires de l'univers (jamais les tables personnelles d'un MJ, TA-13) ; l'original n'est jamais touché. La copie garde, par élément, le contenu de l'original qu'elle a vu en
  dernier : ce que le créateur améliore ensuite lui est **proposé**, comme aux campagnes, jamais appliqué d'office.
- Retirer le partage ou la permission ne reprend rien : copies et campagnes commencées restent telles quelles.
- Bibliothèque publique (lot 4, PU-22) : tout membre lit la fiche d'aperçu des univers `public` et de leurs scénarios
  `public`, rien d'autre. La modération de rpg-hub (PU-24) retire un univers ou un scénario : il repasse en privé et ne
  peut plus être republié tant que le retrait tient.
"""
from __future__ import annotations

import math
import re

from sqlalchemy import and_, event, not_, or_
from sqlalchemy.orm import Session, with_loader_criteria
from sqlmodel import select

from .dashboard import MAX_LEVEL, challenge
from .models import (StylePrecision, DocumentSegment, Entity, Improvisation, IndexJob, MusicRequest, MusicTrack, NpcIdentity, PendingChange,
                     PreparationRequest, PreparedElement, Provenance, RandomTable, Relation, ReservedId, ScenarioPosition, ScenarioUsage, Share,
                     ShareRecipient, SharedCampaign, Song, Universe, UniverseCopy, UniverseTask, WriteJournal, CopyBaseline, HistoryEntry,
                     utc_now)
from .preparation import enqueue
from .repository import PARENTS, DomainError, current_version_in_session, detail
from .versions import content
from .schemas import GENRE, SLUG
from .tasks import request_task

LEVELS = ("private", "people", "public")
SCENARIO_TYPES = ("scenario", "act", "scene", "encounter", "clue")
WITHHELD = "codex_withheld"  # clé de session.info : {univers de base: ids retenus}
# Toute table de l'univers qui désigne un élément par son id : la ligne disparaît si l'une de ces colonnes est retenue.
HIDDEN_BY = (
    (Entity, ("id",)), (Relation, ("source_id", "target_id")), (ScenarioPosition, ("entity_id", "parent_id")),
    (DocumentSegment, ("resource_id",)), (Provenance, ("resource_id",)), (MusicRequest, ("scene_id",)),
    (MusicTrack, ("scene_id",)), (Song, ("scene_id",)), (PreparedElement, ("owner_id",)), (PreparationRequest, ("owner_id",)),
    (PendingChange, ("resource_id",)), (WriteJournal, ("resource_id",)), (HistoryEntry, ("resource_id",)), (Improvisation, ("resource_id",)),
    (ScenarioUsage, ("scenario_id", "resource_id")), (UniverseTask, ("target_id",)), (NpcIdentity, ("owner_id",)), (StylePrecision, ("element_id",)),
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
            existing = set(session.exec(select(Entity.id).where(Entity.universe_id == universe_id, Entity.type == "scenario")))
            levels = {row.resource_id: row.level for row in session.exec(select(Share).where(Share.universe_id == universe_id))
                      if not row.resource_id or row.resource_id in existing}  # sans la marque d'un scénario retiré supprimé
            recipients = {}
            for row in session.exec(select(ShareRecipient).where(ShareRecipient.universe_id == universe_id)
                                    .order_by(ShareRecipient.user_sub)):
                recipients.setdefault(row.resource_id, []).append(row.user_sub)
            scenarios = sorted(resource_id for resource_id in set(levels) | set(recipients) if resource_id)
            universe_share = session.get(Share, (universe_id, ""))
            withdrawn = universe_share is not None and self._withdrawn(session, universe_share)
            return {"universe_id": universe_id, "level": levels.get("", "private"), "recipients": recipients.get("", []),
                    "copy_allowed": self._copy_allowed(session, universe_id),
                    "withdrawn": withdrawn,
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
            if level == "public" and self._withdrawn_lineage(session, universe_id, resource_id):
                raise DomainError("conflict", [detail("level", "withdrawn", "Withdrawn by the moderation of the public "
                                                      "library: it cannot be made public again.")])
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

    @classmethod
    def _forget_shares(cls, session, universe_id, resource_id):
        """Un scénario supprimé emporte son partage ; retiré par la modération, il garde sa marque (privé) : restauré
        depuis l'historique, l'annulation ou une archive, il ne redevient pas publiable."""
        for model in (Share, ShareRecipient):
            for row in session.exec(select(model).where(model.universe_id == universe_id, model.resource_id == resource_id)):
                if model is Share and cls._withdrawn(session, row):
                    row.level = "private"
                    session.add(row)
                else:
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
            # Les tables de l'univers se copient avec lui (TA-13) ; jamais une table personnelle d'un MJ ni une table retenue.
            for row in session.exec(select(RandomTable).where(RandomTable.universe_id == universe_id, RandomTable.campaign_ref.is_(None))):
                if not self._withheld_table(session, row):
                    session.add(RandomTable(**{**row.model_dump(), "universe_id": new_id}))
            # La copie se prépare comme un univers enregistré au Studio : stock de textes d'attente, puis ses scènes.
            for owner_id in (new_id, *(row.id for row in entities if row.type == "scene")):
                enqueue(session, new_id, owner_id, "copy")
            request_task(session, new_id, "art_direction", new_id, "copy")  # fiche et planche de référence (DAU-9)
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

    # ---- retrait par la modération (lot 4 : PU-24) ----
    @staticmethod
    def _withdrawn(session, row):
        return current_version_in_session(session) >= 32 and row.withdrawn_at is not None

    def _withdrawn_lineage(self, session, universe_id, resource_id):
        """Retrait de l'univers ou du scénario, ou de l'univers dont il est la copie, de proche en proche : une copie
        faite avant le retrait ne le contourne pas (mêmes ids de scénario dans la copie)."""
        seen = set()
        while universe_id is not None and universe_id not in seen:
            seen.add(universe_id)
            for key in {"", resource_id}:
                row = session.get(Share, (universe_id, key))
                if row is not None and self._withdrawn(session, row):
                    return True
            copy = session.get(UniverseCopy, universe_id) if self._copies_ready(session) else None
            universe_id = copy.base_id if copy is not None else None
        return False

    def withdraw(self, actor, universe_id, withdrawn, *, scenario_id=None):
        """Retrait décidé par la modération de rpg-hub, appelé avec le jeton de l'admin qui décide (rôle global `admin`).
        Retiré : l'univers (ses scénarios publics avec lui) ou le seul scénario repasse en privé et ne peut plus être
        rendu `public` ; les campagnes commencées gardent leur version (PU-16). Levé : republication possible."""
        self._actor(actor, "write")
        resource_id = self._share_target(scenario_id)
        if type(withdrawn) is not bool:
            raise DomainError("validation_error")
        if actor.token_use != "user" or actor.universe_scope is not None or "admin" not in actor.roles:
            raise DomainError("forbidden")
        self._current(actor)
        with self.repository.transaction() as session:
            self.repository._universe(session, universe_id)
            if self._version_of(session, universe_id) is not None:
                raise DomainError("not_found")
            self._share_resource(session, universe_id, resource_id)
            if current_version_in_session(session) < 32:
                raise DomainError("schema_not_initialized")
            row = session.get(Share, (universe_id, resource_id)) or Share(universe_id=universe_id, resource_id=resource_id)
            if withdrawn:
                row.level, row.withdrawn_at = "private", row.withdrawn_at or utc_now()
                if not resource_id:
                    for other in session.exec(select(Share).where(Share.universe_id == universe_id, Share.resource_id != "",
                                                                  Share.level == "public")):
                        other.level, other.updated_at = "private", utc_now()
                        session.add(other)
            else:
                row.withdrawn_at = None
            row.updated_at = utc_now()
            session.add(row)
            return {"universe_id": universe_id, "scenario_id": scenario_id, "withdrawn": withdrawn, "level": row.level}

    # ---- bibliothèque publique (lot 4 : PU-22) ----
    def library(self, actor, *, genre=None, lang="en", limit=50, offset=0):
        """Fiche d'aperçu des univers `public` et de leurs scénarios `public`, pour tout membre connecté. Un scénario
        public d'un univers qui ne l'est pas est rendu à part (`orphan_scenarios`). Jamais un scénario non public, un
        secret, une personne choisie ni une proposition de la préparation."""
        self._actor(actor, "read")
        self._lang(lang)
        if actor.token_use != "user":
            raise DomainError("forbidden")
        if actor.universe_scope is not None:
            raise DomainError("not_found")  # jeton de la passerelle Claude : limité à son univers
        if genre is not None and (not isinstance(genre, str) or not re.fullmatch(GENRE, genre)):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            if current_version_in_session(session) < 32:
                raise DomainError("schema_not_initialized")
            universes, scenarios = set(), {}
            for row in session.exec(select(Share).where(Share.level == "public")):
                if row.resource_id:
                    scenarios.setdefault(row.universe_id, set()).add(row.resource_id)
                else:
                    universes.add(row.universe_id)
            cards, orphans = [], []
            for universe in session.exec(select(Universe).where(Universe.id.in_(sorted(universes | set(scenarios))))
                                         .order_by(Universe.id)):
                if self._version_of(session, universe.id) is not None or self._withdrawn_lineage(session, universe.id, ""):
                    continue
                shown = [self._library_scenario(row) for row in session.exec(select(Entity).where(
                    Entity.universe_id == universe.id, Entity.type == "scenario",
                    Entity.id.in_(sorted(scenarios.get(universe.id, ())))).order_by(Entity.id))
                         if not self._withdrawn_lineage(session, universe.id, row.id)]
                if universe.id not in universes:
                    orphans += [{"universe_id": universe.id, **value} for value in shown]
                elif genre is None or genre in (universe.genre or []):
                    cards.append({"id": universe.id, "owner_sub": universe.owner_sub, "name": universe.name,
                                  "description": universe.description, "edition_id": universe.edition_id,
                                  "rules_system": universe.rules_system, "genre": list(universe.genre or []),
                                  "cover": universe.cover, "recommended_level": None, "share_level": "public",
                                  "scenarios": shown})
            page = self._page(cards, limit, offset, lang)
            creatures = {card["id"]: self._public_encounters(session, card["id"], {value["id"] for value in card["scenarios"]})
                         for card in page["items"]}
        # rpg-rules (facteurs de puissance) est lu hors de la transaction ; injoignable, il n'est plus interrogé.
        rules = {"down": False}
        for card in page["items"]:
            card["recommended_level"] = self._recommended_level(creatures[card["id"]], rules)
        return {**page, "items": self._localize(page["items"], lang), "orphan_scenarios": self._localize(orphans, lang)}

    @staticmethod
    def _library_scenario(row):
        """Nom, résumé et thèmes sensibles DÉCLARÉS par le créateur (un thème retiré du scénario n'y est plus)."""
        data = row.data or {}
        declared = [{"theme": value["theme"], "treatment": value.get("treatment", "normal")}
                    for value in data.get("sensitive_themes") or [] if value.get("treatment", "normal") != "removed"]
        return {"id": row.id, "name": row.name, "summary": data.get("summary"), "sensitive_themes": declared}

    @staticmethod
    def _public_encounters(session, universe_id, public):
        """Créatures de chaque rencontre des seuls scénarios publics : le niveau ne dit rien des autres."""
        rows = {row.id: row for row in session.exec(select(Entity.id, Entity.type, Entity.data).where(
            Entity.universe_id == universe_id, Entity.type.in_(("act", "scene", "encounter"))))}
        values = []
        for row in rows.values():
            if row.type != "encounter":
                continue
            node = row  # rencontre → scène → acte → scénario
            for _ in range(len(PARENTS)):
                parent = (node.data or {}).get(PARENTS[node.type][0])
                if parent in public:
                    values.append([creature["rules_ref"] for creature in (row.data or {}).get("creatures", [])
                                   if isinstance(creature, dict) and isinstance(creature.get("rules_ref"), dict)])
                    break
                node = rows.get(parent)
                if node is None:
                    break
        return values

    def _recommended_level(self, encounters, rules):
        """Niveau conseillé de départ : celui de la rencontre la plus faible (règle du tableau de bord, UC-13) ; None si
        rpg-rules ne répond pas."""
        levels = []
        for creatures in encounters:
            values = []
            for reference in creatures:
                if rules["down"]:
                    return None
                try:
                    value = challenge(self.rules, reference)
                except DomainError as error:
                    if error.code == "service_unavailable":
                        rules["down"] = True
                        return None
                    value = None
                except (KeyError, TypeError):
                    value = None
                if value is not None:
                    values.append(value)
            if values:
                levels.append(min(MAX_LEVEL, max(1, math.ceil(max(values)))))
        return min(levels) if levels else None
