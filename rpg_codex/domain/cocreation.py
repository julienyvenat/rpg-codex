"""Co-création d'un univers (CDC « Partage d'univers, monde partagé et co-création », lot 2 : PU-17 à PU-21).

- **Rôles** (PU-17, PU-20) : le hub garde les invités et leur rôle ; le codex revérifie le rôle COURANT (access.py). Un
  co-créateur écrit directement, un contributeur propose (pending.py), le créateur seul garde les réglages.
- **Historique** (PU-19) : toute écriture signée de l'univers de base entre dans `codex_history` (repository._history),
  avec son auteur, l'avant et l'après. Rétablir une entrée remet l'élément tel qu'il était AVANT cette modification, par
  une nouvelle écriture (elle-même dans l'historique, `restored_from`) ; la révision courante est exigée.
- **Édition simultanée** (PU-18, PU-21) : flux en direct (live.py) et présence ; l'élément qu'un autre vient d'enregistrer
  est signalé au Studio qui l'a ouvert, qui montre sa version avant d'enregistrer ; la révision attendue empêche
  d'écraser sans le voir.

Tout ceci ne porte que sur l'univers de base, sans campagne, pour les membres qui en ont la vue complète (créateur,
co-créateurs, contributeurs) : jamais un joueur, un membre qui a reçu l'univers ni un service.
"""
from __future__ import annotations

import re

from sqlalchemy import func
from sqlmodel import select

from . import live
from .models import Entity, HistoryEntry, Relation, Universe, utc_now
from .pending import EDITABLE
from .preparation import iso
from .repository import DomainError, Repository, current_version_in_session, detail
from .schemas import EntityPatch, RelationPatch, StrictModel, UniversePatch

RESOURCE = re.compile(r"[a-z_]+/[a-z0-9]+(?:[_-][a-z0-9]+)*\Z")
MODELS = {"entity": Entity, "relation": Relation}


class HistoryRestore(StrictModel):
    """Révision courante de l'élément, telle que l'a lue le Studio (absente : élément supprimé depuis)."""
    expected_revision: int | None = None


class PresenceUpdate(StrictModel):
    """Élément ouvert dans le Studio (None : aucun) ; « leave » : le Studio quitte l'univers."""
    resource_id: str | None = None


def history_view(row: HistoryEntry) -> dict:
    content = row.after or row.before or {}
    return {"seq": row.seq, "resource_id": row.resource_id, "resource_kind": row.resource_kind,
            "type": content.get("type", row.resource_kind) if row.resource_kind == "entity" else row.resource_kind,
            "name": content.get("name"), "operation": row.operation, "at": iso(row.at),
            "author": {"sub": row.actor_sub, "name": row.actor_name}, "origin": row.origin,
            "proposed_by": {"sub": row.proposed_by, "name": row.proposed_by_name} if row.proposed_by else None,
            "before": row.before, "after": row.after, "revision": row.revision, "restored_from": row.restored_from,
            "restorable": row.resource_kind != "map" and not (row.resource_kind == "universe" and row.operation != "update")}


class CoCreationMixin:
    """Méthodes de l'AccessService pour l'historique, le retour en arrière et l'édition simultanée."""

    def _team(self, session, actor, universe_id, operation):
        """Vue complète de l'univers de base, par un membre (créateur, co-créateur, contributeur) : jamais un service."""
        if current_version_in_session(session) < 30:
            raise DomainError("schema_not_initialized")
        if actor.token_use != "user" or actor.universe_scope is not None:
            raise DomainError("not_found")
        self._full(session, actor, universe_id, None, operation)

    # ---------- historique (PU-19) ----------
    def list_history(self, actor, universe_id, *, resource_id=None, limit=50, offset=0):
        self._actor(actor, "read")
        if resource_id is not None and (not isinstance(resource_id, str) or not RESOURCE.match(resource_id)):
            raise DomainError("validation_error")
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._team(session, actor, universe_id, "read")
            where = [HistoryEntry.universe_id == universe_id]
            if resource_id is not None:
                where.append(HistoryEntry.resource_id == resource_id)
            total = session.exec(select(func.count()).select_from(HistoryEntry).where(*where)).one()
            rows = session.exec(select(HistoryEntry).where(*where).order_by(HistoryEntry.seq.desc())
                                .offset(offset).limit(limit)).all()
            return {"universe_id": universe_id, "items": [history_view(row) for row in rows], "total": total,
                    "limit": limit, "offset": offset}

    def restore_history(self, actor, universe_id, seq, request):
        """Remet l'élément tel qu'il était avant l'entrée `seq` (création : il est supprimé)."""
        self._actor(actor, "write")
        request = HistoryRestore.model_validate(request.model_dump())
        if type(seq) is not int or seq < 1:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._team(session, actor, universe_id, "write")
            entry = session.get(HistoryEntry, seq)
            if entry is None or entry.universe_id != universe_id:
                raise DomainError("not_found")
            if not history_view(entry)["restorable"]:
                raise DomainError("validation_error", [detail("seq", "not_restorable",
                    "Maps and the creation of the universe are not restored from the history.")])
            kind, resource_id = entry.resource_kind, entry.resource_id
            current = session.get(Universe, universe_id) if kind == "universe" else session.get(
                MODELS[kind], {"id": resource_id, "universe_id": universe_id})
            if (current.revision if current is not None else None) != request.expected_revision:
                raise DomainError("conflict", [detail("expected_revision", "stale_revision",
                    "The element changed since you read the history; read it again.",
                    current_revision=current.revision if current is not None else None)])
            direct = self._direct()
            session.info[Repository.RESTORED_FROM] = seq
            try:
                if entry.operation == "create":
                    if current is None:
                        raise DomainError("conflict", [detail("seq", "already_absent", "This element is already deleted.")])
                    delete = direct.delete_relation if kind == "relation" else direct.delete_entity
                    delete(actor, universe_id, resource_id, current.revision)
                elif current is None:
                    restored = self.repository.restore(universe_id, entry.before, kind)
                    self.repository._authored(session, universe_id, resource_id)
                    if kind == "entity":
                        self._prepare_after_entity(session, restored)
                        self._tasks_after_create(session, restored)
                else:
                    # Un champ absent de l'instantané (écrit avant sa migration, ex. `genre`) reste tel quel.
                    fields = {name: entry.before.get(name) for name in EDITABLE[kind] if name in entry.before}
                    if kind == "universe":
                        direct.update_universe(actor, universe_id, UniversePatch.model_validate(
                            {**fields, "expected_revision": current.revision}))
                    elif kind == "entity":
                        direct.update_entity(actor, universe_id, resource_id, EntityPatch.model_validate(
                            {**fields, "expected_revision": current.revision}))
                    else:
                        direct.update_relation(actor, universe_id, resource_id, RelationPatch.model_validate(
                            {**fields, "expected_revision": current.revision}))
            finally:
                session.info.pop(Repository.RESTORED_FROM, None)
            current = session.get(Universe, universe_id) if kind == "universe" else session.get(
                MODELS[kind], {"id": resource_id, "universe_id": universe_id})
            return {"universe_id": universe_id, "restored_from": seq, "resource_id": resource_id,
                    "revision": current.revision if current is not None else None, "at": iso(utc_now())}

    # ---------- édition simultanée (PU-18, PU-21) ----------
    def live_check(self, actor, universe_id):
        """Autorise (et réautorise, toutes les 15 s) un flux en direct : vue complète de l'univers de base."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._team(session, actor, universe_id, "read")
        return live.HUB.present(universe_id)

    def announce_presence(self, actor, universe_id, update):
        update = PresenceUpdate.model_validate(update.model_dump())
        if update.resource_id is not None and update.resource_id != "leave" and (
                len(update.resource_id) > 200 or not RESOURCE.match(update.resource_id)):
            raise DomainError("validation_error")
        self.live_check(actor, universe_id)
        return {"universe_id": universe_id,
                "people": live.HUB.announce(universe_id, actor.sub, actor.name, update.resource_id)}
