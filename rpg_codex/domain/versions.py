"""Versions d'univers par campagne (mémoire de campagne, lot 4 : MC-12 à MC-15).

- Un univers a une version de base ; chaque campagne rattachée reçoit **sa version**, un univers interne complet copié
  au rattachement depuis la base ou depuis la version d'une campagne précédente du même univers (MC-13).
- Toute requête qui porte le `campaign_ref` de la campagne est servie par sa version (REST, MCP, recherche, Studio) :
  ce qui est improvisé en partie y est écrit et la base n'est jamais touchée (MC-12, MC-14). L'identifiant interne de
  la version ne sort jamais : les réponses parlent de l'univers de base.
- Chaque version garde, par élément, le contenu de la base qu'elle a vu en dernier (`VersionBaseline`). Version
  différente de la référence : changement local, que le créateur de l'univers peut **remonter dans la base** (MC-14).
  Base différente de la référence : mise à jour **proposée** à la campagne, qui l'accepte ou la refuse ; rien n'est
  jamais appliqué d'office (MC-15).
"""
from __future__ import annotations

import inspect
import json
import re
from functools import wraps
from hashlib import sha256
from uuid import uuid4

from sqlmodel import select

from .database import index_job_id
from .models import (ArtDirection, StylePrecision, CampaignUniverse, CopyBaseline, UniverseCopy, DocumentSegment, EmbeddingConsent, Entity, Improvisation, IndexJob, PreparationRequest,
                     PreparedElement, Provenance, Relation, ReservedId, Revelation, ScenarioPosition, ScenarioUsage, Universe,
                     UniverseVersion, VersionBaseline)
from .repository import DomainError, current_version_in_session
from .schemas import SLUG, EntityCreate, EntityPatch, RelationCreate, RelationPatch

ENTITY_FIELDS = ("type", "name", "body", "visibility", "field_visibility", "data", "tags", "sources")
RELATION_FIELDS = ("source_id", "target_id", "kind", "visibility", "field_visibility")
# Parents avant enfants : un élément ne référence que des types placés avant lui.
TYPE_ORDER = ("location", "faction", "npc", "item", "ability", "lore", "scenario", "act", "scene", "encounter", "clue")
MAX_SELECTION = 500


def content(resource) -> dict:
    fields = ENTITY_FIELDS if isinstance(resource, Entity) else RELATION_FIELDS
    return json.loads(json.dumps({field: getattr(resource, field) for field in fields}, sort_keys=True, default=str))


def same(left, right) -> bool:
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def version_id(base_id):
    """Identifiant interne, tiré au hasard : personne ne peut le deviner ni le réserver en créant un univers."""
    return f"{base_id[:170]}-v-{uuid4().hex}"


def _versions(service):
    """L'AccessService lui-même, ou celui d'un service qui s'appuie dessus (onboarding…)."""
    return service if isinstance(service, VersionsMixin) else service.access


def routed(method):
    """Sert la version de la campagne à la place de la base pour une méthode `(actor, universe_id, …, campaign_ref=)`."""
    signature = inspect.signature(method)

    @wraps(method)
    def wrapper(self, actor, universe_id, *args, **kwargs):
        try:
            campaign_ref = signature.bind(self, actor, universe_id, *args, **kwargs).arguments.get("campaign_ref")
        except TypeError:
            campaign_ref = None  # la méthode lèvera elle-même l'erreur d'appel
        versions = _versions(self)
        target = versions._route(universe_id, campaign_ref)
        return versions._unroute(method(self, actor, target, *args, **kwargs), target, universe_id)
    return wrapper


def routed_value(method):
    """Même chose pour une création dont l'univers est porté par `value.universe_id`."""
    @wraps(method)
    def wrapper(self, actor, value, *args, **kwargs):
        base_id = getattr(value, "universe_id", None)
        target = self._route(base_id, kwargs.get("campaign_ref"))
        if target != base_id:
            value = value.model_copy(update={"universe_id": target})
        return self._unroute(method(self, actor, value, *args, **kwargs), target, base_id)
    return wrapper


class VersionsMixin:
    """Méthodes de l'AccessService pour les versions d'univers par campagne."""

    # ---- routage ----
    def _route(self, universe_id, campaign_ref):
        if not isinstance(universe_id, str) or not isinstance(campaign_ref, str):
            return universe_id
        with self.repository.transaction() as session:
            if current_version_in_session(session) < 9:
                return universe_id
            version = session.exec(select(UniverseVersion).where(
                UniverseVersion.base_id == universe_id, UniverseVersion.campaign_ref == campaign_ref)).first()
            return version.universe_id if version is not None else universe_id

    @staticmethod
    def _unroute(value, internal, public):
        """Remplace l'identifiant interne de la version par celui de la base dans une réponse."""
        if internal == public:
            return value
        if isinstance(value, dict):
            return {key: VersionsMixin._unroute(item, internal, public) for key, item in value.items()}
        if isinstance(value, list):
            return [VersionsMixin._unroute(item, internal, public) for item in value]
        return public if value == internal else value

    @staticmethod
    def _version_of(session, universe_id):
        if current_version_in_session(session) < 9:
            return None
        return session.get(UniverseVersion, universe_id)

    # ---- création (MC-13) ----
    def _create_version(self, session, actor, base, campaign_ref, source_campaign_ref=None):
        """Version de la campagne ; une version existante est gardée telle quelle (le point de départ ne change plus)."""
        existing = session.exec(select(UniverseVersion).where(
            UniverseVersion.base_id == base.id, UniverseVersion.campaign_ref == campaign_ref)).first()
        if existing is not None:
            return existing
        source = None
        if source_campaign_ref is not None:
            source = session.exec(select(UniverseVersion).where(
                UniverseVersion.base_id == base.id, UniverseVersion.campaign_ref == source_campaign_ref)).first()
        # Campagne d'origine sans version (rattachée ou non) : elle lisait la base en direct, sa « version » est la base.
        origin = self.repository._universe(session, source.universe_id) if source is not None else base
        target = version_id(base.id)
        if session.get(Universe, target) is not None:
            raise DomainError("conflict")
        session.add(Universe(id=target, owner_sub=base.owner_sub, edition_id=origin.edition_id, rules_system=origin.rules_system,
                             editions=list(origin.editions) if origin.editions is not None else None,
                             name=dict(origin.name), description=dict(origin.description) if origin.description else None))
        session.flush()
        session.add(ReservedId(id=target, universe_id=target))
        version = UniverseVersion(universe_id=target, base_id=base.id, campaign_ref=campaign_ref,
                                  source_campaign_ref=source_campaign_ref, created_by=actor.sub)
        session.add(version)
        session.add(CampaignUniverse(campaign_ref=campaign_ref, universe_id=target))
        session.flush()
        entities = self._copy_content(session, origin, target)
        if source is not None:
            for row in session.exec(select(VersionBaseline).where(VersionBaseline.universe_id == origin.id)):
                session.add(VersionBaseline(universe_id=target, resource_id=row.resource_id, kind=row.kind,
                                            content=row.content))
        else:
            for row in entities:
                session.add(VersionBaseline(universe_id=target, resource_id=row.id, kind="entity", content=content(row)))
            for row in session.exec(select(Relation).where(Relation.universe_id == origin.id)):
                session.add(VersionBaseline(universe_id=target, resource_id=row.id, kind="relation", content=content(row)))
        # Ce que les joueurs savaient déjà : révélations de la campagne d'origine (mêmes joueurs) et celles que la
        # campagne a reçues sur la base avant d'avoir sa version, pour les éléments présents dans la version.
        present = {row.id for row in entities} | {row.id for row in session.exec(
            select(Relation).where(Relation.universe_id == target))}
        known = [*session.exec(select(Revelation).where(Revelation.universe_id == origin.id,
                                                        Revelation.campaign_ref == source_campaign_ref))] \
            if source_campaign_ref is not None else []
        known += session.exec(select(Revelation).where(Revelation.universe_id == base.id,
                                                       Revelation.campaign_ref == campaign_ref))
        seen = set()
        for row in known:
            key = (row.resource_id, row.scope, row.field_path)
            if row.resource_id not in present or key in seen:
                continue
            seen.add(key)
            value = Revelation(id="revelation/" + str(uuid4()), universe_id=target, campaign_ref=campaign_ref,
                               resource_id=row.resource_id, scope=row.scope, field_path=row.field_path,
                               revealed_by=row.revealed_by, revealed_at=row.revealed_at)
            session.add(ReservedId(id=value.id, universe_id=target))
            session.add(value)
        session.flush()
        return version

    def _copy_content(self, session, origin, target):
        """Copie dans l'univers `target` (déjà créé et réservé) le contenu de `origin` : ids réservés, éléments, relations, positions,
        provenance, direction artistique et index. Renvoie les entités copiées. Sur une session qui retient des éléments
        (sharing.py), ils ne sont pas copiés."""
        for row in session.exec(select(ReservedId).where(ReservedId.universe_id == origin.id, ReservedId.id != origin.id)):
            session.add(ReservedId(id=row.id, universe_id=target, deleted=row.deleted))
        entities = list(session.exec(select(Entity).where(Entity.universe_id == origin.id)))
        for row in entities:
            session.add(Entity(**{**row.model_dump(), "universe_id": target}))
        session.flush()
        for row in session.exec(select(ScenarioPosition).where(ScenarioPosition.universe_id == origin.id)):
            session.add(ScenarioPosition(**{**row.model_dump(), "universe_id": target}))
        for row in session.exec(select(Relation).where(Relation.universe_id == origin.id)):
            session.add(Relation(**{**row.model_dump(), "universe_id": target}))
        if current_version_in_session(session) >= 10:
            # La version garde la provenance de ce qu'elle copie (UC-9) ; l'univers lui-même change d'id.
            for row in session.exec(select(Provenance).where(Provenance.universe_id == origin.id)):
                resource_id = target if row.resource_id == origin.id else row.resource_id
                session.add(Provenance(**{**row.model_dump(), "universe_id": target, "resource_id": resource_id}))
        if current_version_in_session(session) >= 26:
            from .art_direction import copy_to_version
            copy_to_version(session, origin.id, target)
        session.flush()
        self._copy_index(session, origin.id, target, entities)
        return entities

    @staticmethod
    def _copy_index(session, origin_id, target, entities):
        # Pas de copie du consentement aux embeddings externes : celui de la base vaut pour ses versions (search.py).
        revisions = {row.id: row.revision for row in entities}
        indexed = set()
        for row in session.exec(select(DocumentSegment).where(DocumentSegment.universe_id == origin_id)):
            if revisions.get(row.resource_id) != row.revision:
                continue
            identity = json.dumps([target, row.resource_id, row.field_path, row.lang, row.body_text,
                                   row.embedding_model, row.embedding_dimension], ensure_ascii=False)
            session.add(DocumentSegment(**{**row.model_dump(), "id": sha256(identity.encode()).hexdigest(),
                                           "universe_id": target}))
            indexed.add(row.resource_id)
        for resource_id, revision in revisions.items():
            job = session.get(IndexJob, index_job_id(origin_id, resource_id, revision))
            state = job.state if job is not None and resource_id in indexed else "queued"
            session.add(IndexJob(id=index_job_id(target, resource_id, revision), universe_id=target,
                                 resource_id=resource_id, revision=revision, state=state))

    @staticmethod
    def _delete_version(session, version):
        """Supprime la version d'une campagne dissociée : contenu, index, révélations et références internes."""
        target = version.universe_id
        models = (Revelation, VersionBaseline, DocumentSegment, IndexJob, ScenarioPosition, Relation, EmbeddingConsent)
        if current_version_in_session(session) >= 10:
            models += (Provenance,)
        if current_version_in_session(session) >= 11:
            models += (PreparedElement, PreparationRequest, Improvisation, ScenarioUsage)
        if current_version_in_session(session) >= 26:
            models += (ArtDirection,)
        if current_version_in_session(session) >= 37:
            models += (StylePrecision,)
        for model in models:
            for row in session.exec(select(model).where(model.universe_id == target)):
                session.delete(row)
        session.flush()
        for row in session.exec(select(Entity).where(Entity.universe_id == target)):
            session.delete(row)
        session.flush()
        for model in (ReservedId, CampaignUniverse):
            for row in session.exec(select(model).where(model.universe_id == target)):
                session.delete(row)
        session.delete(version)
        session.flush()
        session.delete(session.get(Universe, target))
        session.flush()

    # ---- comparaison ----
    @staticmethod
    def _elements(session, universe_id):
        values = {row.id: ("entity", row) for row in session.exec(select(Entity).where(Entity.universe_id == universe_id))}
        values.update({row.id: ("relation", row) for row in session.exec(select(Relation).where(Relation.universe_id == universe_id))})
        return values

    @staticmethod
    def _baselines(session, universe_id):
        """Références d'une version de campagne ou d'une copie (sharing.py) : leurs ids d'univers ne se recoupent jamais."""
        rows = list(session.exec(select(VersionBaseline).where(VersionBaseline.universe_id == universe_id)))
        if current_version_in_session(session) >= 31:
            rows += session.exec(select(CopyBaseline).where(CopyBaseline.universe_id == universe_id))
        return {row.resource_id: row for row in rows}

    @staticmethod
    def _label(kind, resource, fallback):
        if kind == "entity" and resource is not None:
            return resource.name
        if kind == "entity" and isinstance(fallback, dict):
            return fallback.get("name")
        return None

    def _diff(self, session, version, against_base):
        """Changements locaux de la version (against_base=False) ou de la base (True), relativement à la référence."""
        baselines = self._baselines(session, version.universe_id)
        # Campagne d'un univers reçu : un scénario qu'elle ne reçoit pas (ou plus) n'est ni proposé ni retiré (sharing.py).
        # Les changements propres de la campagne, eux, se listent tous : y filtrer trahirait les ids retenus de la base.
        hidden = session.info.get("codex_withheld", {}).get(version.base_id, set()) if against_base else set()
        current = self._elements(session, version.base_id if against_base else version.universe_id)
        other = self._elements(session, version.universe_id if against_base else version.base_id)
        changes = []
        for resource_id in sorted(set(current) | set(baselines)):
            kind, resource = current.get(resource_id, (baselines[resource_id].kind if resource_id in baselines else None, None))
            now = content(resource) if resource is not None else None
            reference = baselines[resource_id].content if resource_id in baselines else None
            if hidden and (resource_id in hidden or {(now or {}).get("source_id"), (now or {}).get("target_id"),
                                                     (reference or {}).get("source_id"), (reference or {}).get("target_id")} & hidden):
                continue
            if same(now, reference):
                continue
            change = "added" if reference is None else "deleted" if now is None else "modified"
            other_kind, other_resource = other.get(resource_id, (kind, None))
            other_now = content(other_resource) if other_resource is not None else None
            changes.append({
                "resource_id": resource_id, "kind": kind, "change": change,
                "type": (now or reference).get("type", "relation"),
                "name": self._label(kind, resource, reference) or self._label(kind, other_resource, None),
                # Le même élément a aussi changé de l'autre côté : l'appliquer écrase cet autre changement.
                "conflict": not same(other_now, reference),
            })
        return changes

    # ---- application ----
    def _apply(self, session, target_id, items):
        """Écrit dans `target_id` le contenu voulu de chaque élément (None : suppression), parents d'abord.

        Un élément qui référence un élément absent de la cible (PNJ improvisé non sélectionné…) est refusé :
        validation_error, et rien n'est écrit (transaction annulée)."""
        try:
            self._write(session, target_id, items)
        except DomainError as error:
            raise DomainError("validation_error" if error.code == "not_found" else error.code) from None

    def _write(self, session, target_id, items):
        def rank(item):
            resource_id, kind, wanted = item
            entity_type = (wanted or {}).get("type") or resource_id.split("/", 1)[0]
            order = TYPE_ORDER.index(entity_type) if entity_type in TYPE_ORDER else len(TYPE_ORDER)
            if kind == "relation":
                return (0, 0, resource_id) if wanted is None else (2, 0, resource_id)
            return (1, order, resource_id) if wanted is not None else (3, -order, resource_id)

        for resource_id, kind, wanted in sorted(items, key=rank):
            model = Entity if kind == "entity" else Relation
            existing = session.get(model, {"id": resource_id, "universe_id": target_id})
            if wanted is None:
                if existing is None:
                    continue
                for revelation in session.exec(select(Revelation).where(
                        Revelation.universe_id == target_id, Revelation.resource_id == resource_id)):
                    self._delete_revelation(session, revelation)
                if kind == "entity":
                    self.repository.delete_entity(target_id, resource_id, existing.revision)
                    self._forget_entity(session, target_id, existing)
                    self._forget_tasks(session, target_id, resource_id)
                else:
                    self.repository.delete_relation(target_id, resource_id, existing.revision)
            elif existing is None:
                if kind == "entity":
                    created = self.repository.create_entity(EntityCreate.model_validate({**wanted, "id": resource_id, "universe_id": target_id}))
                    self._prepare_after_entity(session, created)  # remontée vers la base : préparée comme au Studio
                    self._tasks_after_create(session, created)  # et sa liste de tâches (jamais pour une version)
                else:
                    self.repository.create_relation(RelationCreate.model_validate({**wanted, "id": resource_id, "universe_id": target_id}))
            elif not same(content(existing), wanted):
                if kind == "entity":
                    if wanted["type"] != existing.type:
                        raise DomainError("conflict")
                    patch = {key: value for key, value in wanted.items() if key != "type"}
                    updated = self.repository.update_entity(target_id, resource_id, EntityPatch.model_validate(
                        {**patch, "expected_revision": existing.revision}))
                    self._prepare_after_entity(session, updated)
                else:
                    self.repository.update_relation(target_id, resource_id, RelationPatch.model_validate(
                        {**wanted, "expected_revision": existing.revision}))

    @staticmethod
    def _rebase(session, version, resource_id, kind, base_content):
        model = CopyBaseline if isinstance(version, UniverseCopy) else VersionBaseline
        row = session.get(model, {"universe_id": version.universe_id, "resource_id": resource_id})
        if base_content is None:
            if row is not None:
                session.delete(row)
            return
        if row is None:
            row = model(universe_id=version.universe_id, resource_id=resource_id, kind=kind, content=base_content)
        row.kind, row.content = kind, base_content
        session.add(row)

    @staticmethod
    def _selection(resource_ids, changes):
        if (not isinstance(resource_ids, list) or not resource_ids or len(resource_ids) > MAX_SELECTION
                or any(not isinstance(value, str) for value in resource_ids) or len(set(resource_ids)) != len(resource_ids)):
            raise DomainError("validation_error")
        by_id = {change["resource_id"]: change for change in changes}
        if any(value not in by_id for value in resource_ids):
            raise DomainError("not_found")  # plus de changement en attente pour cet élément (déjà traité)
        return [by_id[value] for value in resource_ids]

    # ---- accès ----
    def _campaign_version(self, session, actor, universe_id, campaign_ref, operation):
        """Version de la campagne, après contrôle d'accès sur la version (MJ de la campagne ou propriétaire)."""
        self._campaign(campaign_ref)
        version = session.exec(select(UniverseVersion).where(
            UniverseVersion.base_id == universe_id, UniverseVersion.campaign_ref == campaign_ref)).first() \
            if current_version_in_session(session) >= 9 else None
        if version is None:
            # Ni existence de la base ni rattachement ne se devinent : même réponse qu'un univers inconnu.
            self._actor(actor, "read")
            raise DomainError("not_found")
        _, mode = self._context(session, actor, version.universe_id, campaign_ref, operation)
        if mode != "full":
            raise DomainError("not_found")
        return version

    def _version_view(self, session, version, lang):
        return {"universe_id": version.base_id, "campaign_ref": version.campaign_ref,
                "source": version.source_campaign_ref or "base", "created_at": version.created_at,
                "local_changes": len(self._diff(session, version, against_base=False)),
                "base_updates": len(self._diff(session, version, against_base=True)), "lang": lang}

    def list_versions(self, actor, universe_id, *, lang="en", limit=50, offset=0):
        """Versions de campagne d'un univers, pour son créateur (affichage clair des divergences)."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            rows = session.exec(select(UniverseVersion).where(UniverseVersion.base_id == universe_id)
                                .order_by(UniverseVersion.campaign_ref)) if current_version_in_session(session) >= 9 else []
            return self._page([self._version_view(session, row, lang) for row in rows], limit, offset, lang)

    def get_version(self, actor, universe_id, *, campaign_ref, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            version = self._campaign_version(session, actor, universe_id, campaign_ref, "read")
            return self._version_view(session, version, lang)

    def version_changes(self, actor, universe_id, *, campaign_ref, lang="en"):
        """Ce que la campagne a changé par rapport à la base (improvisations, PNJ morts…), à remonter ou non (MC-14)."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            version = self._campaign_version(session, actor, universe_id, campaign_ref, "read")
            items = [{**change, "name": self._localize(change["name"], lang)}
                     for change in self._diff(session, version, against_base=False)]
            return {"items": items, "total": len(items), "lang": lang}

    def promote(self, actor, universe_id, *, campaign_ref, resource_ids):
        """Remonte dans l'univers de base des changements de la version (créateur de l'univers seul, MC-14)."""
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            version = self._campaign_version(session, actor, universe_id, campaign_ref, "read")
            selected = self._selection(resource_ids, self._diff(session, version, against_base=False))
            elements = self._elements(session, version.universe_id)
            wanted = {change["resource_id"]: (content(elements[change["resource_id"]][1])
                                              if change["resource_id"] in elements else None) for change in selected}
            self._apply(session, universe_id, [(change["resource_id"], change["kind"], wanted[change["resource_id"]])
                                               for change in selected])
            for change in selected:
                self._rebase(session, version, change["resource_id"], change["kind"], wanted[change["resource_id"]])
            return {"universe_id": universe_id, "campaign_ref": campaign_ref,
                    "promoted": [change["resource_id"] for change in selected]}

    def base_updates(self, actor, universe_id, *, campaign_ref, lang="en"):
        """Modifications de la base depuis la copie, proposées à la campagne (MC-15)."""
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            version = self._campaign_version(session, actor, universe_id, campaign_ref, "read")
            items = [{**change, "name": self._localize(change["name"], lang)}
                     for change in self._diff(session, version, against_base=True)]
            return {"items": items, "total": len(items), "lang": lang}

    def decide_base_updates(self, actor, universe_id, *, campaign_ref, resource_ids, decision):
        """Accepte (applique à la version) ou refuse (garde la version telle quelle) des mises à jour de la base.

        Dans les deux cas l'élément n'est plus proposé tant que la base ne change pas à nouveau ; jamais imposé."""
        self._actor(actor, "write")
        if decision not in ("accept", "decline"):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            version = self._campaign_version(session, actor, universe_id, campaign_ref, "write")
            selected = self._selection(resource_ids, self._diff(session, version, against_base=True))
            elements = self._elements(session, universe_id)
            wanted = {change["resource_id"]: (content(elements[change["resource_id"]][1])
                                              if change["resource_id"] in elements else None) for change in selected}
            if decision == "accept":
                self._apply(session, version.universe_id,
                            [(change["resource_id"], change["kind"], wanted[change["resource_id"]]) for change in selected])
            for change in selected:
                self._rebase(session, version, change["resource_id"], change["kind"], wanted[change["resource_id"]])
            return {"universe_id": universe_id, "campaign_ref": campaign_ref, "decision": decision,
                    "resource_ids": [change["resource_id"] for change in selected]}

    @staticmethod
    def _source_campaign(value):
        if value is not None and (not isinstance(value, str) or not re.fullmatch("campaign/" + SLUG, value)):
            raise DomainError("validation_error")
        return value
