"""Avant / après et annulation des écritures de l'IA (CDC « Créer un univers par chat », lot 5, UC-8 et UC-10).

**Corrigé à la main** : un élément de l'univers de base dont la dernière écriture est manuelle (Studio, REST, import), ou
antérieur au suivi de provenance. L'IA (outils MCP d'écriture, sans campagne) qui le modifie ou le supprime ne l'écrit
pas : sa modification est validée comme une écriture (mêmes règles, transaction annulée), puis mise en attente avec
l'avant / après. Le créateur la confirme (elle est alors appliquée, provenance « ai ») ou garde sa version. Rien d'autre
n'est retenu : l'IA continue d'écrire directement tout ce qu'elle a écrit elle-même (UC-6).

**Annulation** : chaque écriture de l'IA portant un `conversation_id` est journalisée (avant, provenance d'avant,
révision d'après) dans sa transaction. Annuler les N derniers appels d'une conversation rétablit, du plus récent au plus
ancien, chaque élément tel qu'il était (création → suppression, modification → contenu d'avant, suppression → élément
recréé avec son id), en une seule transaction : un élément modifié depuis par quelqu'un d'autre bloque tout (`conflict`).

**Propositions d'un contributeur** (CDC « Partage d'univers, monde partagé et co-création », lot 2 : PU-17) : toute
écriture d'un contributeur sur l'univers de base (création, modification, suppression d'un élément, d'une relation, d'une
carte ou de l'univers), depuis le Studio, la REST ou son IA, suit le même chemin : validée comme une écriture puis mise
en attente. Le créateur ou un co-créateur l'accepte (appliquée en son nom, l'historique garde le contributeur) ou la
refuse ; le contributeur ne décide jamais. Une nouvelle proposition ne remplace que les propositions en attente de SON
auteur sur le même élément.
"""
from __future__ import annotations

from contextvars import ContextVar
from copy import copy
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import StringConstraints

from sqlmodel import select

from .maps import AreasUpdate, MapPatch, PlacesUpdate, WallsUpdate
from .models import (Entity, PendingChange, ReservedId, Provenance, Relation, ScenarioPosition, Universe, UniverseMap, UniverseVersion,
                     WriteJournal, utc_now)
from .preparation import iso
from .repository import (ENTITY_FIELDS, PARENTS, RELATION_FIELDS, DomainError, Repository, current_version_in_session,
                         detail, snapshot)
from .schemas import EntityCreate, EntityPatch, RelationCreate, RelationPatch, StrictModel, UniversePatch

MODELS = {"universe": Universe, "entity": Entity, "relation": Relation, "map": UniverseMap}
# Champs modifiables (avant / après) : ce que l'IA et le Studio écrivent.
EDITABLE = {"universe": ("name", "description", "edition_id", "rules_system", "editions", "genre", "cover"),
            "map": ("name", "visibility", "world", "level", "areas", "places", "walls", "lights", "difficult_terrain", "elevation_zones", "wall_height"),
            "entity": tuple(name for name in ENTITY_FIELDS if name not in ("id", "universe_id", "type")),
            "relation": tuple(name for name in RELATION_FIELDS if name not in ("id", "universe_id"))}
MAX_GROUPS = 100
# Vrai pendant la validation et l'enregistrement d'une proposition de contributeur : seule écriture qu'il puisse faire.
PROPOSING: ContextVar[bool] = ContextVar("codex_proposing", default=False)


class PendingDecision(StrictModel):
    decision: Literal["accept", "reject"]


class UndoRequest(StrictModel):
    """Annuler les `count` derniers appels d'écriture de la conversation (tous si `all`)."""
    conversation_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")]
    count: int | Literal["all"] = 1


class _DryRun(Exception):
    def __init__(self, result):
        self.result = result


def pending_schema(session):
    if current_version_in_session(session) < 12:
        raise DomainError("schema_not_initialized")


def editable(kind, value):
    return {name: value.get(name) for name in EDITABLE[kind]} if value is not None else None


def pending_view(row: PendingChange, current) -> dict:
    return {"id": row.id, "universe_id": row.universe_id, "resource_id": row.resource_id, "resource_kind": row.resource_kind,
            "operation": row.operation, "status": row.status, "base_revision": row.base_revision,
            "current_revision": current.revision if current is not None else None,
            # Obsolète : l'élément a changé (ou a disparu, ou son id est pris pour une création) depuis la proposition ;
            # il ne reste qu'à la refuser.
            "stale": current is not None if row.operation == "create" else current is None or current.revision != row.base_revision,
            "before": row.before if row.operation != "create" else None, "after": row.after, "proposed_by": row.proposed_by,
            "proposed_by_name": row.proposed_by_name, "origin": row.origin, "conversation_id": row.conversation_id,
            "proposed_at": iso(row.proposed_at), "decided_by": row.decided_by,
            "decided_at": iso(row.decided_at) if row.decided_at else None}


class PendingMixin:
    """Méthodes de l'AccessService pour l'avant / après et l'annulation."""

    # Écritures de l'IA protégées par l'avant / après ; une copie « directe » (confirmation, annulation) ne l'est pas.
    _guarded = True

    def _on_base(self, universe_id, campaign_ref):
        """Avant / après et annulation portent sur l'univers de base, jamais sur la version d'une campagne."""
        if campaign_ref is not None and self._route(universe_id, campaign_ref) != universe_id:
            raise DomainError("forbidden")

    def _team_only(self, session, universe_id, campaign_ref):
        """La file et le journal de l'univers de base restent à son équipe : jamais lus depuis la campagne d'un membre qui
        a reçu l'univers. Une proposition peut nommer un élément qu'il n'a pas reçu (création proposée, relation vers une
        scène retenue), que le filtre HIDDEN_BY ne connaît pas (partage d'univers, lot 2)."""
        if self._shared_campaign(session, campaign_ref, universe_id) is not None:
            raise DomainError("forbidden")

    def _direct(self, origin=None, conversation_id=None):
        author = self.as_author(origin, conversation_id) if origin is not None else copy(self)
        author._guarded = False
        return author

    def _hand_corrected(self, kind, universe_id, resource_id):
        """Vrai si l'IA doit passer par l'avant / après pour cet élément (voir l'en-tête du module)."""
        with self.repository.transaction() as session:
            if current_version_in_session(session) < 12 or session.get(Universe, universe_id) is None:
                return False
            if session.get(UniverseVersion, universe_id) is not None:
                return False
            resource = session.get(Universe, universe_id) if kind == "universe" else session.get(
                MODELS[kind], {"id": resource_id, "universe_id": universe_id})
            if resource is None:
                return False
            row = session.get(Provenance, {"universe_id": universe_id, "resource_id": resource_id})
            return row is None or row.updated_origin == "manual"

    def _guard(self, actor, kind, universe_id, resource_id, campaign_ref, operation, apply, patch=None):
        """Écrit directement, ou met en attente une modification de l'IA sur un élément corrigé à la main (UC-8)."""
        # `universe_id` est déjà routé : une version de campagne n'est jamais retenue (_hand_corrected), la base l'est
        # toujours, avec ou sans campagne (un co-créateur écrit avec la sienne).
        proposal = self._contributes(actor, universe_id, campaign_ref)
        if not proposal and (self._origin != "ai" or not self._guarded
                             or not self._hand_corrected(kind, universe_id, resource_id)):
            return apply(), None
        token = PROPOSING.set(proposal)
        try:
            return self._propose(actor, kind, universe_id, resource_id, campaign_ref, operation, apply, patch, proposal)
        finally:
            PROPOSING.reset(token)

    def _propose(self, actor, kind, universe_id, resource_id, campaign_ref, operation, apply, patch, proposal):
        def read(session):
            if kind == "universe":
                return self.repository._universe(session, universe_id)
            if operation == "create":
                return session.get(MODELS[kind], {"id": resource_id, "universe_id": universe_id})
            return self.repository._resource(session, MODELS[kind], universe_id, resource_id)
        with self.repository.transaction() as session:
            current = read(session)
            before = None if operation == "create" else self._map_state(session, current) if kind == "map" else snapshot(current)
        # Mêmes droits et validations qu'une écriture directe, dans une transaction annulée.
        try:
            with self.repository.transaction() as session:
                result = apply()
                if kind == "map":  # avant / après dans la même forme que l'avant (textes {en, fr}, lieux placés)
                    card = session.get(UniverseMap, {"id": resource_id, "universe_id": universe_id})
                    result = self._map_state(session, card) if card is not None else None
                elif operation == "create":
                    result = snapshot(session.get(MODELS[kind], {"id": resource_id, "universe_id": universe_id}))
                raise _DryRun(result)
        except _DryRun as dry:
            after = dry.result
        with self.repository.transaction() as session:
            self._context(session, actor, universe_id, campaign_ref, "write")
            current = read(session)
            if operation == "create" and current is not None or operation != "create" and current.revision != before["revision"]:
                raise DomainError("conflict", [detail("expected_revision", "stale_revision",
                    f"The element changed while your change was checked (current revision {current.revision}). Read it "
                    "again and retry.", current_revision=current.revision)])
            for row in session.exec(select(PendingChange).where(PendingChange.universe_id == universe_id,
                    PendingChange.resource_id == resource_id, PendingChange.status == "pending",
                    PendingChange.proposed_by == actor.sub)):
                row.status, row.decided_by, row.decided_at = "superseded", actor.sub, utc_now()
                session.add(row)
            change = PendingChange(id="pending/" + uuid4().hex[:16], universe_id=universe_id, resource_id=resource_id,
                                   resource_kind=kind, operation=operation,
                                   base_revision=0 if before is None else before["revision"],
                                   before=editable(kind, before) or {}, after=editable(kind, after), patch=patch,
                                   proposed_by=actor.sub, proposed_by_name=actor.name, origin=self._origin,
                                   conversation_id=self._conversation)
            session.add(change)
            session.flush()
            session.info.setdefault(Repository.LIVE, []).append((universe_id, {"type": "proposals"}))
            if proposal:
                if current is None:  # création proposée : l'élément n'existe pas encore
                    unchanged = {"id": resource_id, "universe_id": universe_id,
                                 **({"type": after["type"]} if kind == "entity" else {})}
                else:
                    unchanged = self._map_view(session, current, "full", campaign_ref, "en") if kind == "map" else \
                        snapshot(current) | {"created_at": current.created_at, "updated_at": current.updated_at}
                return unchanged, {
                    "id": change.id, "status": "pending", "message": {
                        "en": "You contribute to this universe: your change is a proposal, waiting for the creator or a "
                              "co-creator to accept it (Studio, « À confirmer »). Do not retry it.",
                        "fr": "Vous contribuez à cet univers : votre modification est une proposition, en attente de "
                              "validation par le créateur ou un co-créateur (Studio, « À confirmer »). Ne la renvoyez pas."}}
            unchanged = self._map_view(session, current, "full", campaign_ref, "en") if kind == "map" else \
                snapshot(current) | {"created_at": current.created_at, "updated_at": current.updated_at}
            return unchanged, {
                "id": change.id, "status": "pending", "message": {
                    "en": "This element was corrected by hand: your change waits for the creator's choice in the Studio "
                          "(before / after). Do not retry it; continue with other elements.",
                    "fr": "Cet élément a été corrigé à la main : votre modification attend le choix du créateur dans le "
                          "Studio (avant / après). Ne la renvoyez pas ; continuez avec les autres éléments."}}

    # ---------- avant / après (Studio) ----------
    def list_pending_changes(self, actor, universe_id, *, status="pending", campaign_ref=None, limit=50, offset=0):
        self._actor(actor, "read")
        if status not in ("pending", "accepted", "rejected", "superseded", None):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            pending_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            self._team_only(session, universe_id, campaign_ref)
            query = select(PendingChange).where(PendingChange.universe_id == universe_id)
            if status is not None:
                query = query.where(PendingChange.status == status)
            values = []
            for row in session.exec(query.order_by(PendingChange.proposed_at, PendingChange.id)):
                values.append(self._pending_value(session, row))
            return self._page(values, limit, offset, "en")

    def _pending_value(self, session, row):
        current = session.get(Universe, row.universe_id) if row.resource_kind == "universe" else session.get(
            MODELS[row.resource_kind], {"id": row.resource_id, "universe_id": row.universe_id})
        value = pending_view(row, current)
        if row.operation == "create" and session.get(ReservedId, (row.resource_id, row.universe_id)) is not None:
            value["stale"] = True  # id pris entre-temps, même par un élément supprimé depuis : jamais réutilisé
        value["name"] = getattr(current, "name", None) if current is not None and row.operation != "create" else \
            (row.before or row.after or {}).get("name")
        value["type"] = current.type if isinstance(current, Entity) else (row.after or {}).get("type") \
            if row.resource_kind == "entity" and row.operation == "create" else row.resource_kind
        return value

    def decide_pending_change(self, actor, universe_id, change_id, decision: PendingDecision, *, campaign_ref=None):
        """Le créateur garde sa version (`reject`) ou confirme celle de l'IA (`accept`, appliquée telle que validée)."""
        self._actor(actor, "write")
        decision = PendingDecision.model_validate(decision.model_dump())
        self._on_base(universe_id, campaign_ref)
        with self.repository.transaction() as session:
            pending_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            if actor.token_use != "user":
                raise DomainError("forbidden")  # le choix appartient au créateur, jamais à un service
            row = session.get(PendingChange, (change_id, universe_id)) if isinstance(change_id, str) else None
            if row is None:
                raise DomainError("not_found")
            if row.status != "pending":
                raise DomainError("conflict", [detail("change_id", "already_decided", "This change was already decided.")])
            if decision.decision == "accept":
                value = self._pending_value(session, row)
                if value["stale"]:
                    raise DomainError("conflict", [detail("change_id", "stale_pending", "The element changed since the "
                        "proposal; keep the current version (reject) and ask the AI again if needed.")])
                author = self._direct(row.origin, row.conversation_id)
                where = {"campaign_ref": campaign_ref}
                # L'historique garde l'auteur de la proposition, appliquée au nom de celui qui l'accepte (PU-19).
                session.info[Repository.PROPOSED_BY] = (row.proposed_by, row.proposed_by_name) \
                    if row.proposed_by != actor.sub else None
                if row.operation == "create":
                    if row.resource_kind == "entity":
                        author.create_entity(actor, EntityCreate.model_validate(row.patch), **where)
                    else:
                        author.create_relation(actor, RelationCreate.model_validate(row.patch), **where)
                elif row.operation == "delete":
                    delete = {"relation": author.delete_relation, "map": author.delete_map}.get(row.resource_kind,
                                                                                              author.delete_entity)
                    delete(actor, universe_id, row.resource_id, row.base_revision, **where)
                elif row.resource_kind == "map" and "places" in row.patch:
                    author.set_map_places(actor, universe_id, row.resource_id, PlacesUpdate.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
                elif row.resource_kind == "map" and "areas" in row.patch:
                    author.set_map_areas(actor, universe_id, row.resource_id, AreasUpdate.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
                elif row.resource_kind == "map" and {"walls", "lights", "difficult_terrain", "elevation_zones", "wall_height"} & set(row.patch):
                    author.set_map_walls(actor, universe_id, row.resource_id, WallsUpdate.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
                elif row.resource_kind == "map":
                    author.update_map(actor, universe_id, row.resource_id, MapPatch.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
                elif row.resource_kind == "universe":
                    author.update_universe(actor, universe_id, UniversePatch.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
                elif row.resource_kind == "entity":
                    author.update_entity(actor, universe_id, row.resource_id, EntityPatch.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
                else:
                    author.update_relation(actor, universe_id, row.resource_id, RelationPatch.model_validate(
                        {**row.patch, "expected_revision": row.base_revision}), **where)
            session.info.pop(Repository.PROPOSED_BY, None)
            row.status = "accepted" if decision.decision == "accept" else "rejected"
            row.decided_by, row.decided_at = actor.sub, utc_now()
            session.add(row)
            session.flush()
            session.info.setdefault(Repository.LIVE, []).append((universe_id, {"type": "proposals"}))
            return self._pending_value(session, row)

    # ---------- annulation par conversation (UC-10) ----------
    def list_conversation_writes(self, actor, universe_id, *, conversation_id=None, campaign_ref=None):
        """Conversations de l'IA sur cet univers et leurs appels d'écriture, du plus récent au plus ancien."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            pending_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            self._team_only(session, universe_id, campaign_ref)
            query = select(WriteJournal).where(WriteJournal.universe_id == universe_id)
            if conversation_id is not None:
                query = query.where(WriteJournal.conversation_id == conversation_id)
            conversations = {}
            for row in session.exec(query.order_by(WriteJournal.seq.desc())):
                entry = conversations.setdefault(row.conversation_id, {"conversation_id": row.conversation_id, "groups": []})
                groups = entry["groups"]
                if not groups or groups[-1]["group_id"] != row.group_id:
                    groups.append({"group_id": row.group_id, "at": iso(row.at), "undone": row.undone_at is not None,
                                   "writes": []})
                groups[-1]["writes"].append({"resource_id": row.resource_id, "resource_kind": row.resource_kind,
                                             "operation": row.operation})
            items = sorted(conversations.values(), key=lambda value: value["groups"][0]["at"], reverse=True)
            for item in items:
                item["undoable"] = sum(not group["undone"] for group in item["groups"])
            return {"universe_id": universe_id, "items": items}

    def undo_conversation(self, actor, universe_id, request: UndoRequest, *, campaign_ref=None):
        self._actor(actor, "write")
        request = UndoRequest.model_validate(request.model_dump())
        if request.count != "all" and not 1 <= request.count <= MAX_GROUPS:
            raise DomainError("validation_error")
        self._on_base(universe_id, campaign_ref)
        with self.repository.transaction() as session:
            pending_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            if session.get(UniverseVersion, universe_id) is not None or actor.token_use != "user":
                raise DomainError("forbidden")  # le créateur ou un co-créateur, jamais un service
            rows = list(session.exec(select(WriteJournal).where(
                WriteJournal.universe_id == universe_id, WriteJournal.conversation_id == request.conversation_id,
                WriteJournal.undone_at.is_(None)).order_by(WriteJournal.seq.desc())))
            groups = []
            for row in rows:
                if not groups or groups[-1][0] != row.group_id:
                    groups.append((row.group_id, []))
                groups[-1][1].append(row)
            if request.count != "all":
                groups = groups[:request.count]
            if not groups:
                raise DomainError("not_found", [detail("conversation_id", "nothing_to_undo",
                    "No write of this conversation is left to undo in this universe.")])
            session.info[Repository.JOURNAL_OFF] = True
            direct = self._direct()
            undone = []
            for _, entries in groups:
                # Les positions d'un réordonnancement se rétablissent ensemble.
                for entry in entries:
                    if entry.operation == "update" and entry.resource_kind == "entity" and (entry.before or {}).get("type") in PARENTS:
                        slot = session.get(ScenarioPosition, {"entity_id": entry.resource_id, "universe_id": universe_id})
                        if slot is not None:
                            session.delete(slot)
                session.flush()
                for entry in entries:
                    entry.undone_revision = self._revert(session, direct, actor, universe_id, entry, campaign_ref)
                    entry.undone_at, entry.undone_by = utc_now(), actor.sub
                    session.add(entry)
                    session.flush()
                    undone.append({"resource_id": entry.resource_id, "resource_kind": entry.resource_kind,
                                   "operation": entry.operation})
            session.flush()
            return {"universe_id": universe_id, "conversation_id": request.conversation_id, "groups": len(groups),
                    "undone": undone}

    def _revert(self, session, direct, actor, universe_id, entry, campaign_ref=None):
        kind, resource_id = entry.resource_kind, entry.resource_id
        current = session.get(Universe, universe_id) if kind == "universe" else session.get(
            MODELS[kind], {"id": resource_id, "universe_id": universe_id})
        changed = DomainError("conflict", [detail("resource_id", "changed_since", f"{resource_id} changed after this write "
            "(by hand or in another conversation); undo stops here and nothing is changed.")])
        # Une écriture plus récente de cet élément, déjà annulée, l'a remis dans l'état d'après celle-ci.
        later = session.exec(select(WriteJournal).where(
            WriteJournal.universe_id == universe_id, WriteJournal.resource_id == resource_id, WriteJournal.seq > entry.seq,
            WriteJournal.undone_at.is_not(None)).order_by(WriteJournal.undone_at.desc(), WriteJournal.seq)).first()
        expected = later.undone_revision if later is not None else entry.after_revision
        if kind == "map":
            revision = self._revert_map(session, direct, actor, universe_id, entry, current, expected, changed, campaign_ref)
            if entry.operation != "create":
                self.repository.restore_provenance(session, universe_id, resource_id, entry.before_provenance)
            return revision
        if entry.operation == "create":
            if current is None:
                return None  # déjà supprimé depuis : rien à défaire
            if current.revision != expected:
                raise changed
            delete = direct.delete_relation if kind == "relation" else direct.delete_entity
            delete(actor, universe_id, resource_id, current.revision, campaign_ref=campaign_ref)
            return None
        if entry.operation == "update":
            if current is None or current.revision != expected:
                raise changed
            # Un champ absent de l'instantané (écrit avant sa migration, ex. `editions`) reste tel quel.
            fields = {name: entry.before.get(name) for name in EDITABLE[kind] if name in entry.before}
            where = {"campaign_ref": campaign_ref}
            if kind == "universe":
                direct.update_universe(actor, universe_id, UniversePatch.model_validate(
                    {**fields, "expected_revision": current.revision}), **where)
            elif kind == "entity":
                direct.update_entity(actor, universe_id, resource_id, EntityPatch.model_validate(
                    {**fields, "expected_revision": current.revision}), **where)
            else:
                direct.update_relation(actor, universe_id, resource_id, RelationPatch.model_validate(
                    {**fields, "expected_revision": current.revision}), **where)
        else:
            if current is not None:
                raise changed
            restored = self.repository.restore(universe_id, entry.before, kind)
            if kind == "entity":
                self._prepare_after_entity(session, restored)
                self._tasks_after_create(session, restored)
        self.repository.restore_provenance(session, universe_id, resource_id, entry.before_provenance)
        current = session.get(Universe, universe_id) if kind == "universe" else session.get(
            MODELS[kind], {"id": resource_id, "universe_id": universe_id})
        return current.revision
