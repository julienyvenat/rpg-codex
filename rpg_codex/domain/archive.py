"""Lossless editor-only Markdown archives, with transactional business validation."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import PurePosixPath
import re
import stat
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from pydantic import TypeAdapter, ValidationError
from sqlmodel import select
import yaml

from .database import current_version
from .models import (ArchiveExtension, CampaignUniverse, EmbeddingConsent, Entity, Improvisation, IndexJob, NpcIdentity,
                     PreparedElement, Relation, ReservedId, Revelation, Universe, UniverseGMGrant, UniverseServiceGrant)
from .preparation import KINDS, STATUSES, ElementLicense, bounded, check_key, element_id, loot_data
from .repository import DomainError, PARENTS, current_version_in_session
from .schemas import (EntityCreate, EntityPatch, LocalId, RelationCreate, RelationPatch, SLUG,
                      UniverseCreate, UniversePatch)

MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 10000
BODY_START = "<!-- codex:body:start -->\n"
BODY_END = "\n<!-- codex:body:end -->"
MODELS = {"universe": Universe, "entity": Entity, "relation": Relation, "campaign": CampaignUniverse,
          "gm_grant": UniverseGMGrant, "service_grant": UniverseServiceGrant, "revelation": Revelation,
          "embedding_consent": EmbeddingConsent, "prepared": PreparedElement, "improvisation": Improvisation,
          "identity": NpcIdentity}
# Schéma 11 : préparation du scénario (docs/preparation.md) ; schéma 14 : identité des PNJ (docs/npc-identity.md).
PREPARATION_KINDS = ("prepared", "improvisation", "identity")
SCHEMA_OF = {"prepared": 11, "improvisation": 11, "identity": 14}


class SafeUniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("Duplicate or invalid YAML key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def canonical(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, dict):
        return {key: canonical(child) for key, child in value.items()}
    if isinstance(value, list):
        return [canonical(child) for child in value]
    return value


def timestamp(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError()
        return result.astimezone(timezone.utc)
    except Exception:
        raise DomainError("validation_error") from None


def json_value(value, depth=0):
    if depth > 30:
        raise DomainError("validation_error")
    if isinstance(value, dict):
        if len(value) > 10000 or any(not isinstance(key, str) for key in value):
            raise DomainError("validation_error")
        for child in value.values():
            json_value(child, depth + 1)
    elif isinstance(value, list):
        if len(value) > 10000:
            raise DomainError("validation_error")
        for child in value:
            json_value(child, depth + 1)
    elif type(value) not in (str, bool, int, float, type(None)) or type(value) is float and not math.isfinite(value):
        raise DomainError("validation_error")


def path_for(kind, value):
    if kind == "universe":
        return "universe.md"
    if kind == "entity":
        return "entities/" + value["id"] + ".md"
    if kind == "relation":
        return "relations/" + value["id"].split("/", 1)[1] + ".md"
    if kind == "campaign":
        return "campaigns/" + value["campaign_ref"].split("/", 1)[1] + ".md"
    if kind == "gm_grant":
        return "grants/gm/" + value["user_sub"].split("/", 1)[1] + ".md"
    if kind == "service_grant":
        return "grants/services/" + value["id"].split("/", 1)[1] + ".md"
    if kind == "revelation":
        return "revelations/" + value["id"].split("/", 1)[1] + ".md"
    if kind == "prepared":
        return "prepared/" + value["id"].split("/", 1)[1] + ".md"
    if kind == "improvisation":
        return "improvisations/" + value["resource_id"] + ".md"
    if kind == "identity":
        return "identities/" + value["owner_id"] + ".md"
    return "policies/embedding-consent.md"


def wikilinks(value):
    links = set()
    def visit(child):
        if isinstance(child, dict):
            for key, item in child.items():
                if key.endswith("_id") and isinstance(item, str) and re.fullmatch(SLUG + "/" + SLUG, item) and not item.startswith("universe/"):
                    links.add("[[entities/" + item + "]]" )
                else:
                    visit(item)
        elif isinstance(child, list):
            for item in child:
                if isinstance(item, str) and re.fullmatch(SLUG + "/" + SLUG, item):
                    links.add("[[entities/" + item + "]]" )
                else:
                    visit(item)
    visit(value)
    return sorted(links)


def markdown(kind, resource, extensions=None):
    value = canonical(resource)
    body_field = "body" if kind == "entity" else "description" if kind == "universe" else None
    localized = value.get(body_field) if body_field else None
    body_lang = "en" if not localized or localized.get("en") is not None else "fr"
    body = localized.get(body_lang) if localized else ""
    header = {"schema_version": 1, "kind": kind, "resource": value, "extensions": extensions or {},
              "body_field": body_field, "body_lang": body_lang, "body_hash": sha256(body.encode()).hexdigest(),
              "wikilinks": wikilinks(value)}
    return "---\n" + yaml.safe_dump(header, allow_unicode=True, sort_keys=False) + "---\n" + BODY_START + body + BODY_END + "\n"


def parse_markdown(content):
    try:
        value = content.decode("utf-8")
        if not value.startswith("---\n"):
            raise ValueError()
        end = value.find("\n---\n", 4)
        if end < 0:
            raise ValueError()
        frontmatter = value[4:end]
        for token in yaml.scan(frontmatter):
            if isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken, yaml.tokens.TagToken)):
                raise ValueError()
        header = yaml.load(frontmatter, Loader=SafeUniqueLoader)
        allowed = {"schema_version", "kind", "resource", "extensions", "body_field", "body_lang", "body_hash", "wikilinks"}
        if not isinstance(header, dict) or set(header) != allowed or type(header["schema_version"]) is not int or header["schema_version"] != 1:
            raise ValueError()
        if header["kind"] not in MODELS or not isinstance(header["resource"], dict) or not isinstance(header["extensions"], dict):
            raise ValueError()
        json_value(header["extensions"])
        remainder = value[end + 5:]
        if not remainder.startswith(BODY_START) or not remainder.endswith(BODY_END + "\n"):
            raise ValueError()
        body = remainder[len(BODY_START):-len(BODY_END + "\n")]
        kind, resource = header["kind"], header["resource"]
        expected_field = "body" if kind == "entity" else "description" if kind == "universe" else None
        if header["body_field"] != expected_field or header["body_lang"] not in ("en", "fr") or not re.fullmatch(r"[0-9a-f]{64}", header["body_hash"]):
            raise ValueError()
        if sha256(body.encode()).hexdigest() != header["body_hash"]:
            if not expected_field:
                raise ValueError()
            localized = resource.get(expected_field) or {"en": None, "fr": None}
            original = localized.get(header["body_lang"]) or ""
            if sha256(original.encode()).hexdigest() != header["body_hash"] and original != body:
                raise ValueError()  # Conflicting frontmatter/body edits require an explicit resolution.
            resource[expected_field] = {**localized, header["body_lang"]: body}
        return header
    except (DomainError,):
        raise
    except Exception:
        raise DomainError("validation_error") from None


def read_zip(payload):
    if not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
        raise DomainError("validation_error")
    records, unknown = [], []
    try:
        with ZipFile(BytesIO(payload)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES:
                raise ValueError()
            names, size = set(), 0
            for info in infos:
                name = info.filename
                path = PurePosixPath(name)
                normalized = name.casefold().rstrip("/")
                if (not name or len(name) > 500 or "\x00" in info.orig_filename or "\\" in name or ":" in name
                        or path.is_absolute() or ".." in path.parts or "." in name.split("/") or "//" in name
                        or normalized in names or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1):
                    raise ValueError()
                names.add(normalized)
                size += info.file_size
                if size > MAX_BYTES:
                    raise ValueError()
                if info.is_dir():
                    continue
                recognized = name == "universe.md" or name == "policies/embedding-consent.md" or name.endswith(".md") and name.startswith(("entities/", "relations/", "campaigns/", "grants/", "revelations/", "prepared/", "improvisations/", "identities/"))
                if not recognized:
                    unknown.append(name)
                    continue
                content = archive.read(info)
                if len(content) != info.file_size:
                    raise ValueError()
                header = parse_markdown(content)
                if path_for(header["kind"], header["resource"]) != name:
                    raise ValueError()
                header["path"] = name
                records.append(header)
    except DomainError:
        raise
    except Exception:
        raise DomainError("validation_error") from None
    return records, sorted(unknown)


class DryRunRollback(Exception):
    def __init__(self, report):
        self.report = report


class ArchiveService:
    def __init__(self, access):
        if current_version(access.repository.engine) not in (7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37):
            raise DomainError("schema_not_initialized")
        self.access = access

    def _editor(self, session, actor, universe_id, campaign_ref, operation):
        universe, mode = self.access._context(session, actor, universe_id, campaign_ref, operation)
        if mode != "full":
            raise DomainError("forbidden")
        co_creator = campaign_ref is None and self.access._co_candidate(actor, universe_id)  # rôle courant vérifié par _context
        if actor.sub != universe.owner_sub and not co_creator:
            grant = session.get(UniverseGMGrant, (universe_id, actor.sub)) if actor.token_use == "user" else None
            if actor.token_use == "user" and (grant is None or not grant.can_edit):
                raise DomainError("forbidden")
            if actor.token_use == "service":
                delegated = session.get(UniverseServiceGrant, (universe_id, actor.sub, campaign_ref))
                if delegated is None or "write" not in delegated.operations:
                    raise DomainError("forbidden")
        return universe

    def export(self, actor, universe_id, *, campaign_ref=None):
        self.access._actor(actor, "read")
        with self.access.repository.transaction() as session:
            universe = self._editor(session, actor, universe_id, campaign_ref, "read")
            values = universe.model_dump()
            if values.get("rules_system") is None:
                values.pop("rules_system")  # only text-only universes carry it: older archives stay identical
            if values.get("editions") in (None, [values["edition_id"]]):
                values.pop("editions")  # only universes with several systems carry them (SR-6)
            for field in ("genre", "cover"):
                if values.get(field) is None:
                    values.pop(field)  # fiche de la bibliothèque publique (migration 32), absente des archives antérieures
            records = [("universe", values)]
            for kind, model in MODELS.items():
                if kind == "universe" or kind in SCHEMA_OF and current_version_in_session(session) < SCHEMA_OF[kind]:
                    continue
                values = session.exec(select(model).where(model.universe_id == universe_id)).all()
                records.extend((kind, value.model_dump()) for value in values)
            extensions = {value.resource_key: value.payload for value in session.exec(select(ArchiveExtension).where(ArchiveExtension.universe_id == universe_id))}
            buffer = BytesIO()
            total = 0
            with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
                for kind, value in sorted(records, key=lambda pair: path_for(*pair)):
                    path = path_for(kind, value)
                    content = markdown(kind, value, extensions.get(path)).encode("utf-8")
                    total += len(content)
                    if total > MAX_BYTES or len(records) > MAX_FILES:
                        raise DomainError("validation_error")
                    archive.writestr(path, content)
            return buffer.getvalue()

    @staticmethod
    def _validate_records(records, universe_id):
        universes = [record for record in records if record["kind"] == "universe"]
        if len(universes) != 1 or universes[0]["resource"].get("id") != universe_id:
            raise DomainError("validation_error")
        seen = set()
        for record in records:
            kind, resource = record["kind"], record["resource"]
            if kind == "universe":
                resource.setdefault("rules_system", None)  # archives written before migration 13
                resource.setdefault("editions", [resource.get("edition_id")])  # one system, or written before migration 29
                resource.setdefault("genre", None)  # pas de fiche de bibliothèque, ou écrite avant la migration 32
                resource.setdefault("cover", None)
            if set(resource) != set(MODELS[kind].model_fields):
                raise DomainError("validation_error")
            if kind != "universe" and resource["universe_id"] != universe_id:
                raise DomainError("validation_error")
            for field in ("created_at", "updated_at", "revealed_at"):
                if field in resource:
                    resource[field] = timestamp(resource[field])
            MODELS[kind].model_validate(resource, strict=True)
            if "revision" in resource and (type(resource["revision"]) is not int or not 1 <= resource["revision"] <= 2147483647):
                raise DomainError("validation_error")
            if "created_at" in resource and "updated_at" in resource and resource["created_at"] > resource["updated_at"]:
                raise DomainError("validation_error")
            if kind == "universe":
                UniverseCreate.model_validate({key: resource[key] for key in UniverseCreate.model_fields})
                UniversePatch.model_validate({"expected_revision": 1, "genre": resource["genre"], "cover": resource["cover"]})
            elif kind == "entity":
                EntityCreate.model_validate({key: resource[key] for key in EntityCreate.model_fields})
            elif kind == "relation":
                RelationCreate.model_validate({key: resource[key] for key in RelationCreate.model_fields})
            elif kind in ("campaign", "revelation", "service_grant"):
                if not re.fullmatch("campaign/" + SLUG, resource["campaign_ref"]):
                    raise DomainError("validation_error")
            if kind == "gm_grant" and (not re.fullmatch("user/" + SLUG, resource["user_sub"]) or type(resource["can_edit"]) is not bool):
                raise DomainError("validation_error")
            if kind == "service_grant":
                from rpg_kit.identity import SERVICE_NAMES
                if not isinstance(resource["id"], str) or not re.fullmatch("service-grant/" + SLUG, resource["id"]):
                    raise DomainError("validation_error")
                if resource["service_sub"] not in {"service/" + name for name in SERVICE_NAMES} or not isinstance(resource["operations"], list) or not resource["operations"] or any(value not in ("read", "write", "reveal") for value in resource["operations"]):
                    raise DomainError("validation_error")
            if kind == "revelation":
                TypeAdapter(LocalId).validate_python(resource["resource_id"], strict=True)
                if not isinstance(resource["id"], str) or not re.fullmatch("revelation/" + SLUG, resource["id"]):
                    raise DomainError("validation_error")
                if resource["scope"] not in ("presence", "field", "all_fields") or not isinstance(resource["field_path"], str) or (resource["scope"] == "field") != bool(resource["field_path"]):
                    raise DomainError("validation_error")
                if not isinstance(resource["revealed_by"], str) or not re.fullmatch("(user|service)/" + SLUG, resource["revealed_by"]):
                    raise DomainError("validation_error")
            if kind == "embedding_consent" and type(resource["external_allowed"]) is not bool:
                raise DomainError("validation_error")
            if kind == "prepared":
                ArchiveService._validate_prepared(resource)
            if kind == "identity":
                ArchiveService._validate_identity(resource)
            if kind == "improvisation":
                TypeAdapter(LocalId).validate_python(resource["resource_id"], strict=True)
                if (not re.fullmatch("campaign/" + SLUG, resource["campaign_ref"]) or resource["author_kind"] not in ("human_gm", "ai_gm")
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:/_.-]{0,199}", resource["session_ref"])
                        or not re.fullmatch("(user|service)/" + SLUG, resource["author_sub"])):
                    raise DomainError("validation_error")
            if record["path"] in seen:
                raise DomainError("conflict")
            seen.add(record["path"])
        return universes[0]

    @staticmethod
    def _validate_prepared(resource):
        try:
            TypeAdapter(LocalId).validate_python(resource["owner_id"], strict=True)
            improvised = resource["improvised_session"] is not None
            if (resource["kind"] not in KINDS or resource["status"] not in STATUSES or type(resource["corrected"]) is not bool
                    or resource["origin"] not in ("generated", "sound_bank", "creator", "improvised")
                    or (resource["origin"] == "improvised") != improvised
                    or resource["improvised_by"] not in ((None,) if not improvised else ("human_gm", "ai_gm"))
                    or resource["npc_id"] is not None and not re.fullmatch(SLUG + "/" + SLUG, resource["npc_id"])
                    or resource["source_hash"] is not None and not re.fullmatch(r"[0-9a-f]{64}", resource["source_hash"])
                    or type(resource["position"]) is not int or not 0 <= resource["position"] <= 1000
                    or not isinstance(resource["key"], str) or len(resource["key"]) > 200
                    or resource["id"] != element_id(resource["owner_id"], resource["kind"], resource["key"])
                    or not re.fullmatch("(user|service)/" + SLUG, resource["author_sub"])):
                raise ValueError()
            check_key(resource["kind"], resource["key"], resource["npc_id"], improvised=improvised)
            for name in ("text", "media", "license", "generator"):
                if resource[name] is not None and not isinstance(resource[name], dict):
                    raise ValueError()
            if resource["license"] is not None:
                ElementLicense.model_validate(resource["license"], strict=True)
            bounded({"text": resource["text"], "data": resource["data"], "media": resource["media"]})
            if not (resource["status"] == "error" and not resource["data"]):  # butin « à revoir » vide : admis
                loot_data(resource["kind"], resource["data"])
        except (KeyError, ValueError, ValidationError):
            raise DomainError("validation_error") from None

    @staticmethod
    def _validate_identity(resource):
        from .identities import FACETS, MAX_CANDIDATES, OWNER, Candidate, LineAnimation, LineIn, PortraitToken
        try:
            if (not isinstance(resource["owner_id"], str) or not OWNER.fullmatch(resource["owner_id"])
                    or resource["speaks"] not in (None, True, False) or not isinstance(resource["lines"], list)):
                raise ValueError()
            for name in FACETS:
                facet = resource[name]
                if facet is None:
                    continue
                if not isinstance(facet, dict) or not set(facet) <= {"description", "serial", "candidates", "confirmed",
                                                                      "confirmed_by", "confirmed_at", "token"}:
                    raise ValueError()
                if facet.get("token") is not None and (
                        PortraitToken.model_validate(facet["token"]).of != (facet.get("confirmed") or {}).get("asset_ref")
                        or name != "portrait"):
                    raise ValueError()
                candidates = facet.get("candidates", [])
                if (type(facet.get("serial", 0)) is not int or not isinstance(candidates, list)
                        or len(candidates) > MAX_CANDIDATES):
                    raise ValueError()
                if facet.get("description") is not None and not isinstance(facet["description"], str):
                    raise ValueError()
                if facet.get("confirmed_by") is not None and not re.fullmatch("user/" + SLUG, str(facet["confirmed_by"])):
                    raise ValueError()
                if facet.get("confirmed_at") is not None:
                    timestamp(facet["confirmed_at"])
                ids = []
                for candidate in [*candidates, *([facet["confirmed"]] if facet.get("confirmed") else [])]:
                    extra = {"id", "proposed_by", "proposed_at"}
                    if (not isinstance(candidate, dict) or not isinstance(candidate.get("id"), str)
                            or not re.fullmatch(r"[0-9]{1,6}", candidate["id"])
                            or not re.fullmatch("(user|service)/" + SLUG, str(candidate.get("proposed_by")))):
                        raise ValueError()
                    Candidate.model_validate({key: child for key, child in candidate.items() if key not in extra})
                    ids.append(int(candidate["id"]))
                # Identifiants uniques parmi les candidats, jamais au-delà du compteur (une proposition suivante ne les
                # réutilise pas).
                if len(set(ids[:len(candidates)])) != len(candidates) or ids and max(ids) > facet.get("serial", 0):
                    raise ValueError()
            keys = set()
            for line in resource["lines"]:
                LineIn.model_validate({key: child for key, child in line.items() if key != "animation"})
                if "animation" in line:  # tenu par le codex (ID-14) : il fait l'aller-retour, vérifié
                    LineAnimation.model_validate(line["animation"])
                keys.add(line["key"])
            if len(keys) != len(resource["lines"]):
                raise ValueError()
            bounded({name: resource[name] for name in (*FACETS, "lines")}, 256 * 1024)
        except (KeyError, TypeError, ValueError, ValidationError):
            raise DomainError("validation_error") from None

    def _preparation_records(self, session, universe_id, records, report, expected, dry_run, actor=None):
        """Éléments préparés et marques d'improvisation : créés ou remplacés à l'identique de l'archive (PS-8).

        Remplacer un élément préparé qui diffère exige sa révision, comme pour une entité : une correction du créateur
        n'est jamais écrasée par une archive plus ancienne sans qu'il l'ait demandé (`required_revisions`)."""
        report["preparation_changes"] = []
        for record in sorted((record for record in records if record["kind"] in PREPARATION_KINDS), key=lambda item: item["path"]):
            value = deepcopy(record["resource"])
            if record["kind"] == "prepared":
                try:
                    self.access._owner_entity(session, universe_id, value["owner_id"])
                except DomainError:
                    raise DomainError("validation_error") from None
                row = session.get(PreparedElement, (value["id"], universe_id))
                clash = session.exec(select(PreparedElement).where(PreparedElement.universe_id == universe_id,
                    PreparedElement.owner_id == value["owner_id"], PreparedElement.kind == value["kind"],
                    PreparedElement.key == value["key"], PreparedElement.id != value["id"])).first()
                if clash is not None:
                    raise DomainError("conflict")
            elif record["kind"] == "identity":
                try:
                    self.access._identity_owner(session, universe_id, value["owner_id"])
                except DomainError:
                    raise DomainError("validation_error") from None
                row = session.get(NpcIdentity, (universe_id, value["owner_id"]))
                from .identities import FACETS, human_creator
                # Un choix confirmé n'entre que par un humain (ID-3) : ni un service délégué, ni la passerelle Claude.
                if not human_creator(actor) and any(
                        canonical((value[name] or {}).get("confirmed")) != canonical((getattr(row, name) or {}).get("confirmed")
                                                                                       if row is not None else None)
                        for name in FACETS):
                    raise DomainError("forbidden")
            else:
                if session.get(Entity, {"id": value["resource_id"], "universe_id": universe_id}) is None:
                    raise DomainError("validation_error")
                row = session.get(Improvisation, (universe_id, value["resource_id"]))
            mutable = {key: child for key, child in value.items() if key not in ("revision", "created_at", "updated_at")}
            if row is None:
                session.add(MODELS[record["kind"]](**value))
                change = "created"
            elif any(canonical(getattr(row, key)) != canonical(child) for key, child in mutable.items()):
                if record["kind"] in ("prepared", "identity"):
                    # Une identité n'a pas d'identifiant propre : sa révision est annoncée sous le chemin du fichier.
                    key = value["id"] if record["kind"] == "prepared" else record["path"]
                    report["required_revisions"][key] = row.revision
                    if key in expected and expected[key] != row.revision or not dry_run and key not in expected:
                        raise DomainError("conflict")
                for key, child in mutable.items():
                    setattr(row, key, child)
                if record["kind"] in ("prepared", "identity"):
                    row.revision += 1
                    row.updated_at = datetime.now(timezone.utc)
                session.add(row)
                change = "updated"
            else:
                change = "unchanged"
            report["preparation_changes"].append({"path": record["path"], "kind": record["kind"], "change": change})
        session.flush()

    def _subject(self, subject, campaign_ref=None, role=None):
        try:
            result = self.access.membership.check(subject, campaign_ref)
            if (not isinstance(result, dict) or result.get("subject") != subject or result.get("campaign_ref") != (campaign_ref or "")
                    or type(result.get("active")) is not bool):
                raise ValueError()
        except Exception:
            raise DomainError("service_unavailable") from None
        if not result["active"] or role is not None and result.get("role") != role:
            raise DomainError("forbidden")

    @staticmethod
    def _restore_metadata(session, row, value, fresh):
        if not fresh:
            return
        for key in ("revision", "created_at", "updated_at", "revealed_at", "revealed_by"):
            if key in value:
                setattr(row, key, value[key])
        session.add(row)

    def import_archive(self, actor, universe_id, payload, *, dry_run=True, expected_revisions=None, restore_consent=False, campaign_ref=None):
        self.access._actor(actor, "write")
        if type(dry_run) is not bool or type(restore_consent) is not bool:
            raise DomainError("validation_error")
        expected = expected_revisions or {}
        if not isinstance(expected, dict) or any(not isinstance(key, str) or type(value) is not int or value < 1 for key, value in expected.items()):
            raise DomainError("validation_error")
        try:
            records, unknown = read_zip(payload)
            universe_record = self._validate_records(records, universe_id)
            report = {"dry_run": dry_run, "created": [], "updated": [], "unchanged": [], "required_revisions": {},
                      "unknown_files": unknown, "consent_restore_skipped": False,
                      "policy_changes": [], "extension_changes": []}
            with self.access.repository.transaction() as session:
                current_universe = session.get(Universe, universe_id)
                fresh_universe = current_universe is None
                if fresh_universe:
                    self.access.create_universe(actor, UniverseCreate.model_validate({key: universe_record["resource"][key] for key in UniverseCreate.model_fields}))
                    current_universe = session.get(Universe, universe_id)
                else:
                    self._editor(session, actor, universe_id, campaign_ref, "write")
                if universe_record["resource"]["owner_sub"] != current_universe.owner_sub:
                    raise DomainError("forbidden")
                changed = {}
                for record in records:
                    kind, value = record["kind"], record["resource"]
                    if kind not in ("universe", "entity", "relation"):
                        continue
                    # Entities and relations are identified by (universe, id): an id used in another universe is not visible here.
                    row = session.get(Universe, value["id"]) if kind == "universe" else session.get(
                        MODELS[kind], {"id": value["id"], "universe_id": universe_id})
                    schema = {"universe": UniverseCreate, "entity": EntityCreate, "relation": RelationCreate}[kind]
                    fields = {key: deepcopy(value[key]) for key in schema.model_fields}
                    if kind == "universe":
                        fields.update(genre=deepcopy(value["genre"]), cover=value["cover"])
                    mutable = {key: child for key, child in fields.items() if key not in {"id", "universe_id", "owner_sub", "type"}}
                    extension = session.get(ArchiveExtension, (universe_id, record["path"]))
                    extension_changed = (extension.payload if extension else {}) != record["extensions"]
                    fresh = row is None or kind == "universe" and fresh_universe
                    different = not fresh and (extension_changed or any(canonical(getattr(row, key)) != canonical(child) for key, child in mutable.items()))
                    if different:
                        report["required_revisions"][value["id"]] = row.revision
                        if value["id"] in expected and expected[value["id"]] != row.revision or not dry_run and value["id"] not in expected:
                            raise DomainError("conflict")
                    elif not fresh and value["id"] in expected and expected[value["id"]] != row.revision:
                        raise DomainError("conflict")
                    changed[value["id"]] = (record, fresh, different)
                    report["created" if fresh else "updated" if different else "unchanged"].append(value["id"])
                if changed[universe_id][2]:
                    desired = universe_record["resource"]
                    self.access.update_universe(actor, universe_id, UniversePatch(expected_revision=current_universe.revision,
                        name=desired["name"], description=desired["description"], edition_id=desired["edition_id"],
                        rules_system=desired["rules_system"], editions=desired["editions"], genre=desired["genre"],
                        cover=desired["cover"]), campaign_ref=campaign_ref)
                elif fresh_universe and (universe_record["resource"]["genre"] or universe_record["resource"]["cover"]):
                    desired = universe_record["resource"]
                    self.access.update_universe(actor, universe_id, UniversePatch(expected_revision=current_universe.revision,
                        genre=desired["genre"], cover=desired["cover"]), campaign_ref=campaign_ref)
                self._restore_metadata(session, current_universe, universe_record["resource"], fresh_universe)
                entities = [record for record in records if record["kind"] == "entity"]
                priority = {"location": 0, "npc": 0, "faction": 0, "item": 0, "ability": 0, "lore": 0, "scenario": 0,
                            "act": 1, "scene": 2, "encounter": 3, "clue": 4}
                # Release only imported changed slots before swaps/moves; absent entities are untouched.
                moving = [record for record in entities if not changed[record["resource"]["id"]][1] and changed[record["resource"]["id"]][2]
                          and record["resource"]["type"] in PARENTS]
                maximum = max([record["resource"]["data"].get("position", 0) for record in entities] +
                    [entity.data.get("position", 0) for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id))] + [0])
                for index, record in enumerate(moving):
                    row = session.get(Entity, {"id": record["resource"]["id"], "universe_id": universe_id})
                    if row.data.get("position") != record["resource"]["data"]["position"] or any(
                        row.data.get(key) != record["resource"]["data"].get(key) for key in ("act_id", "scenario_id", "scene_id")):
                        self.access.update_entity(actor, universe_id, row.id, EntityPatch(expected_revision=row.revision,
                            data={**row.data, "position": maximum + index + 1}), campaign_ref=campaign_ref)
                for record in sorted(entities, key=lambda item: (priority[item["resource"]["type"]], item["resource"]["id"])):
                    value = record["resource"]
                    _, fresh, different = changed[value["id"]]
                    if not fresh:
                        continue
                    fields = {key: deepcopy(value[key]) for key in EntityCreate.model_fields}
                    if value["type"] == "scene":
                        fields["data"] = {key: child for key, child in fields["data"].items() if key not in {"location_id", "npc_ids", "issues"}}
                    if value["type"] == "clue":
                        fields["data"] = {**fields["data"], "target_entity_ids": []}
                    if value["type"] in ("npc", "race"):
                        fields["data"] = {key: child for key, child in fields["data"].items() if key not in {"race_id", "homeland_id"}}
                    self.access.create_entity(actor, EntityCreate.model_validate(fields), campaign_ref=campaign_ref)
                for record in entities:
                    value = record["resource"]
                    _, fresh, different = changed[value["id"]]
                    row = session.get(Entity, {"id": value["id"], "universe_id": universe_id})
                    fields = {key: deepcopy(value[key]) for key in EntityPatch.model_fields if key in value}
                    if fresh or different:
                        self.access.update_entity(actor, universe_id, row.id, EntityPatch(expected_revision=row.revision, **fields), campaign_ref=campaign_ref)
                    # Protected legal snapshots must match the validated provider, not client claims.
                    wanted = EntityCreate.model_validate({key: value[key] for key in EntityCreate.model_fields}).model_dump()["sources"]
                    managed = {"data.stat_block.base", "data.rules_ref", "data.creatures"}
                    wanted_rules = sorted(json.dumps(source, sort_keys=True) for source in wanted if source.get("field_path") in managed)
                    actual_rules = sorted(json.dumps(source, sort_keys=True) for source in row.sources if source.get("field_path") in managed)
                    if wanted_rules != actual_rules:
                        raise DomainError("validation_error")
                    if fresh or different:
                        row.sources = wanted
                    self._restore_metadata(session, row, value, fresh)
                    if fresh:
                        for job in session.exec(select(IndexJob).where(IndexJob.universe_id == universe_id, IndexJob.resource_id == row.id)):
                            session.delete(job)
                        session.flush()
                        self.access.repository._enqueue_index(session, row)
                for record in records:
                    if record["kind"] != "relation":
                        continue
                    value = record["resource"]
                    _, fresh, different = changed[value["id"]]
                    fields = {key: value[key] for key in RelationCreate.model_fields}
                    if fresh:
                        self.access.create_relation(actor, RelationCreate.model_validate(fields), campaign_ref=campaign_ref)
                    elif different:
                        self.access.update_relation(actor, universe_id, value["id"], RelationPatch(expected_revision=session.get(Relation, {"id": value["id"], "universe_id": universe_id}).revision,
                            **{key: child for key, child in fields.items() if key in RelationPatch.model_fields}), campaign_ref=campaign_ref)
                    self._restore_metadata(session, session.get(Relation, {"id": value["id"], "universe_id": universe_id}), value, fresh)
                self._authority_records(session, actor, universe_id, records, report, restore_consent)
                if any(record["kind"] in PREPARATION_KINDS for record in records):
                    if any(current_version_in_session(session) < SCHEMA_OF[record["kind"]] for record in records
                           if record["kind"] in SCHEMA_OF):
                        raise DomainError("schema_not_initialized")
                    self._preparation_records(session, universe_id, records, report, expected, dry_run, actor)
                for record in records:
                    row = session.get(ArchiveExtension, (universe_id, record["path"]))
                    previous = row.payload if row is not None else {}
                    change = ("unchanged" if previous == record["extensions"] else "removed" if not record["extensions"]
                              else "created" if row is None else "updated")
                    report["extension_changes"].append({"path": record["path"], "kind": record["kind"], "change": change})
                    if record["extensions"]:
                        row = row or ArchiveExtension(universe_id=universe_id, resource_key=record["path"])
                        row.payload = deepcopy(record["extensions"])
                        session.add(row)
                    elif row is not None:
                        session.delete(row)
                if dry_run:
                    raise DryRunRollback(report)
            return report
        except DryRunRollback as rollback:
            return rollback.report
        except ValidationError:
            raise DomainError("validation_error") from None

    def _authority_records(self, session, actor, universe_id, records, report, restore_consent):
        def announced(record, fresh, changed=False, skipped=False):
            report["policy_changes"].append({"path": record["path"], "kind": record["kind"],
                "change": "skipped" if skipped else "created" if fresh else "updated" if changed else "unchanged"})

        for record in records:
            if record["kind"] != "campaign":
                continue
            value = record["resource"]
            fresh = session.get(CampaignUniverse, (value["campaign_ref"], universe_id)) is None
            announced(record, fresh)
            # Check current campaign rights even when a file repeats an existing link.
            self.access._current(actor, value["campaign_ref"], role="gm")
            if fresh:
                self.access.link_campaign(actor, universe_id, value["campaign_ref"])
                self._restore_metadata(session, session.get(CampaignUniverse, (value["campaign_ref"], universe_id)), value, True)
        for record in records:
            value, kind = record["resource"], record["kind"]
            if kind == "gm_grant":
                self._subject(value["user_sub"])
                row = session.get(UniverseGMGrant, (universe_id, value["user_sub"]))
                fresh = row is None
                announced(record, fresh, row is not None and row.can_edit != value["can_edit"])
                if row is None or row.can_edit != value["can_edit"]:
                    self.access.grant_gm(actor, universe_id, value["user_sub"], can_edit=value["can_edit"])
                self._restore_metadata(session, session.get(UniverseGMGrant, (universe_id, value["user_sub"])), value, fresh)
            elif kind == "service_grant":
                self._subject(value["service_sub"], value["campaign_ref"], "gm")
                row = session.get(UniverseServiceGrant, (universe_id, value["service_sub"], value["campaign_ref"]))
                fresh = row is None
                announced(record, fresh, row is not None and row.operations != value["operations"])
                if row is not None and row.id != value["id"]:
                    raise DomainError("conflict")
                if fresh or row.operations != value["operations"]:
                    self.access.grant_service(actor, universe_id, value["service_sub"], value["campaign_ref"], value["operations"])
                row = session.get(UniverseServiceGrant, (universe_id, value["service_sub"], value["campaign_ref"]))
                if fresh:
                    self._restore_id(session, row, value["id"])
                self._restore_metadata(session, row, value, fresh)
            elif kind == "embedding_consent":
                row = session.get(EmbeddingConsent, universe_id)
                fresh = row is None
                changed = row is not None and row.external_allowed != value["external_allowed"]
                announced(record, fresh, changed, skipped=not restore_consent)
                if restore_consent:
                    self.access._owner(session, actor, universe_id, write=True)
                    if fresh or changed:
                        self.access.set_embedding_consent(actor, universe_id, value["external_allowed"])
                    self._restore_metadata(session, session.get(EmbeddingConsent, universe_id), value, fresh)
                else:
                    report["consent_restore_skipped"] = True
        revelations = [record for record in records if record["kind"] == "revelation"]
        for record in sorted(revelations, key=lambda item: (item["resource"]["scope"] != "presence", item["path"])):
            value = record["resource"]
            key_query = select(Revelation).where(Revelation.universe_id == universe_id, Revelation.campaign_ref == value["campaign_ref"],
                Revelation.resource_id == value["resource_id"], Revelation.scope == value["scope"], Revelation.field_path == value["field_path"])
            row = session.exec(key_query).first()
            fresh = row is None
            announced(record, fresh)
            if row is not None and row.id != value["id"]:
                raise DomainError("conflict")
            if fresh:
                self.access.reveal(actor, universe_id, value["resource_id"], value["campaign_ref"], scope=value["scope"], field_path=value["field_path"] or None, _restoring_history=True)
                row = session.exec(key_query).first()
                self._restore_id(session, row, value["id"])
            self._restore_metadata(session, row, value, fresh)

    def _restore_id(self, session, row, desired_id):
        if not isinstance(desired_id, str) or not re.fullmatch(SLUG + "/" + SLUG, desired_id):
            raise DomainError("validation_error")
        temporary_id = row.id
        if temporary_id == desired_id:
            return
        self.access.repository._reserve(session, row.universe_id, desired_id)
        row.id = desired_id
        session.add(row)
        reserved = session.get(ReservedId, {"id": temporary_id, "universe_id": row.universe_id})
        if reserved is not None:
            session.delete(reserved)  # An id created only inside this uncommitted restore was never public.
