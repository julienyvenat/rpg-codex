"""Single policy and projection layer used by REST, MCP, UI and indexing."""
from __future__ import annotations

import re
import unicodedata
from copy import copy, deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from sqlmodel import select

from rpg_codex.core.actor import VerifiedActor
from rpg_kit.identity import InvalidIdentity, SERVICE_NAMES
from rpg_codex.core.membership import UnavailableMembership
from rpg_codex.core.observability import LOGGER
from rpg_codex.core.rules import UnavailableRules, apply_overrides
from .database import current_version
from .house_rules import HouseRulesMixin
from .music import MusicMixin
from .random_tables import RandomTablesMixin
from .maps import MapsMixin
from .maps3d import Maps3DMixin, Uploads
from .versions import VersionsMixin, routed, routed_value
from .preparation import PreparationMixin, enqueue
from .dashboard import DashboardMixin
from .pending import PROPOSING, PendingMixin
from .cocreation import CoCreationMixin
from .sharing import SharingMixin
from .world import WorldMixin
from .tasks import TasksMixin, request_task
from .identities import IdentitiesMixin
from .art_direction import ArtDirectionMixin
from .restyle import RestyleMixin
from .visual_effects import VisualEffectsMixin
from .models import RulesEditionSeen, TextOnlyWait, utc_now
from .models import CampaignUniverse, Entity, PlaceKnowledge, SharedCampaign, Relation, Revelation, ReservedId, ScenarioUsage, Universe, UniverseCopy, UniverseGMGrant, UniverseMap, UniverseServiceGrant, UniverseVersion
from .repository import DomainError, PARENTS, Repository, current_version_in_session, detail
from .schemas import (DATA_SCHEMAS, PREGEN_REFS, TEXT_ONLY_EDITION, EntityCreate, EntityPatch, RelationCreate, RelationPatch, ReorderRequest, Source,
                      SLUG, SensitiveTheme, UniverseCreate, UniversePatch)


class AccessService(HouseRulesMixin, RandomTablesMixin, MapsMixin, Maps3DMixin, VersionsMixin, PreparationMixin, DashboardMixin, TasksMixin, PendingMixin,
                    IdentitiesMixin, VisualEffectsMixin, ArtDirectionMixin, RestyleMixin, MusicMixin, SharingMixin,
                    WorldMixin, CoCreationMixin):
    def __init__(self, repository: Repository, membership=None, rules=None, embeddings=None, media=None):
        if current_version(repository.engine) not in (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37):
            raise DomainError("schema_not_initialized")
        self.repository = repository
        self.membership = membership or UnavailableMembership()
        self.rules = rules or UnavailableRules()
        self.embeddings = embeddings
        from rpg_codex.core.media import UnavailableMedia
        self.media = media or UnavailableMedia()
        self._map_uploads = Uploads()  # adresses d'envoi des cartes 3D, partagées par les copies du service (REST, MCP)

    # Lecture « comme un joueur » : portée par l'instance de service (jamais d'état global ni partagé entre appels).
    _read_as_player = False

    def as_player_view(self):
        """Copie superficielle de ce service dont les lectures « full » sont servies avec la projection joueur de la campagne.

        Ne fait que RÉDUIRE les droits : identité, délégation de service et membership MJ restent vérifiés par `_context`,
        les écritures et les accès déjà « player » ne changent pas. Le service d'origine n'est pas modifié."""
        narrowed = copy(self)
        narrowed._read_as_player = True
        return narrowed

    # Provenance des écritures (UC-9) : « manual » pour le Studio et REST, « ai » pour les outils MCP d'écriture.
    _origin = "manual"
    _conversation = None

    def as_author(self, origin, conversation_id=None):
        """Copie superficielle de ce service dont les écritures portent cette provenance ; les droits ne changent pas."""
        if origin not in ("ai", "manual") or conversation_id is not None and not isinstance(conversation_id, str):
            raise DomainError("validation_error")
        author = copy(self)
        author._origin, author._conversation = origin, conversation_id
        return author

    def _author(self, session, actor):
        """Signe les écritures de cette transaction (provenance, UC-9), une fois l'écriture autorisée."""
        session.info[Repository.AUTHOR] = (actor.sub, self._origin, self._conversation)
        session.info[Repository.AUTHOR_NAME] = actor.name

    def _narrow(self, operation, mode):
        return "player" if self._read_as_player and operation == "read" and mode == "full" else mode

    @staticmethod
    def _actor(actor, operation):
        if type(actor) is not VerifiedActor:
            raise DomainError("unauthorized")
        try:
            actor.require("codex:" + operation)
        except (InvalidIdentity, AttributeError):
            raise DomainError("unauthorized") from None
        except PermissionError:
            raise DomainError("forbidden") from None

    @staticmethod
    def _campaign(campaign_ref):
        if not isinstance(campaign_ref, str) or not re.fullmatch("campaign/" + SLUG, campaign_ref):
            raise DomainError("validation_error")

    def _current(self, actor, campaign_ref=None, *, role=None):
        try:
            result = self.membership.check(actor.sub, campaign_ref)
        except Exception:
            raise DomainError("service_unavailable") from None
        if (not isinstance(result, dict) or result.get("subject") != actor.sub
                or result.get("campaign_ref") != (campaign_ref or "") or type(result.get("active")) is not bool
                or result.get("role") not in (None, "gm", "player")):
            raise DomainError("service_unavailable")
        if not result["active"] or role is not None and result["role"] != role:
            raise DomainError("forbidden")

    @staticmethod
    def _co_candidate(actor, universe_id):
        """Univers où le rôle de co-créateur est à vérifier : désigné par le claim `universes`, ou visé par un jeton limité
        à cet univers (passerelle Claude), qui ne dépend ainsi jamais de la fraîcheur du claim."""
        return actor.token_use == "user" and (universe_id in actor.co_created or universe_id == actor.universe_scope)

    def _co_role(self, actor, universe_id):
        """Rôle COURANT de l'invité (hub) : « co_creator », « contributor » (partage d'univers, lot 2 : PU-17) ou None ;
        le claim `universes` du jeton ne fait que désigner les univers à vérifier."""
        try:
            result = self.membership.co_creator(actor.sub, universe_id)
        except Exception:
            raise DomainError("service_unavailable") from None
        if (not isinstance(result, dict) or result.get("subject") != actor.sub or result.get("universe_id") != universe_id
                or type(result.get("active")) is not bool or result.get("role") not in (None, "co_creator", "contributor")):
            raise DomainError("service_unavailable")
        return result["role"] if result["active"] else None

    def _contributes(self, actor, universe_id, campaign_ref):
        """Vrai si cette écriture est celle d'un contributeur : elle devient une proposition (pending.py)."""
        if campaign_ref is not None or not self._co_candidate(actor, universe_id):
            return False
        with self.repository.transaction() as session:
            universe = self.repository._universe(session, universe_id)
            if universe.owner_sub == actor.sub or self._version_of(session, universe_id) is not None:
                return False
        return self._co_role(actor, universe_id) == "contributor"

    def _context(self, session, actor, universe_id, campaign_ref, operation):
        universe, mode = self._authorize(session, actor, universe_id, campaign_ref, operation)
        if operation == "write":
            self._author(session, actor)
        return universe, mode

    def _authorize(self, session, actor, universe_id, campaign_ref, operation, *, scope=None):
        """`scope` : opération dont le jeton doit porter le scope, quand elle diffère des droits vérifiés (monde partagé)."""
        self._actor(actor, scope or operation)
        universe = self.repository._universe(session, universe_id)
        version = self._version_of(session, universe_id)
        policy_id = universe_id
        if version is not None:
            # Une version ne se lit que pour sa campagne ; les droits restent ceux de l'univers de base.
            if campaign_ref != version.campaign_ref:
                raise DomainError("not_found")
            policy_id = version.base_id
        if actor.universe_scope is not None and (policy_id != actor.universe_scope or campaign_ref is not None):
            raise DomainError("not_found")  # jeton de la passerelle Claude limité à un univers, sans campagne
        shared = None
        if campaign_ref is not None:
            self._campaign(campaign_ref)
            if session.get(CampaignUniverse, (campaign_ref, policy_id)) is None:
                raise DomainError("not_found")
            shared = self._shared_campaign(session, campaign_ref, policy_id)
            if shared is not None:
                # Campagne d'un membre qui a reçu l'univers : les scénarios qu'il n'a pas reçus n'existent pas pour elle (PU-3).
                self._hide(session, self.repository._universe(session, policy_id), shared.linked_by)
        owner = actor.token_use == "user" and actor.sub == universe.owner_sub
        # Le créateur joueur dans une campagne (la sienne ou celle d'un membre qui a reçu l'univers) : vue joueur (PU-6).
        if owner and (shared is not None or campaign_ref is not None and actor.campaigns.get(campaign_ref) == "player"):
            owner = False
        if owner:
            if operation != "read":
                self._current(actor, campaign_ref, role="gm" if campaign_ref else None)
            return universe, self._narrow(operation, "full")
        if campaign_ref is None and self._co_candidate(actor, policy_id):
            # Co-créateur invité (UC-4) : mêmes droits que le créateur sur l'univers de base, jamais ses réglages (_owner).
            # Contributeur (PU-17) : lit tout l'univers de base ; il n'y écrit qu'en proposition (pending.py), jamais en direct.
            role = self._co_role(actor, policy_id)
            if role is None:
                raise DomainError("not_found")
            if role == "contributor" and operation != "read" and not (operation == "write" and PROPOSING.get()):
                raise DomainError("forbidden", [detail("role", "contributor_proposes",
                    "A contributor proposes changes; the creator or a co-creator validates them.")])
            if operation != "read":
                self._current(actor)
            return universe, self._narrow(operation, "full")
        if campaign_ref is None and operation == "read" and version is None and self._recipient(session, actor, universe):
            return universe, "player"  # membre qui reçoit l'univers, hors campagne : le catalogue seulement (sharing.py)
        if campaign_ref is None or actor.campaigns.get(campaign_ref) not in ("gm", "player"):
            raise DomainError("not_found")
        if actor.token_use == "service":
            grant = session.get(UniverseServiceGrant, (policy_id, actor.sub, campaign_ref))
            if grant is None or operation not in grant.operations or actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("not_found")
            if shared is not None and version is None and operation != "read":
                raise DomainError("forbidden")  # campagne d'un univers reçu : l'original ne s'écrit jamais, même délégué
            self._current(actor, campaign_ref, role="gm")
            return universe, self._narrow(operation, "full")
        grant = session.get(UniverseGMGrant, (policy_id, actor.sub))
        if actor.campaigns.get(campaign_ref) == "gm" and (grant is not None or shared is not None):
            # Dans la version de sa campagne, le MJ autorisé improvise et révèle sans toucher la base (MC-14) ; le MJ d'une
            # campagne qui a reçu l'univers le joue tel quel : jamais d'écriture dans l'original.
            if operation != "read" and version is None and (shared is not None or not grant.can_edit):
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            return universe, self._narrow(operation, "full")
        if operation != "read":
            raise DomainError("forbidden")
        return universe, "player"

    def _owner(self, session, actor, universe_id, *, write=False):
        self._actor(actor, "write" if write else "read")
        universe = self.repository._universe(session, universe_id)
        if (actor.token_use != "user" or actor.sub != universe.owner_sub or self._version_of(session, universe_id) is not None
                or actor.universe_scope is not None):  # jeton de la passerelle : jamais les réglages de l'univers
            raise DomainError("not_found")
        if write:
            self._current(actor)
            self._author(session, actor)
        return universe

    def _linker(self, session, actor, universe_id):
        """Qui peut rattacher une campagne : le créateur, ou un membre qui reçoit l'univers (PU-1). (univers, reçu ?)"""
        try:
            return self._owner(session, actor, universe_id, write=True), False
        except DomainError as error:
            if error.code != "not_found":
                raise
        self._actor(actor, "write")
        universe = self.repository._universe(session, universe_id)
        if self._version_of(session, universe_id) is not None or not self._recipient(session, actor, universe):
            raise DomainError("not_found")
        self._current(actor)
        self._author(session, actor)
        return universe, True

    def _campaign_manager(self, session, actor, universe_id, campaign_ref):
        """Le créateur, ou le MJ de la campagne qui a reçu l'univers, pour les réglages de CETTE campagne seulement.
        Renvoie le rattachement partagé de la campagne, s'il existe."""
        try:
            self._owner(session, actor, universe_id, write=True)
            return self._shared_campaign(session, campaign_ref, universe_id)
        except DomainError as error:
            if error.code != "not_found":
                raise
        shared = self._shared_campaign(session, campaign_ref, universe_id) if isinstance(campaign_ref, str) else None
        if (shared is None or actor.token_use != "user" or actor.universe_scope is not None
                or actor.campaigns.get(campaign_ref) != "gm"):
            raise DomainError("not_found")
        self._current(actor, campaign_ref, role="gm")
        self._author(session, actor)
        return shared

    @staticmethod
    def _lang(lang):
        if lang not in ("en", "fr"):
            raise DomainError("validation_error")

    @staticmethod
    def _page(values, limit, offset, lang):
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise DomainError("validation_error")
        return {"items": values[offset:offset + limit], "total": len(values), "limit": limit, "offset": offset, "lang": lang}

    @staticmethod
    def _visible_path(resource, path):
        pieces = path.split(".")
        return all(resource.field_visibility.get(".".join(pieces[:index]), "gm") == "players"
                   for index in range(1, len(pieces) + 1))

    def _revealed(self, session, universe_id, campaign_ref, resource):
        if resource.visibility != "players":
            return None
        revelations = list(session.exec(select(Revelation).where(
            Revelation.universe_id == universe_id, Revelation.campaign_ref == campaign_ref,
            Revelation.resource_id == resource.id)))
        if not any(value.scope == "presence" for value in revelations):
            return None
        return revelations

    @staticmethod
    def _covered(path, revelations):
        return any(value.scope == "all_fields" or value.scope == "field" and
                   (path == value.field_path or path.startswith(value.field_path + "."))
                   for value in revelations)

    def _fields(self, session, resource, revelations, campaign_ref):
        values = resource.model_dump()
        fields = {}
        visible_paths = set()
        for field in ("name", "body", "tags", "source_id", "target_id", "kind"):
            if field in values and self._visible_path(resource, field) and self._covered(field, revelations):
                fields[field] = deepcopy(values[field])
                visible_paths.add(field)
        if "data" in values:
            hidden = object()

            def reference_visible(resource_id):
                target = session.get(Entity, {"id": resource_id, "universe_id": resource.universe_id})
                return target is not None and self._revealed(
                    session, resource.universe_id, campaign_ref, target) is not None

            single_refs = {"scenario_id", "act_id", "scene_id", "location_id", "next_scene_id", "npc_id", "race_id", "homeland_id"}
            multiple_refs = {"npc_ids", "target_entity_ids"}

            def project(value, path):
                if not self._visible_path(resource, path):
                    return hidden
                covered = self._covered(path, revelations)
                descendants_covered = any(value.scope == "field" and value.field_path.startswith(path + ".")
                                          for value in revelations)
                container = isinstance(value, (dict, list)) and not (isinstance(value, dict) and set(value) == {"en", "fr"})
                if not covered and not (container and descendants_covered):
                    return hidden
                key = path.rsplit(".", 1)[-1]
                if key in single_refs and value is not None and not reference_visible(value):
                    return hidden
                if key in multiple_refs:
                    result = [value_id for value_id in value if reference_visible(value_id)]
                elif isinstance(value, dict) and set(value) != {"en", "fr"}:
                    # A concealed named creature must not disclose its count or base stat block.
                    if value.get("npc_id") and not reference_visible(value["npc_id"]):
                        return hidden
                    result = {}
                    for child_key, child_value in value.items():
                        projected = project(child_value, path + "." + child_key)
                        if projected is not hidden:
                            result[child_key] = projected
                    if not result:
                        return hidden
                elif isinstance(value, list):
                    result = []
                    for child_value in value:
                        projected = project(child_value, path)
                        if projected is not hidden:
                            result.append(projected)
                else:
                    result = deepcopy(value)
                if result not in (None, [], {}):
                    visible_paths.add(path)
                return result

            data = project(values["data"], "data")
            if data is not hidden:
                fields["data"] = data
        # Licensed provenance is derived from the visible content, not copied wholesale.
        sources = []
        def rule_refs(value):
            if isinstance(value, dict):
                return {(value["ref"], value["edition_id"])} if isinstance(value.get("ref"), str) and value["ref"].startswith("rules:") and isinstance(value.get("edition_id"), str) else set().union(*(rule_refs(child) for child in value.values()), set())
            if isinstance(value, list):
                return set().union(*(rule_refs(child) for child in value), set())
            return set()
        exposed_rule_refs = rule_refs(fields.get("data", {}))
        for source in values.get("sources", []):
            path = source.get("field_path")
            if path in ("data.stat_block.base", "data.rules_ref", "data.creatures") and source.get("edition_id") and (source.get("ref"), source["edition_id"]) not in exposed_rule_refs:
                continue
            if path is None and visible_paths.intersection({"name", "body", "data"}) or path in visible_paths:
                sources.append(deepcopy(source))
        if sources:
            fields["sources"] = sources
        return fields

    @staticmethod
    def _localize(value, lang):
        if isinstance(value, dict):
            if set(value) == {"en", "fr"} and all(child is None or isinstance(child, str) for child in value.values()):
                if value[lang] is not None:
                    return {"text": value[lang], "content_lang": lang}
                if lang == "fr" and value["en"] is not None:
                    return {"text": value["en"], "content_lang": "en"}
                return {"text": None, "content_lang": lang}
            # Legal text is never translated or rewritten.
            return {key: deepcopy(item) if key == "sources" else AccessService._localize(item, lang)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [AccessService._localize(item, lang) for item in value]
        return value

    def _project_entity(self, session, resource, mode, campaign_ref, lang, bilingual=False):
        if mode == "full":
            fields = {key: deepcopy(getattr(resource, key)) for key in
                      ("id", "universe_id", "type", "name", "body", "visibility", "field_visibility", "data",
                       "tags", "sources", "revision", "created_at", "updated_at")}
        else:
            revelations = self._revealed(session, resource.universe_id, campaign_ref, resource)
            if revelations is None:
                return None
            fields = {"id": resource.id, "type": resource.type, **self._fields(session, resource, revelations, campaign_ref)}
        if bilingual and mode != "full":
            raise DomainError("forbidden")
        return {**(fields if bilingual else self._localize(fields, lang)), "lang": lang}

    def _project_relation(self, session, resource, mode, campaign_ref, lang):
        if mode == "full":
            return {**resource.model_dump(), "lang": lang}
        revelations = self._revealed(session, resource.universe_id, campaign_ref, resource)
        if revelations is None:
            return None
        for target in (resource.source_id, resource.target_id):
            entity = session.get(Entity, {"id": target, "universe_id": resource.universe_id})
            if entity is None or self._revealed(session, resource.universe_id, campaign_ref, entity) is None:
                return None
        return {"id": resource.id, "type": "relation", **self._fields(session, resource, revelations, campaign_ref), "lang": lang}

    @staticmethod
    def _delete_revelation(session, value):
        reserved = session.get(ReservedId, {"id": value.id, "universe_id": value.universe_id})
        if reserved is not None:
            reserved.deleted = True
        session.delete(value)

    def create_universe(self, actor, value: UniverseCreate):
        self._actor(actor, "write")
        if actor.token_use != "user" or value.owner_sub != actor.sub:
            raise DomainError("forbidden")
        if actor.universe_scope is not None and value.id != actor.universe_scope:
            raise DomainError("forbidden")
        self._current(actor)
        self._check_editions(value.editions, value.edition_id)
        with self.repository.transaction() as session:
            self._author(session, actor)
            try:
                created = self.repository.create_universe(value).model_dump()
            except DomainError as error:
                error.details = []  # universe ids are global: never hint at another member's universe
                raise
            enqueue(session, value.id, value.id)  # stock de textes d'attente de l'univers
            request_task(session, value.id, "art_direction", value.id)  # fiche et planche de référence (DAU-9)
            return created

    @routed
    def get_universe(self, actor, universe_id, *, campaign_ref=None, lang="en", bilingual=False):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            resource, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            if bilingual and mode != 'full':
                raise DomainError('forbidden')
            values = resource.model_dump() if mode == "full" else {
                "id": resource.id, "name": resource.name, "edition_id": resource.edition_id, "rules_system": resource.rules_system,
                "editions": resource.editions or [resource.edition_id]}
            values = {**values, "creator_sub": self._creator(session, resource)}  # le créateur d'origine, crédité (PU-13)
            copy = session.get(UniverseCopy, universe_id) if mode == "full" and self._copies_ready(session) else None
            if copy is not None:
                values["copied_from"] = copy.base_id
            return {**(values if bilingual else self._localize(values, lang)), "lang": lang}

    @routed
    def studio_context(self, actor, universe_id, *, campaign_ref=None):
        self._actor(actor, 'read')
        with self.repository.transaction() as session:
            universe, mode = self._context(session, actor, universe_id, campaign_ref, 'read')
            owner = actor.token_use == 'user' and universe.owner_sub == actor.sub
            version = self._version_of(session, universe_id)
            policy_id = version.base_id if version is not None else universe_id
            grant = session.get(UniverseGMGrant, (policy_id, actor.sub)) if actor.token_use == 'user' else None
            invited = mode == 'full' and campaign_ref is None and not owner and self._co_candidate(actor, policy_id)
            contributor = invited and self._co_role(actor, policy_id) == 'contributor'
            co_creator = invited and not contributor
            can_edit = mode == 'full' and (owner or co_creator or grant is not None and (grant.can_edit or version is not None))
            return {'can_edit': can_edit, 'can_reveal': can_edit and campaign_ref is not None
                    and actor.campaigns.get(campaign_ref) == 'gm', 'owner': owner, 'co_creator': co_creator,
                    'contributor': contributor, 'can_propose': contributor, 'sub': actor.sub,
                    'live': mode == 'full' and campaign_ref is None and version is None and actor.token_use == 'user',
                    'full_view': mode == 'full',
                    'campaign_version': version is not None, 'creator_sub': self._creator(session, universe)}

    @routed
    def rules_options(self, actor, universe_id, type, *, campaign_ref=None, q='', lang='en'):
        self._actor(actor, 'read')
        self._lang(lang)
        with self.repository.transaction() as session:
            universe, mode = self._context(session, actor, universe_id, campaign_ref, 'read')
            if mode != 'full':
                raise DomainError('forbidden')
            return self.rules.options(universe.edition_id, type, q=q, lang=lang)

    @routed
    def preview_player(self, actor, universe_id, *, campaign_ref, lang='en'):
        self._actor(actor, 'read')
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, 'read')
            if mode != 'full' or actor.campaigns.get(campaign_ref) != 'gm':
                raise DomainError('forbidden')
            self._current(actor, campaign_ref, role='gm')
            entities = [value for row in session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id))
                        if (value := self._project_entity(session, row, 'player', campaign_ref, lang)) is not None]
            relations = [value for row in session.exec(select(Relation).where(Relation.universe_id == universe_id).order_by(Relation.id))
                         if (value := self._project_relation(session, row, 'player', campaign_ref, lang)) is not None]
            return {'entities': entities, 'relations': relations, 'lang': lang}

    def list_universes(self, actor, *, campaign_ref=None, lang="en", limit=50, offset=0):
        self._actor(actor, "read")
        self._actor(actor, "read")
        self._lang(lang)
        values = []
        with self.repository.transaction() as session:
            for universe in session.exec(select(Universe).order_by(Universe.id)):
                if self._version_of(session, universe.id) is not None:
                    continue  # versions de campagne : servies via la base, jamais listées
                try:
                    _, mode = self._context(session, actor, universe.id, campaign_ref, "read")
                except DomainError as error:
                    # Hub injoignable pour un univers co-créé : on l'omet, la liste des autres univers reste servie.
                    if error.code in ("not_found", "forbidden") or error.code == "service_unavailable" \
                            and universe.owner_sub != actor.sub and self._co_candidate(actor, universe.id):
                        continue
                    raise
                fields = universe.model_dump() if mode == "full" else {
                    "id": universe.id, "name": universe.name, "edition_id": universe.edition_id, "rules_system": universe.rules_system,
                    "editions": universe.editions or [universe.edition_id]}
                if mode != "full" and campaign_ref is None and self._recipient(session, actor, universe):
                    # Univers reçu (PU-1) : son créateur reste crédité (PU-13).
                    fields.update(description=universe.description, owner_sub=universe.owner_sub, shared=True)
                values.append({**self._localize(fields, lang), "lang": lang})
        return self._page(values, limit, offset, lang)

    @staticmethod
    def _with_pending(result, pending):
        """Écriture directe : le résultat ; mise en attente (avant / après, UC-8) : l'élément inchangé et la proposition."""
        return result if pending is None else {**(result or {}), "pending_change": pending}

    def my_universes(self, actor, *, lang="en"):
        """Univers où l'utilisateur crée : les siens et ceux dont il est co-créateur (rôle courant), sans campagne."""
        self._actor(actor, "read")
        self._lang(lang)
        if actor.token_use != "user":
            raise DomainError("forbidden")
        values = []
        with self.repository.transaction() as session:
            for universe in session.exec(select(Universe).order_by(Universe.id)):
                if universe.owner_sub != actor.sub and not self._co_candidate(actor, universe.id):
                    continue
                try:
                    _, mode = self._context(session, actor, universe.id, None, "read")
                except DomainError as error:
                    # Hub injoignable pour un univers co-créé : on l'omet, les univers du membre restent listés.
                    if error.code in ("not_found", "forbidden") or error.code == "service_unavailable" \
                            and universe.owner_sub != actor.sub:
                        continue
                    raise
                if mode != "full" or self._version_of(session, universe.id) is not None:
                    continue
                role = "creator" if universe.owner_sub == actor.sub else self._co_role(actor, universe.id)
                values.append({**self._localize({"id": universe.id, "name": universe.name, "description": universe.description,
                                                 "edition_id": universe.edition_id, "revision": universe.revision}, lang),
                               "role": role, "lang": lang})
        return {"items": values, "total": len(values), "lang": lang}

    @routed
    def update_universe(self, actor, universe_id, patch: UniversePatch, *, campaign_ref=None):
        self._actor(actor, "write")

        def apply():
            with self.repository.transaction() as session:
                universe, _ = self._context(session, actor, universe_id, campaign_ref, "write")
                self._check_editions(patch.editions, patch.edition_id or universe.edition_id)
                updated = self.repository.update_universe(universe_id, patch).model_dump()
                self._prepare_after_universe(session, universe_id)
                return updated
        return self._with_pending(*self._guard(actor, "universe", universe_id, universe_id, campaign_ref, "update", apply,
                                               patch.model_dump(exclude_unset=True, exclude={"expected_revision"})))

    def _check_editions(self, editions, edition_id):
        """Les autres systèmes compatibles (SR-6) sont des éditions de rpg-rules ; l'édition de l'univers garde la règle
        actuelle (une édition absente des règles se joue en fiche texte)."""
        others = [value for value in editions or () if value not in (edition_id, TEXT_ONLY_EDITION)]
        if not others:
            return
        known = {value["id"] for value in self.rules.editions("en")["items"] if not value.get("text_only")}
        unknown = [value for value in others if value not in known]
        if unknown:
            raise DomainError("validation_error", [detail("editions", "unknown_edition", "These editions are not available "
                "in rpg-rules: " + ", ".join(unknown) + "; pick them among list_rule_editions.")])

    def rule_editions(self, actor, *, lang="en"):
        """Éditions de règles proposées à la création d'un univers ; `text_only` marque l'édition « texte seul » (UC-22)."""
        self._actor(actor, "read")
        self._lang(lang)
        return {"items": [{**value, "text_only": value.get("text_only") is True or value["id"] == TEXT_ONLY_EDITION}
                          for value in self.rules.editions(lang)["items"]], "text_only_edition": TEXT_ONLY_EDITION, "lang": lang}

    @routed
    def attach_rules_system(self, actor, universe_id, edition_id, expected_revision, *, campaign_ref=None):
        """Rattache un système ajouté depuis à un univers en texte seul (UC-24) ; rend les PNJ et objets à relier.

        L'écriture est celle de `update_universe` : journalisée pour l'annulation, et en attente du créateur si l'univers a
        été corrigé à la main (avant / après, lot 5)."""
        self._actor(actor, "write")
        if not isinstance(edition_id, str) or edition_id == TEXT_ONLY_EDITION:
            raise DomainError("validation_error", [detail("edition_id", "text_only_target", "Choose an edition with "
                "rules (see list_rule_editions); text-only is the edition being left.")])
        with self.repository.transaction() as session:
            universe, _ = self._context(session, actor, universe_id, campaign_ref, "write")
            if universe.edition_id != TEXT_ONLY_EDITION:
                raise DomainError("conflict", [detail("edition_id", "not_text_only", "This universe already uses a rules "
                    "edition; late attachment only applies to a text-only universe.")])
            declared = universe.rules_system
        known = {value["id"]: value for value in self.rules.editions("en")["items"]}  # rules unreachable: service_unavailable
        if edition_id not in known or known[edition_id].get("text_only"):
            raise DomainError("validation_error", [detail("edition_id", "unknown_edition", "This edition is not "
                "available in rpg-rules; pick one returned by list_rule_editions.")])
        result = self.update_universe(actor, universe_id, UniversePatch(expected_revision=expected_revision,
                                                                        edition_id=edition_id), campaign_ref=campaign_ref)
        pending = result.pop("pending_change", None)
        with self.repository.transaction() as session:
            to_link = [{"id": row.id, "type": row.type, "name": row.name} for row in session.exec(
                select(Entity).where(Entity.universe_id == universe_id, Entity.type.in_(("npc", "item"))).order_by(Entity.id))
                if not (row.data.get("stat_block") or row.data.get("rules_ref"))]
        value = {"universe": result, "previous_rules_system": declared, "to_link": to_link}
        return value if pending is None else {**value, "pending_change": pending}

    def attach_arrived_rules(self):
        """Rattache chaque univers en texte seul à son système dès que rpg-rules en publie le module (SR-9, UC-24).

        Seules comptent les éditions apparues après que l'univers est passé en texte seul : une édition déjà là (vue au
        premier passage, ou avant que le créateur revienne au texte seul) ne le rattache jamais. Le système nommé par le
        créateur (`rules_system`) doit désigner une seule de ces éditions, par le nom ou l'identifiant de l'édition ou de
        son système, à l'identique (casse, accents, espaces et ponctuation ignorés, 4 lettres ou chiffres au moins).
        Sinon rien ne change : le créateur choisit avec attach_rules_system. Écriture du service, hors journal
        d'annulation. Le hub garde l'édition des campagnes déjà créées (SR-7) ; une campagne sans version d'univers lit
        toutefois la base, donc ses liens de règles. Rend les univers rattachés."""
        names = {}
        for lang in ("en", "fr"):
            systems = self.rules.systems(lang)
            for edition in self.rules.editions(lang)["items"]:
                if not edition.get("text_only") and edition["id"] != TEXT_ONLY_EDITION:
                    names.setdefault(edition["id"], set()).update(
                        (edition["id"], edition["name"], edition.get("system_id"), systems.get(edition.get("system_id"))))
        with self.repository.transaction() as session:
            seen = {row.edition_id: row.first_seen_at for row in session.exec(select(RulesEditionSeen))}
            first = utc_now() if seen else EARLIEST  # premier passage : tout ce qui existe était déjà là
            for edition_id in sorted(set(names) - set(seen)):
                session.add(RulesEditionSeen(edition_id=edition_id, first_seen_at=first))
                seen[edition_id] = first
            waiting = [(row.id, row.revision, row.rules_system, wait.since) for row, wait in session.exec(
                select(Universe, TextOnlyWait).join(TextOnlyWait, TextOnlyWait.universe_id == Universe.id).where(
                    Universe.edition_id == TEXT_ONLY_EDITION).order_by(Universe.id))]
        attached = []
        for universe_id, revision, declared, since in waiting:
            matches = [edition_id for edition_id, known in sorted(names.items()) if _utc(seen[edition_id]) > _utc(since)
                       and any(_designates(declared, name) for name in known if name)]
            if len(matches) != 1:
                continue
            try:
                with self.repository.transaction() as session:
                    self.repository.update_universe(universe_id, UniversePatch(expected_revision=revision, edition_id=matches[0]))
                    self._prepare_after_universe(session, universe_id)
            except Exception as error:  # modifié entre-temps ou base occupée : nouvel essai au prochain passage
                LOGGER.warning("Rules attachment deferred", extra={"code": getattr(error, "code", type(error).__name__)})
                continue
            LOGGER.info("Rules system attached")
            attached.append({"universe_id": universe_id, "edition_id": matches[0], "previous_rules_system": declared})
        return attached

    @staticmethod
    def _rules_bindings(entity_type, data):
        if entity_type == "npc" and data.get("stat_block"):
            return [(data["stat_block"]["base"], "data.stat_block.base")]
        if entity_type == "item" and data.get("rules_ref"):
            return [(data["rules_ref"], "data.rules_ref")]
        if entity_type == "encounter":
            return [(entry["rules_ref"], "data.creatures") for entry in data.get("creatures", [])]
        return []

    @staticmethod
    def _rules_signature(entity_type, data):
        key = {"npc": "stat_block", "item": "rules_ref", "encounter": "creatures"}.get(entity_type)
        return deepcopy(data.get(key)) if key else None

    def _check_pregens(self, session, value, current):
        """Options de personnage des prêts-à-jouer confirmées par rpg-rules dans l'édition de l'univers (seulement les nouvelles)."""
        pregens = lambda entity: entity.data.get("pregens", []) if entity is not None and entity.type == "scenario" else []  # noqa: E731
        known = {pregen.get(key) for pregen in pregens(current) for key in PREGEN_REFS}
        wanted = sorted({pregen[key] for pregen in pregens(value) for key in PREGEN_REFS if pregen.get(key)} - known)
        if wanted:
            edition_id = self.repository._universe(session, value.universe_id).edition_id
            for ref in wanted:
                self.rules.check_ref(edition_id, ref)

    def _prepare_rules(self, session, value, current=None):
        self._check_pregens(session, value, current)
        bindings = self._rules_bindings(value.type, value.data)
        old_bindings = self._rules_bindings(current.type, current.data) if current is not None else []
        if not bindings and not old_bindings:
            return value
        universe = self.repository._universe(session, value.universe_id)
        if any(reference["edition_id"] != universe.edition_id for reference, _ in bindings):
            raise DomainError("validation_error")
        changed = current is None or self._rules_signature(value.type, value.data) != self._rules_signature(current.type, current.data)
        bound_refs = {reference["ref"] for reference, _ in bindings + old_bindings}
        managed_paths = {"data.stat_block.base", "data.rules_ref", "data.creatures"}
        sources = [source.model_dump() for source in value.sources if source.field_path not in managed_paths]
        if not changed:
            sources.extend(deepcopy(source) for source in current.sources
                           if source.get("ref") in bound_refs and source.get("field_path") in managed_paths)
        else:
            unique = {(reference["ref"], reference["edition_id"], path): reference for reference, path in bindings}
            for (_, _, path), reference in sorted(unique.items()):
                loaded = self.rules.load(reference)
                if value.type == "npc":
                    for lang in ("en", "fr"):
                        apply_overrides(loaded, value.data["stat_block"].get("overrides", {}), lang=lang)
                sources.extend({**source, "field_path": path} for source in loaded["sources"])
        return EntityCreate.model_validate({**value.model_dump(), "sources": sources})

    def _resolve_rules(self, projection, entity_type, lang):
        data = projection.get("data", {})
        if entity_type == "npc":
            stat_block = data.get("stat_block")
            if not isinstance(stat_block, dict):
                return projection
            reference = stat_block.get("base")
            overrides = stat_block.get("overrides", {})
        elif entity_type == "item":
            reference, overrides = data.get("rules_ref"), None
        else:
            return projection
        if not isinstance(reference, dict) or set(reference) != {"ref", "edition_id"}:
            return projection
        loaded = self.rules.load(reference)
        if entity_type == "npc":
            resolved = apply_overrides(loaded, overrides, lang=lang)
        else:
            source_lang = lang if loaded["entities"][lang].get("localized") is not None else "en"
            entity = loaded["entities"][source_lang]
            resolved = {"ref": reference["ref"], "edition_id": reference["edition_id"],
                        "data": deepcopy(entity["data"]), "localized": deepcopy(entity.get("localized")),
                        "content_lang": source_lang, "sources": [deepcopy(source) for source in loaded["sources"] if source["lang"] == source_lang]}
        return {**projection, "resolved_rules": resolved}

    @routed_value
    def create_entity(self, actor, value: EntityCreate, *, campaign_ref=None):
        self._actor(actor, "write")
        if self._contributes(actor, value.universe_id, campaign_ref):  # proposition d'un contributeur (PU-17)
            return self._with_pending(*self._guard(actor, "entity", value.universe_id, value.id, campaign_ref, "create",
                lambda: self._create_entity(actor, value, campaign_ref), value.model_dump(mode="json")))
        return self._create_entity(actor, value, campaign_ref)

    def _create_entity(self, actor, value, campaign_ref):
        with self.repository.transaction() as session:
            self._context(session, actor, value.universe_id, campaign_ref, "write")
            if value.type == "scenario":
                value = EntityCreate.model_validate({**value.model_dump(), "data": self._scenario_themes(value.data, {})})
            value = self._prepare_rules(session, EntityCreate.model_validate(value.model_dump()))
            created =self.repository.create_entity(value)
            self._prepare_after_entity(session, created)  # préparation automatique à l'enregistrement (PS-1, PS-3)
            self._tasks_after_create(session, created)  # liste de tâches de l'univers (UC-18)
            return created.model_dump()

    @routed
    def update_entity(self, actor, universe_id, entity_id, patch: EntityPatch, *, campaign_ref=None):
        self._actor(actor, "write")
        return self._with_pending(*self._guard(actor, "entity", universe_id, entity_id, campaign_ref, "update",
            lambda: self._update_entity(actor, universe_id, entity_id, patch, campaign_ref),
            patch.model_dump(exclude_unset=True, exclude={"expected_revision"})))

    def _update_entity(self, actor, universe_id, entity_id, patch, campaign_ref):
        with self.repository.transaction() as session:
            self._context(session, actor, universe_id, campaign_ref, "write")
            current = self.repository._resource(session, Entity, universe_id, entity_id)
            original = {key: getattr(current, key) for key in EntityCreate.model_fields}
            changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
            if current.type == "scenario" and changes.get("data") is not None:
                changes["data"] = self._scenario_themes(changes["data"], current.data or {})
                patch = EntityPatch.model_validate({**patch.model_dump(exclude_unset=True), "data": changes["data"]})
            prepared = self._prepare_rules(session, EntityCreate.model_validate({**original, **changes}), current)
            if self._rules_bindings(current.type, current.data) or self._rules_bindings(prepared.type, prepared.data):
                patch = EntityPatch.model_validate({**patch.model_dump(exclude_unset=True), "sources": [source.model_dump() for source in prepared.sources]})
            updated = self.repository.update_entity(universe_id, entity_id, patch)
            self._prepare_after_entity(session, updated)
            return updated.model_dump()

    def _scenario_themes(self, data, stored):
        """Thèmes sensibles d'un scénario (GF-5). `data` étant remplacé en entier, une proposition de la préparation
        omise est reprise telle quelle. L'IA n'écrit jamais ni la proposition ni la déclaration du créateur : elle peut
        renvoyer la déclaration inchangée ou l'omettre (elle est reprise), jamais la modifier."""
        def declared(value):
            return None if value is None else [SensitiveTheme.model_validate(item).model_dump() for item in value]
        data = dict(data)
        if self._origin == "ai":
            if data.get("sensitive_themes") is not None and \
                    declared(data["sensitive_themes"]) != declared(stored.get("sensitive_themes")):
                raise DomainError("validation_error", [detail("data.sensitive_themes", "creator_only",
                    "Sensitive themes are declared by the creator in the Studio, never by the AI. Send them back "
                    "unchanged or omit them.")])
            data.pop("proposed_sensitive_themes", None)
            data.pop("sensitive_themes", None)
            kept = ("sensitive_themes", "proposed_sensitive_themes")
        else:
            kept = () if "proposed_sensitive_themes" in data else ("proposed_sensitive_themes",)
        return {**data, **{key: stored[key] for key in kept if stored.get(key) is not None}}

    @routed
    def delete_entity(self, actor, universe_id, entity_id, expected_revision, *, campaign_ref=None):
        self._actor(actor, "write")
        return self._with_pending(*self._guard(actor, "entity", universe_id, entity_id, campaign_ref, "delete",
            lambda: self._delete_entity(actor, universe_id, entity_id, expected_revision, campaign_ref)))

    def _delete_entity(self, actor, universe_id, entity_id, expected_revision, campaign_ref):
        with self.repository.transaction() as session:
            self._context(session, actor, universe_id, campaign_ref, "write")
            resource = self.repository._resource(session, Entity, universe_id, entity_id)
            linked = session.exec(select(Relation).where(Relation.universe_id == universe_id).where(
                (Relation.source_id == entity_id) | (Relation.target_id == entity_id)).order_by(Relation.id)).first()
            # Only a member (creator or GM allowed to edit, who reads everything) learns which element blocks the delete.
            named = actor.token_use == "user"
            if linked:
                raise DomainError("conflict", [detail("entity_id", "still_linked", (f"{linked.id} still links" if named
                    else "A relation still links") + " this element. Delete that relation first.")])
            for revelation in session.exec(select(Revelation).where(
                    Revelation.universe_id == universe_id, Revelation.resource_id == resource.id)):
                self._delete_revelation(session, revelation)
            try:
                self.repository.delete_entity(universe_id, entity_id, expected_revision)
            except DomainError as error:
                if not named:
                    error.details = [value for value in error.details if value["issue"] != "still_referenced"]
                raise
            self._forget_entity(session, universe_id, resource)
            self._forget_tasks(session, universe_id, entity_id)
            if resource.type == "scenario" and self._sharing_ready(session):
                self._forget_shares(session, universe_id, entity_id)

    @routed
    def get_entity(self, actor, universe_id, entity_id, *, campaign_ref=None, lang="en", bilingual=False, resolve_rules=False):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            resource = self.repository._resource(session, Entity, universe_id, entity_id)
            projection = self._project_entity(session, resource, mode, campaign_ref, lang, bilingual)
            if projection is None:
                raise DomainError("not_found")
            return self._resolve_rules(projection, resource.type, lang) if resolve_rules else projection

    @routed
    def list_entities(self, actor, universe_id, *, campaign_ref=None, lang="en", types=None, tags=None, limit=50, offset=0,
                      improvised=None):
        """`improvised` (vue MJ complète) : seulement les entités marquées « improvisé en partie », ou seulement les autres."""
        self._actor(actor, "read")
        self._lang(lang)
        if types is not None and (not isinstance(types, list) or any(value not in DATA_SCHEMAS for value in types)):
            raise DomainError("validation_error")
        if tags is not None and (not isinstance(tags, list) or any(not isinstance(value, str) for value in tags)):
            raise DomainError("validation_error")
        if improvised is not None and type(improvised) is not bool:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            universe, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            if improvised is not None and mode != "full":
                raise DomainError("forbidden")  # la marque d'improvisation est une information MJ
            if mode != "full" and campaign_ref is None and self._recipient(session, actor, universe):
                # Univers reçu, hors campagne : les scénarios partagés à part avec le membre, pour choisir sa partie (PU-3).
                catalog = self._catalog_scenarios(session, actor, universe, lang) if not types or "scenario" in types else []
                return self._page(catalog if not tags else [], limit, offset, lang)
            marked = self._improvised_ids(session, universe_id) if improvised is not None else set()
            values = []
            for resource in session.exec(select(Entity).where(Entity.universe_id == universe_id).order_by(Entity.id)):
                if types and resource.type not in types:
                    continue
                if improvised is not None and (resource.id in marked) != improvised:
                    continue
                projection = self._project_entity(session, resource, mode, campaign_ref, lang)
                if projection is not None and (not tags or all(tag in projection.get("tags", []) for tag in tags)):
                    values.append(projection)
            return self._page(values, limit, offset, lang)

    @routed_value
    def create_relation(self, actor, value: RelationCreate, *, campaign_ref=None):
        self._actor(actor, "write")

        def apply():
            with self.repository.transaction() as session:
                self._context(session, actor, value.universe_id, campaign_ref, "write")
                return self.repository.create_relation(value).model_dump()
        if self._contributes(actor, value.universe_id, campaign_ref):  # proposition d'un contributeur (PU-17)
            return self._with_pending(*self._guard(actor, "relation", value.universe_id, value.id, campaign_ref, "create",
                                                   apply, value.model_dump(mode="json")))
        return apply()

    @routed
    def update_relation(self, actor, universe_id, relation_id, patch: RelationPatch, *, campaign_ref=None):
        self._actor(actor, "write")

        def apply():
            with self.repository.transaction() as session:
                self._context(session, actor, universe_id, campaign_ref, "write")
                return self.repository.update_relation(universe_id, relation_id, patch).model_dump()
        return self._with_pending(*self._guard(actor, "relation", universe_id, relation_id, campaign_ref, "update", apply,
                                               patch.model_dump(exclude_unset=True, exclude={"expected_revision"})))

    @routed
    def delete_relation(self, actor, universe_id, relation_id, expected_revision, *, campaign_ref=None):
        self._actor(actor, "write")

        def apply():
            with self.repository.transaction() as session:
                self._context(session, actor, universe_id, campaign_ref, "write")
                self.repository._resource(session, Relation, universe_id, relation_id)
                for revelation in session.exec(select(Revelation).where(
                        Revelation.universe_id == universe_id, Revelation.resource_id == relation_id)):
                    self._delete_revelation(session, revelation)
                self.repository.delete_relation(universe_id, relation_id, expected_revision)
        return self._with_pending(*self._guard(actor, "relation", universe_id, relation_id, campaign_ref, "delete", apply))

    @routed
    def get_relation(self, actor, universe_id, relation_id, *, campaign_ref=None, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            resource = self.repository._resource(session, Relation, universe_id, relation_id)
            projection = self._project_relation(session, resource, mode, campaign_ref, lang)
            if projection is None:
                raise DomainError("not_found")
            return projection

    @routed
    def list_relations(self, actor, universe_id, *, campaign_ref=None, lang="en", limit=50, offset=0,
                       source_id=None, target_id=None, kind=None):
        self._actor(actor, "read")
        self._lang(lang)
        from pydantic import TypeAdapter, ValidationError
        from .schemas import LocalId, RelationKind
        try:
            for value in (source_id, target_id):
                if value is not None:
                    TypeAdapter(LocalId).validate_python(value, strict=True)
            if kind is not None:
                TypeAdapter(RelationKind).validate_python(kind, strict=True)
        except ValidationError:
            raise DomainError('validation_error') from None
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            values = [projection for resource in session.exec(select(Relation).where(
                Relation.universe_id == universe_id).order_by(Relation.id))
                if (projection := self._project_relation(session, resource, mode, campaign_ref, lang)) is not None]
            values = [value for value in values if all(expected is None or value.get(field) == expected
                for field, expected in (('source_id', source_id), ('target_id', target_id), ('kind', kind)))]
            return self._page(values, limit, offset, lang)

    def grant_gm(self, actor, universe_id, user_sub, *, can_edit=False):
        self._actor(actor, "write")
        if not isinstance(user_sub, str) or not re.fullmatch("user/" + SLUG, user_sub) or type(can_edit) is not bool:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            value = session.get(UniverseGMGrant, (universe_id, user_sub))
            if value is None:
                value = UniverseGMGrant(universe_id=universe_id, user_sub=user_sub, can_edit=can_edit)
            value.can_edit = can_edit
            session.add(value)
            return value.model_dump()

    def revoke_gm(self, actor, universe_id, user_sub):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            value = session.get(UniverseGMGrant, (universe_id, user_sub))
            if value is None:
                raise DomainError("not_found")
            session.delete(value)

    def list_gm_grants(self, actor, universe_id, *, limit=50, offset=0, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            values = [value.model_dump() for value in session.exec(select(UniverseGMGrant).where(
                UniverseGMGrant.universe_id == universe_id).order_by(UniverseGMGrant.user_sub))]
            return self._page(values, limit, offset, lang)

    def link_campaign(self, actor, universe_id, campaign_ref, *, version_from=None):
        """Rattache la campagne à l'univers (idempotent).

        `version_from` donne à la campagne **sa version** de l'univers (MC-12, MC-13) : `"base"` la copie depuis
        l'univers de base, `"campaign/…"` depuis la version d'une campagne précédente du même univers dont l'acteur est
        MJ (mêmes joueurs ; une campagne sans version, rattachée ou non, lisait la base : on copie alors la base). Le hub l'envoie
        à chaque préparation ; une version existante est gardée telle quelle. Sans lui, la campagne lit la base en
        direct jusqu'à ce qu'une version lui soit donnée."""
        self._actor(actor, "write")
        self._campaign(campaign_ref)
        source_campaign_ref = None if version_from in (None, "base") else self._source_campaign(version_from)
        if source_campaign_ref == campaign_ref:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            universe, received = self._linker(session, actor, universe_id)
            if actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            if source_campaign_ref is not None:
                if actor.campaigns.get(source_campaign_ref) != "gm":
                    raise DomainError("forbidden")
                self._current(actor, source_campaign_ref, role="gm")
            value = session.get(CampaignUniverse, (campaign_ref, universe_id))
            if received:
                # Univers reçu (PU-3) : la campagne a toujours sa version, copiée de la base sans les scénarios qu'il ne
                # reçoit pas aujourd'hui (jamais d'une autre version, qui garderait un scénario retiré depuis).
                shared = self._shared_campaign(session, campaign_ref, universe_id)
                if value is not None and (shared is None or shared.linked_by != actor.sub) or source_campaign_ref is not None:
                    raise DomainError("forbidden")
                if shared is None:
                    session.add(SharedCampaign(campaign_ref=campaign_ref, universe_id=universe_id, linked_by=actor.sub))
                self._hide(session, universe, actor.sub)
                version_from = version_from or "base"
            elif self._shared_campaign(session, campaign_ref, universe_id) is not None:
                raise DomainError("forbidden")
            if value is None:
                value = CampaignUniverse(campaign_ref=campaign_ref, universe_id=universe_id)
                session.add(value)
                session.flush()
            if version_from is not None:
                if current_version_in_session(session) < 9:
                    raise DomainError("schema_not_initialized")
                self._create_version(session, actor, universe, campaign_ref, source_campaign_ref)
            self._pin_maps(session, campaign_ref, universe_id)  # début de séance : les cartes reçues depuis prennent effet (DC-17)
            return value.model_dump()

    def unlink_campaign(self, actor, universe_id, campaign_ref):
        self._actor(actor, "write")
        self._campaign(campaign_ref)
        with self.repository.transaction() as session:
            shared = self._campaign_manager(session, actor, universe_id, campaign_ref)
            value = session.get(CampaignUniverse, (campaign_ref, universe_id))
            if value is None:
                raise DomainError("not_found")
            if actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            if shared is not None:
                session.delete(shared)
            self._forget_map_pins(session, campaign_ref, universe_id)
            self._leave_world(session, universe_id, campaign_ref)  # monde partagé, lot 3 : ses propositions partent avec elle
            for revelation in session.exec(select(Revelation).where(
                    Revelation.universe_id == universe_id, Revelation.campaign_ref == campaign_ref)):
                self._delete_revelation(session, revelation)
            if current_version_in_session(session) >= 23:  # lieux entendus ou visités (Carte du monde, lot 0)
                for row in session.exec(select(PlaceKnowledge).where(
                        PlaceKnowledge.universe_id == universe_id, PlaceKnowledge.campaign_ref == campaign_ref)):
                    session.delete(row)
            for grant in session.exec(select(UniverseServiceGrant).where(
                    UniverseServiceGrant.universe_id == universe_id, UniverseServiceGrant.campaign_ref == campaign_ref)):
                self.repository._reserved(session, universe_id, grant.id).deleted = True
                session.delete(grant)
            session.flush()
            # La version de la campagne part avec le rattachement : un nouveau rattachement repart à neuf.
            if current_version_in_session(session) >= 9:
                version = session.exec(select(UniverseVersion).where(
                    UniverseVersion.base_id == universe_id, UniverseVersion.campaign_ref == campaign_ref)).first()
                if version is not None:
                    self._delete_version(session, version)
            if current_version_in_session(session) >= 11:
                # Le suivi d'usage appartient à la campagne ; les marques « improvisé » restent sur les entités de l'univers.
                for usage in session.exec(select(ScenarioUsage).where(
                        ScenarioUsage.universe_id == universe_id, ScenarioUsage.campaign_ref == campaign_ref)):
                    session.delete(usage)
            session.delete(value)

    def list_campaigns(self, actor, universe_id, *, limit=50, offset=0, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            values = [value.model_dump() for value in session.exec(select(CampaignUniverse).where(
                CampaignUniverse.universe_id == universe_id).order_by(CampaignUniverse.campaign_ref))]
            return self._page(values, limit, offset, lang)

    def grant_service(self, actor, universe_id, service_sub, campaign_ref, operations):
        self._actor(actor, "write")
        self._campaign(campaign_ref)
        if (service_sub not in {"service/" + value for value in SERVICE_NAMES}
                or not isinstance(operations, list) or not operations
                or any(not isinstance(value, str) or value not in ("read", "write", "reveal") for value in operations)
                or len(set(operations)) != len(operations)):
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._campaign_manager(session, actor, universe_id, campaign_ref)
            if session.get(CampaignUniverse, (campaign_ref, universe_id)) is None:
                raise DomainError("not_found")
            if actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            value = session.get(UniverseServiceGrant, (universe_id, service_sub, campaign_ref))
            if value is None:
                value = UniverseServiceGrant(universe_id=universe_id, service_sub=service_sub,
                                             campaign_ref=campaign_ref, operations=operations)
                self.repository._reserve(session, universe_id, value.id)
            value.operations = sorted(operations)
            session.add(value)
            return value.model_dump()

    def revoke_service(self, actor, universe_id, service_sub, campaign_ref):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._campaign_manager(session, actor, universe_id, campaign_ref)
            value = session.get(UniverseServiceGrant, (universe_id, service_sub, campaign_ref))
            if value is None:
                raise DomainError("not_found")
            self.repository._reserved(session, universe_id, value.id).deleted = True
            session.delete(value)

    def list_service_grants(self, actor, universe_id, *, limit=50, offset=0, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            values = [value.model_dump() for value in session.exec(select(UniverseServiceGrant).where(
                UniverseServiceGrant.universe_id == universe_id).order_by(UniverseServiceGrant.service_sub,
                                                                        UniverseServiceGrant.campaign_ref))]
            return self._page(values, limit, offset, lang)

    def revoke_service_id(self, actor, universe_id, grant_id):
        """HTTP identifiers resolve inside the write policy, without requiring read scope."""
        self._actor(actor, 'write')
        if not isinstance(grant_id, str) or not re.fullmatch('service-grant/' + SLUG, grant_id):
            raise DomainError('validation_error')
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            value = session.exec(select(UniverseServiceGrant).where(
                UniverseServiceGrant.universe_id == universe_id, UniverseServiceGrant.id == grant_id)).first()
            if value is None:
                raise DomainError('not_found')
            self.revoke_service(actor, universe_id, value.service_sub, value.campaign_ref)

    @routed
    def reveal(self, actor, universe_id, resource_id, campaign_ref, *, scope, field_path=None, _restoring_history=False):
        self._actor(actor, "reveal")
        self._campaign(campaign_ref)
        if scope not in ("presence", "all_fields", "field") or (scope == "field") != (isinstance(field_path, str) and bool(field_path)):
            raise DomainError("validation_error")
        if scope != "field" and field_path is not None:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "reveal")
            if actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            model = Relation if resource_id.startswith("relation/") else Entity
            resource = self.repository._resource(session, model, universe_id, resource_id)
            if not _restoring_history:
                if resource.visibility != "players" or scope == "field" and not self._visible_path(resource, field_path):
                    raise DomainError("validation_error")
            elif scope == "field":
                from .schemas import schema_paths
                allowed = {"name", "body", "tags", "sources", "data"} | schema_paths(DATA_SCHEMAS[resource.type], "data") if isinstance(resource, Entity) else {"source_id", "target_id", "kind"}
                if field_path not in allowed:
                    raise DomainError("validation_error")
            for revelation_scope, path in ({("presence", ""), (scope, field_path or "")}):
                value = session.exec(select(Revelation).where(
                    Revelation.universe_id == universe_id, Revelation.campaign_ref == campaign_ref,
                    Revelation.resource_id == resource_id, Revelation.scope == revelation_scope,
                    Revelation.field_path == path)).first()
                if value is None:
                    value = Revelation(id="revelation/" + str(uuid4()), universe_id=universe_id,
                                       campaign_ref=campaign_ref, resource_id=resource_id, scope=revelation_scope,
                                       field_path=path, revealed_by=actor.sub)
                    self.repository._reserve(session, universe_id, value.id)
                    session.add(value)
                if revelation_scope == scope:
                    result = value
            return {**result.model_dump(), "field_path": result.field_path or None}

    @routed
    def revoke_revelation(self, actor, universe_id, revelation_id, *, campaign_ref):
        self._actor(actor, "reveal")
        with self.repository.transaction() as session:
            self._context(session, actor, universe_id, campaign_ref, "reveal")
            if actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            resource = session.get(Revelation, revelation_id)
            if resource is None or resource.universe_id != universe_id or resource.campaign_ref != campaign_ref:
                raise DomainError("not_found")
            if resource.scope == "presence":
                for value in session.exec(select(Revelation).where(
                    Revelation.universe_id == universe_id, Revelation.campaign_ref == campaign_ref,
                    Revelation.resource_id == resource.resource_id)):
                    self._delete_revelation(session, value)
            else:
                self._delete_revelation(session, resource)

    @routed
    def list_revelations(self, actor, universe_id, *, campaign_ref, limit=50, offset=0, lang="en"):
        self._actor(actor, "read")
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            if mode != "full" or actor.campaigns.get(campaign_ref) != "gm":
                raise DomainError("forbidden")
            self._current(actor, campaign_ref, role="gm")
            values = [{**value.model_dump(), "field_path": value.field_path or None}
                      for value in session.exec(select(Revelation).where(
                          Revelation.universe_id == universe_id, Revelation.campaign_ref == campaign_ref).order_by(Revelation.id))]
            return self._page(values, limit, offset, lang)


    @routed
    def reorder(self, actor, universe_id, request: ReorderRequest, *, campaign_ref=None):
        self._actor(actor, "write")
        with self.repository.transaction() as session:
            self._context(session, actor, universe_id, campaign_ref, "write")
            return [value.model_dump() for value in self.repository.reorder(universe_id, request)]

    def get_provenance(self, actor, universe_id, resource_id, *, campaign_ref=None):
        """Provenance d'un univers, d'une entité ou d'une relation (UC-9) : vue complète (créateur ou MJ autorisé) seulement.

        Avec une campagne qui a sa version, c'est la provenance dans cette version ; l'univers garde son id public."""
        self._actor(actor, "read")
        target = self._route(universe_id, campaign_ref)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, target, campaign_ref, "read")
            if mode != "full":
                raise DomainError("forbidden")
            stored_id = target if resource_id == universe_id else resource_id
            if resource_id != universe_id:
                prefix = resource_id.split("/", 1)[0] if isinstance(resource_id, str) else ""
                model = {"relation": Relation, "map": UniverseMap}.get(prefix, Entity)
                self.repository._resource(session, model, target, resource_id)
            return {"universe_id": universe_id, "resource_id": resource_id,
                    "provenance": self.repository.provenance(session, target, stored_id)}

    @routed
    def list_children(self, actor, universe_id, parent_id, child_type, *, campaign_ref=None, lang="en", limit=50, offset=0):
        self._actor(actor, "read")
        self._lang(lang)
        if child_type not in PARENTS:
            raise DomainError("validation_error")
        parent_field, parent_type = PARENTS[child_type]
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, "read")
            parent = self.repository._resource(session, Entity, universe_id, parent_id)
            if parent.type != parent_type:
                raise DomainError("validation_error")
            if mode == "player" and self._revealed(session, universe_id, campaign_ref, parent) is None:
                raise DomainError("not_found")
            resources = [value for value in session.exec(select(Entity).where(
                Entity.universe_id == universe_id, Entity.type == child_type)) if value.data[parent_field] == parent_id]
            resources.sort(key=lambda value: (value.data["position"], value.id))
            values = [projected for value in resources
                      if (projected := self._project_entity(session, value, mode, campaign_ref, lang)) is not None]
            return self._page(values, limit, offset, lang)


    @routed
    def list_scenes(self, actor, universe_id, scenario_id, *, act_id=None, campaign_ref=None,
                    lang="en", limit=50, offset=0):
        """Ordered scene tree; hidden acts/scenes never contribute to the page."""
        self._actor(actor, 'read')
        self._lang(lang)
        with self.repository.transaction() as session:
            _, mode = self._context(session, actor, universe_id, campaign_ref, 'read')
            scenario = self.repository._resource(session, Entity, universe_id, scenario_id)
            if scenario.type != 'scenario':
                raise DomainError('validation_error')
            if self._project_entity(session, scenario, mode, campaign_ref, lang) is None:
                raise DomainError('not_found')
            acts = [row for row in session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type == 'act'))
                    if row.data['scenario_id'] == scenario_id and (act_id is None or row.id == act_id)]
            if act_id is not None and not acts:
                raise DomainError('not_found')
            acts = [row for row in acts if self._project_entity(session, row, mode, campaign_ref, lang) is not None]
            if act_id is not None and not acts:
                raise DomainError('not_found')
            positions = {row.id: row.data['position'] for row in acts}
            scenes = [row for row in session.exec(select(Entity).where(Entity.universe_id == universe_id, Entity.type == 'scene'))
                      if row.data['act_id'] in positions]
            scenes.sort(key=lambda row: (positions[row.data['act_id']], row.data['act_id'], row.data['position'], row.id))
            values = [projection for row in scenes if (projection := self._project_entity(session, row, mode, campaign_ref, lang)) is not None]
            return self._page(values, limit, offset, lang)

    def get_npc(self, actor, universe_id, npc_id, *, campaign_ref=None, lang="en", bilingual=False):
        self._actor(actor, "read")
        if not isinstance(npc_id, str) or not npc_id.startswith("npc/"):
            raise DomainError("validation_error")
        return self.get_entity(actor, universe_id, npc_id, campaign_ref=campaign_ref, lang=lang,
                               bilingual=bilingual, resolve_rules=True)

    def get_item(self, actor, universe_id, item_id, *, campaign_ref=None, lang="en", bilingual=False):
        self._actor(actor, "read")
        if not isinstance(item_id, str) or not item_id.startswith("item/"):
            raise DomainError("validation_error")
        return self.get_entity(actor, universe_id, item_id, campaign_ref=campaign_ref, lang=lang,
                               bilingual=bilingual, resolve_rules=True)

    def get_ability(self, actor, universe_id, ability_id, *, campaign_ref=None, lang="en", bilingual=False):
        self._actor(actor, "read")
        if not isinstance(ability_id, str) or not ability_id.startswith("ability/"):
            raise DomainError("validation_error")
        return self.get_entity(actor, universe_id, ability_id, campaign_ref=campaign_ref, lang=lang, bilingual=bilingual)

    @routed
    def search(self, actor, universe_id, q, *, mode="text", campaign_ref=None, lang="en", types=None, tags=None, limit=20, offset=0):
        from .search import SearchService
        return SearchService(self, getattr(self, "embeddings", None)).search(actor, universe_id, q, mode=mode,
            campaign_ref=campaign_ref, lang=lang, types=types, tags=tags, limit=limit, offset=offset)

    def set_embedding_consent(self, actor, universe_id, enabled):
        from .models import EmbeddingConsent, IndexJob
        self._actor(actor, "write")
        if type(enabled) is not bool:
            raise DomainError("validation_error")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id, write=True)
            consent = session.get(EmbeddingConsent, universe_id)
            if consent is None:
                consent = EmbeddingConsent(universe_id=universe_id)
            consent.external_allowed = enabled
            from .models import utc_now
            consent.updated_at = utc_now()
            session.add(consent)
            # Les versions de campagne suivent ce consentement : leurs index repartent aussi.
            versions = [row.universe_id for row in session.exec(select(UniverseVersion).where(
                UniverseVersion.base_id == universe_id))] if current_version_in_session(session) >= 9 else []
            for job in session.exec(select(IndexJob).where(IndexJob.universe_id.in_([universe_id, *versions]),
                                                           IndexJob.state == "error")):
                job.state, job.error_code = "queued", None
                session.add(job)
            return {"universe_id": universe_id, "external_allowed": enabled}

    def get_embedding_consent(self, actor, universe_id):
        from .models import EmbeddingConsent
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._owner(session, actor, universe_id)
            consent = session.get(EmbeddingConsent, universe_id)
            return {"universe_id": universe_id, "external_allowed": consent.external_allowed if consent else False}


    def _base_only(self, actor, universe_id, campaign_ref):
        """Les archives portent sur l'univers de base : jamais par une campagne qui a sa version.

        Contrôle d'accès d'abord : sans droit de lecture, la réponse reste celle d'un univers inconnu."""
        if self._route(universe_id, campaign_ref) == universe_id:
            return
        with self.repository.transaction() as session:
            self._context(session, actor, universe_id, campaign_ref, "read")
        raise DomainError("forbidden")

    def export_archive(self, actor, universe_id, *, campaign_ref=None):
        from .archive import ArchiveService
        self._base_only(actor, universe_id, campaign_ref)
        return ArchiveService(self).export(actor, universe_id, campaign_ref=campaign_ref)

    def import_archive(self, actor, universe_id, payload, *, dry_run=True, expected_revisions=None, restore_consent=False, campaign_ref=None):
        from .archive import ArchiveService
        self._base_only(actor, universe_id, campaign_ref)
        return ArchiveService(self).import_archive(actor, universe_id, payload, dry_run=dry_run,
            expected_revisions=expected_revisions, restore_consent=restore_consent, campaign_ref=campaign_ref)


# Date de première vue des éditions déjà publiées au premier passage du rattachement.
EARLIEST = datetime(2000, 1, 1, tzinfo=timezone.utc)


def _words(text):
    plain = "".join(char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^0-9a-z]+", " ", plain.casefold()).split())


def _designates(declared, name):
    """Le système nommé par le créateur désigne ce nom : mêmes lettres et chiffres, dans le même ordre."""
    wanted, known = (_words(value).replace(" ", "") for value in (declared or "", name))
    return len(wanted) >= 4 and wanted == known


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
