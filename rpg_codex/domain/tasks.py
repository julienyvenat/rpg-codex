"""Liste de tâches d'un univers (CDC « Créer un univers par chat », lot 4, UC-17 et UC-18).

Ce qu'il reste à générer : portrait et voix de chaque PNJ, image de chaque lieu, préparation de chaque scène. Créer un PNJ
ou un lieu met ses tâches en file (déclenchement automatique) ; « Lancer » remet en file ce qui manque ou a échoué. Les
scènes passent par la file de préparation existante (domain/preparation.py) ; les autres tâches ont leur propre file,
lue par l'agent de rpg-gm-agents avec le scope de service `codex:prepare`, qui y rapporte l'avancement et les références
des médias produits (assets rpg-media). Le bloc identité du PNJ (portrait, voix confirmés : CDC Identité des PNJ) reste
celui de la fiche ; cette file ne fait que déclencher et suivre la génération.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints
from sqlmodel import select

from .models import Entity, MapPlace, PreparationRequest, PreparedElement, UniverseMap, UniverseTask, UniverseVersion, utc_now
from .preparation import bounded, entity_material, enqueue, iso
from .repository import DomainError, current_version_in_session
from .schemas import SLUG, StrictModel

TARGET_KINDS = {"npc": ("npc_portrait", "npc_voice"), "location": ("location_image",)}
# Identité des PNJ (lots 2 et 4) : répliques fétiches après confirmation d'une voix, cri d'une créature qui ne parle pas ;
# portrait, voix et cri d'un type de créature (`monster/<slug>`). Ces tâches n'existent que demandées (jamais « à faire »).
# Tables aléatoires (lot 1, TA-2) : proposition des tables de l'univers à partir du lore, cible = l'univers lui-même.
# Direction artistique (lot 2, DAU-9) : proposition de la fiche et planche de référence, cible = l'univers ; en file dès la
# création de l'univers et à chaque modification importante de la fiche (domain/art_direction.py).
TASK_KINDS = ("npc_portrait", "npc_voice", "location_image", "npc_lines", "creature_cry", "random_tables", "art_direction")
# Schéma qui accepte le type (contrainte de la table) : avant, la tâche n'est pas mise en file.
KIND_SCHEMA = {"art_direction": 33}
KIND_TARGET = {kind: target for target, kinds in TARGET_KINDS.items() for kind in kinds}
# Cartes 3D (CDC « Décors et cartes de combat en 3D », lot 3, DC-15) : `map_3d` ne passe par aucune file, ce sont les cartes à
# construire par l'IA du créateur, dans son Blender ; la liste les déduit de l'univers, « Lancer » n'y touche pas.
LIST_KINDS = (*TASK_KINDS, "scene_preparation", "map_3d")
STATES = ("todo", "queued", "in_progress", "ready", "error")


class TaskReport(StrictModel):
    """Rapport de l'agent : `request_revision` lue dans la file ; `in_progress` en cours, `ready` avec ses médias."""
    request_revision: int = Field(ge=0)
    status: Literal["in_progress", "ready", "error"]
    error_code: Annotated[str, StringConstraints(pattern=rf"^{SLUG}$", max_length=100)] | None = None
    result: dict | None = None


class TaskLaunch(StrictModel):
    """Lancer la liste : tout ce qui est à faire ou en erreur, ou seulement certains types / éléments."""
    kinds: list[Literal["npc_portrait", "npc_voice", "location_image", "npc_lines", "creature_cry", "random_tables",
                        "art_direction", "scene_preparation"]] | None = None
    target_ids: list[Annotated[str, StringConstraints(pattern=rf"^{SLUG}/{SLUG}$", max_length=200)]] | None = Field(
        default=None, max_length=500)
    redo_ready: bool = False


def tasks_schema(session):
    if current_version_in_session(session) < 12:
        raise DomainError("schema_not_initialized")


def request_task(session, universe_id, kind, target_id, reason="created"):
    """Met une tâche en file (sans effet avant le schéma 12, ni pour une version de campagne)."""
    if current_version_in_session(session) < KIND_SCHEMA.get(kind, 12) or session.get(UniverseVersion, universe_id) is not None:
        return
    row = session.get(UniverseTask, (universe_id, kind, target_id))
    now = utc_now()
    if row is None:
        row = UniverseTask(universe_id=universe_id, kind=kind, target_id=target_id, reason=reason, requested_at=now, updated_at=now)
    else:
        row.requested_revision += 1
        row.status, row.error_code, row.reason, row.requested_at, row.updated_at = "queued", None, reason, now, now
    session.add(row)


def task_view(row: UniverseTask) -> dict:
    return {"kind": row.kind, "target_id": row.target_id, "status": row.status, "revision": row.requested_revision,
            "processed_revision": row.processed_revision, "pending": row.requested_revision > row.processed_revision,
            "reason": row.reason, "error_code": row.error_code, "result": row.result, "requested_at": iso(row.requested_at),
            "updated_at": iso(row.updated_at)}


def state_of(row: UniverseTask | None) -> str:
    if row is None:
        return "todo"
    if row.status in ("in_progress", "error"):
        return row.status
    return "queued" if row.requested_revision > row.processed_revision else row.status


class TasksMixin:
    """Méthodes de l'AccessService pour la liste de tâches (mêmes contrôles d'acteur que la préparation)."""

    # ---------- déclenchement automatique (UC-18) ----------
    def _tasks_after_create(self, session, entity):
        for kind in TARGET_KINDS.get(entity.type, ()):
            request_task(session, entity.universe_id, kind, entity.id)

    def _forget_tasks(self, session, universe_id, entity_id):
        if current_version_in_session(session) < 12:
            return
        self._forget_identity(session, universe_id, entity_id)
        for row in session.exec(select(UniverseTask).where(UniverseTask.universe_id == universe_id,
                                                           UniverseTask.target_id == entity_id)):
            session.delete(row)

    # ---------- créateur et MJ (vue MJ complète) ----------
    def _task_list(self, session, universe_id):
        entities = list(session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id)))
        rows = {(row.kind, row.target_id): row for row in session.exec(select(UniverseTask).where(
            UniverseTask.universe_id == universe_id))}
        prepared = {}
        if current_version_in_session(session) >= 11:
            for row in session.exec(select(PreparedElement).where(PreparedElement.universe_id == universe_id,
                                                                  PreparedElement.improvised_session.is_(None))):
                prepared.setdefault(row.owner_id, []).append(row)
            requests = {row.owner_id: row for row in session.exec(select(PreparationRequest).where(
                PreparationRequest.universe_id == universe_id))}
        else:
            requests = {}
        items = []
        names = {entity.id: entity.name for entity in entities}
        for entity in entities:
            name = entity.name
            for kind in TARGET_KINDS.get(entity.type, ()):
                row = rows.pop((kind, entity.id), None)
                items.append({"kind": kind, "target_id": entity.id, "target_type": entity.type, "name": name,
                              "state": state_of(row), "error_code": row.error_code if row else None,
                              "result": row.result if row else None,
                              "updated_at": iso(row.updated_at) if row else None})
            if entity.type == "scene":
                elements, request = prepared.get(entity.id, []), requests.get(entity.id)
                pending = request is not None and request.requested_revision > request.processed_revision
                if any(element.status == "error" for element in elements):
                    state = "error"
                elif any(element.status == "in_progress" for element in elements):
                    state = "in_progress"
                elif pending:
                    state = "queued"
                elif elements:
                    state = "ready"
                else:
                    state = "todo"
                items.append({"kind": "scene_preparation", "target_id": entity.id, "target_type": "scene", "name": name,
                              "state": state, "error_code": None, "result": None,
                              "updated_at": iso(request.requested_at) if request else None})
        if current_version_in_session(session) >= 13:
            items.extend(self._map_3d_tasks(session, universe_id, entities))
        if current_version_in_session(session) >= KIND_SCHEMA["art_direction"]:  # toujours listée : chaque univers a sa fiche
            row = rows.pop(("art_direction", universe_id), None)
            items.append({"kind": "art_direction", "target_id": universe_id, "target_type": "universe",
                          "name": self.repository._universe(session, universe_id).name, "state": state_of(row),
                          "error_code": row.error_code if row else None, "result": row.result if row else None,
                          "updated_at": iso(row.updated_at) if row else None})
        if any(target_id == universe_id for _, target_id in rows):
            names[universe_id] = self.repository._universe(session, universe_id).name  # propositions de tables
        for (kind, target_id), row in sorted(rows.items(), key=lambda pair: (pair[0][1], pair[0][0])):
            if target_id not in names and not target_id.startswith("monster/"):
                continue  # tâche d'un élément supprimé
            items.append({"kind": kind, "target_id": target_id, "target_type": target_id.split("/", 1)[0],
                          "name": names.get(target_id) or {"en": target_id.split("/", 1)[1], "fr": None},
                          "state": state_of(row), "error_code": row.error_code, "result": row.result,
                          "updated_at": iso(row.updated_at)})
        return items

    @staticmethod
    def _map_3d_tasks(session, universe_id, entities):
        """Cartes à construire en 3D (DC-15) : chaque carte encore en 2D (dont la 2D de secours), chaque carte 3D dont le
        dernier paquet a été refusé, et chaque lieu d'une scène qu'aucune carte ne place. Une carte 3D reçue est prête."""
        items = []
        placed = set(session.exec(select(MapPlace.location_id).join(
            UniverseMap, (UniverseMap.universe_id == MapPlace.universe_id) & (UniverseMap.id == MapPlace.map_id))
            .where(MapPlace.universe_id == universe_id, UniverseMap.level == "place")))  # carte de combat seulement (DC-16)
        for card in session.exec(select(UniverseMap).where(UniverseMap.universe_id == universe_id).order_by(UniverseMap.id)):
            rejected = (card.origin or {}).get("last_rejected")
            state = "error" if rejected else "ready" if card.way == "3d" else "todo"
            items.append({"kind": "map_3d", "target_id": card.id, "target_type": "map", "name": card.name, "state": state,
                          "error_code": rejected.get("code") if rejected else None,
                          "result": {"way": card.way, "version": card.version, "level": card.level},
                          "updated_at": iso(card.updated_at)})
        scenes = {entity.data.get("location_id") for entity in entities if entity.type == "scene"}
        for entity in entities:
            if entity.type == "location" and entity.id in scenes and entity.id not in placed:
                items.append({"kind": "map_3d", "target_id": entity.id, "target_type": "location", "name": entity.name,
                              "state": "todo", "error_code": None, "result": None, "updated_at": None})
        return items

    def universe_tasks(self, actor, universe_id, *, kind=None, state=None, campaign_ref=None):
        """Liste de tâches de l'univers et son avancement (`todo`, `queued`, `in_progress`, `ready`, `error`)."""
        self._actor(actor, "read")
        if kind is not None and kind not in LIST_KINDS or state is not None and state not in STATES:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            tasks_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "read")
            items = self._task_list(session, universe_id)
            totals = {name: {value: 0 for value in STATES} for name in LIST_KINDS}
            for item in items:
                totals[item["kind"]][item["state"]] += 1
            selected = [item for item in items if (kind is None or item["kind"] == kind) and (state is None or item["state"] == state)]
            return {"universe_id": universe_id, "items": selected, "total": len(selected), "totals": totals,
                    "done": sum(item["state"] == "ready" for item in items), "count": len(items)}

    def launch_universe_tasks(self, actor, universe_id, launch: TaskLaunch | None = None, *, campaign_ref=None):
        """Lance la liste (UC-18) : met en file les tâches à faire ou en erreur (et les prêtes si `redo_ready`)."""
        self._actor(actor, "write")
        launch = TaskLaunch.model_validate((launch or TaskLaunch()).model_dump())
        with self.repository.transaction() as session:
            tasks_schema(session)
            self._full(session, actor, universe_id, campaign_ref, "write")
            if session.get(UniverseVersion, universe_id) is not None:
                raise DomainError("forbidden")  # le contenu préparé appartient à l'univers de base
            wanted = set(launch.kinds or LIST_KINDS)
            targets = set(launch.target_ids) if launch.target_ids is not None else None
            redo = ("todo", "error", "ready") if launch.redo_ready else ("todo", "error")
            launched = []
            for item in self._task_list(session, universe_id):
                if item["kind"] == "map_3d":
                    continue  # construit par l'IA du créateur : aucune file à remplir
                if item["kind"] not in wanted or targets is not None and item["target_id"] not in targets or item["state"] not in redo:
                    continue
                if item["kind"] == "scene_preparation":
                    enqueue(session, universe_id, item["target_id"], "launch")
                else:
                    request_task(session, universe_id, item["kind"], item["target_id"], "launch")
                launched.append({"kind": item["kind"], "target_id": item["target_id"]})
            return {"universe_id": universe_id, "launched": launched}

    # ---------- agent de génération (scope de service codex:prepare) ----------
    def task_queue(self, actor, *, kind=None, limit=20, offset=0):
        """Tâches à traiter, du plus ancien au plus récent (tous univers de base)."""
        self._preparer(actor)
        if kind is not None and kind not in TASK_KINDS:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            tasks_schema(session)
            query = select(UniverseTask).where(UniverseTask.requested_revision > UniverseTask.processed_revision)
            if kind is not None:
                query = query.where(UniverseTask.kind == kind)
            rows = session.exec(query.order_by(UniverseTask.requested_at, UniverseTask.universe_id, UniverseTask.kind,
                                               UniverseTask.target_id)).all()
            values = [{"universe_id": row.universe_id, **task_view(row)} for row in rows]
            return self._page(values, limit, offset, "en")

    def _task(self, session, universe_id, kind, target_id):
        if kind not in TASK_KINDS or not isinstance(target_id, str) or not re.fullmatch(rf"{SLUG}/{SLUG}", target_id):
            raise DomainError("validation_error")
        row = session.get(UniverseTask, (universe_id, kind, target_id))
        if row is None:
            raise DomainError("not_found")
        return row

    def task_material(self, actor, universe_id, kind, target_id):
        """Ce dont l'agent a besoin pour une tâche : l'élément (vue MJ complète), son univers, sa race ou son lieu parent."""
        self._preparer(actor)
        with self.repository.transaction() as session:
            tasks_schema(session)
            universe = self.repository._universe(session, universe_id)
            row = self._task(session, universe_id, kind, target_id)
            target = session.get(Entity, {"id": target_id, "universe_id": universe_id})
            related = []
            if target is not None and target.type == "npc" and target.data.get("race_id"):
                related.append(session.get(Entity, {"id": target.data["race_id"], "universe_id": universe_id}))
            if kind == "random_tables":
                return {"universe": {"id": universe.id, "edition_id": universe.edition_id, "name": universe.name,
                                     "description": universe.description},
                        "task": task_view(row), "target": None, **self._random_tables_material(session, universe_id)}
            if kind == "art_direction":
                return {"universe": {"id": universe.id, "edition_id": universe.edition_id, "name": universe.name,
                                     "description": universe.description},
                        "task": task_view(row), "target": None, **self._art_direction_material(session, universe_id)}
            return {"universe": {"id": universe.id, "edition_id": universe.edition_id, "name": universe.name,
                                 "description": universe.description},
                    "task": task_view(row), "target": entity_material(target),
                    "related": [entity_material(value) for value in related if value is not None],
                    # Bloc identité (descriptions, voix confirmée…) : ce qu'il faut pour proposer ou enregistrer.
                    "identity": self._identity_material(session, universe_id, target_id)}

    def report_universe_task(self, actor, universe_id, kind, target_id, report: TaskReport):
        """Avancement d'une tâche. Une demande arrivée pendant le travail laisse la tâche en file (`pending`)."""
        self._preparer(actor)
        report = TaskReport.model_validate(report.model_dump())
        bounded({"result": report.result})
        with self.repository.transaction() as session:
            tasks_schema(session)
            self.repository._universe(session, universe_id)
            row = self._task(session, universe_id, kind, target_id)
            if report.request_revision > row.requested_revision:
                raise DomainError("conflict")
            if report.status == "error" and report.error_code is None:
                raise DomainError("validation_error")
            row.status, row.worker_sub, row.updated_at = report.status, actor.sub, utc_now()
            row.error_code = report.error_code if report.status == "error" else None
            if report.status == "ready":
                row.result = report.result
            if report.status != "in_progress" and report.request_revision > row.processed_revision:
                row.processed_revision = report.request_revision
            if report.status == "error" and report.request_revision == 0:
                row.requested_at = utc_now()  # échec sans travail : la tâche repasse en fin de file
            session.add(row)
            session.flush()
            return task_view(row)
