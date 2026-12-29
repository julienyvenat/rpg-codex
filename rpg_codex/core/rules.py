"""Bounded rules HTTP adapter; no local duplicate stat block is persisted."""
from __future__ import annotations

from copy import deepcopy
import json
import re
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .observability import current_request_id

import httpx
from jsonschema import Draft202012Validator, ValidationError as SchemaError
from pydantic import ValidationError

from rpg_codex.domain.repository import DomainError
from rpg_codex.domain.schemas import ItemReference, MonsterOverrides, MonsterReference, RulesAction

OPTION_TYPES = ("class", "species", "ancestry", "heritage", "background")  # options de personnage des prêts-à-jouer


class UnavailableRules:
    def editions(self, lang="fr"):
        raise DomainError("service_unavailable")

    def systems(self, lang="fr"):
        raise DomainError("service_unavailable")

    def options(self, edition_id, type, *, q='', lang='en'):
        raise DomainError('service_unavailable')

    def base_random_tables(self, edition_id, lang='en'):
        raise DomainError('service_unavailable')

    def roll_table(self, edition_id, action, lang='en'):
        raise DomainError('service_unavailable')

    def load(self, reference):
        raise DomainError("service_unavailable")

    def check_ref(self, edition_id, ref, *, types=OPTION_TYPES):
        raise DomainError("service_unavailable")

    def check_house_rule(self, edition_id, rule):
        return None  # rules non configuré : la règle reste contrôlée par rpg-rules à chaque résolution


class RulesProvider:
    def __init__(self, origin, *, development=False, transport=None, timeout=5, max_bytes=1048576):
        url = urlsplit(origin)
        try:
            url.port
        except ValueError:
            raise ValueError("Invalid rules origin") from None
        if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ("", "/")
                or url.scheme != "https" and not (development and url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ValueError("Invalid rules origin")
        if type(timeout) not in (int, float) or not 0 < timeout <= 30 or type(max_bytes) is not int or not 1024 <= max_bytes <= 4194304:
            raise ValueError("Invalid rules bounds")
        self.origin = origin.rstrip("/")
        self.transport, self.timeout, self.max_bytes = transport, timeout, max_bytes

    def _get(self, path, lang, params=None, *, attribution_required=True):
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("GET", self.origin + path, params={**(params or {}), "lang": lang},
                                   headers={"X-Request-ID": str(UUID(current_request_id())) if current_request_id() else str(uuid4())}) as response:
                    if response.status_code == 404:
                        raise DomainError("validation_error")
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > self.max_bytes:
                            raise ValueError()
                    def nonfinite(value):
                        raise ValueError()
                    result = json.loads(content, parse_constant=nonfinite)
            if not isinstance(result, dict) or result.get("lang") != lang or (attribution_required and (not isinstance(result.get("license"), str) or not result["license"] or not isinstance(result.get("attribution"), str) or not result["attribution"])):
                raise ValueError()
            return result
        except DomainError:
            raise
        except Exception:
            raise DomainError("service_unavailable") from None

    def editions(self, lang='fr'):
        result=self._get('/api/v1/editions',lang,attribution_required=False)
        rows=result.get('data')
        if not isinstance(rows,list): raise DomainError('service_unavailable')
        items=[]
        for row in rows:
            if (not isinstance(row,dict) or not isinstance(row.get('id'),str) or len(row['id'])>128
                    or not re.fullmatch(r'[a-z0-9]+(?:[_.-][a-z0-9]+)*',row['id'])): raise DomainError('service_unavailable')
            # rpg-rules names an edition by its title (localized with ?lang=); `name` is kept for older fixtures.
            name=row.get('name', row.get('title'))
            if isinstance(name,dict): name=next((name[k] for k in ('text',lang,'en','fr') if isinstance(name.get(k),str) and name[k]),row['id'])
            if not isinstance(name,str): name=row['id']
            system=row.get('system_id')
            items.append({'id':row['id'],'name':name[:200],'text_only':row.get('text_only') is True,
                          'system_id':system[:128] if isinstance(system,str) else None})
        return {'items':items}

    def systems(self, lang='fr'):
        """Systèmes de jeu de rpg-rules : identifiant -> nom dans la langue (rattachement des univers en texte seul, SR-9)."""
        rows=self._get('/api/v1/systems',lang,attribution_required=False).get('data')
        if not isinstance(rows,list): raise DomainError('service_unavailable')
        names={}
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get('id'),str): raise DomainError('service_unavailable')
            name=row.get('name')
            if isinstance(name,dict): name=next((name[k] for k in ('text',lang,'en','fr') if isinstance(name.get(k),str) and name[k]),None)
            names[row['id'][:128]]=name[:200] if isinstance(name,str) else None
        return names

    def options(self, edition_id, type, *, q='', lang='en'):
        from pydantic import TypeAdapter
        from rpg_codex.domain.schemas import EditionId
        try:
            TypeAdapter(EditionId).validate_python(edition_id, strict=True)
        except ValidationError:
            raise DomainError('validation_error') from None
        if type not in ('monster', 'equipment', 'magic_item') or lang not in ('en', 'fr') or not isinstance(q, str) or len(q) > 200:
            raise DomainError('validation_error')
        bundle = self._get('/api/v1/editions/' + edition_id + '/entities', lang,
                           {'type': type, 'q': q, 'limit': 50})
        rows = bundle.get('items')
        if not isinstance(rows, list) or len(rows) > 50:
            raise DomainError('service_unavailable')
        result = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'].startswith(type + '/') or not isinstance(row.get('name'), str):
                raise DomainError('service_unavailable')
            result.append({'ref': 'rules:' + row['id'], 'edition_id': edition_id, 'name': row['name']})
        return {'items': result, 'lang': lang, 'license': bundle['license'], 'attribution': bundle['attribution']}

    def base_random_tables(self, edition_id, lang='en'):
        """Tables aléatoires de base du système (TA-1), sans leurs lignes : lecture seule dans le Studio."""
        if not isinstance(edition_id, str) or not re.fullmatch(r'[a-z0-9]+(?:[_.-][a-z0-9]+)*', edition_id) or len(edition_id) > 100 \
                or lang not in ('en', 'fr'):
            raise DomainError('validation_error')
        rows = self._get('/api/v1/editions/' + edition_id + '/resolution/random-tables', lang, attribution_required=False).get('data', {}).get('tables')
        if not isinstance(rows, list) or len(rows) > 200 or any(not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in rows):
            raise DomainError('service_unavailable')
        return {'items': rows, 'lang': lang}

    def roll_table(self, edition_id, action, lang='en'):
        """Tirage d'essai : l'action `roll_table` résolue par rpg-rules (le hasard reste le sien, d'après la graine). Renvoie
        la réponse du moteur (`outcome` `effects` ou `gm_referral`) ; un refus du moteur (422) devient `validation_error`."""
        if not isinstance(edition_id, str) or not re.fullmatch(r'[a-z0-9]+(?:[_.-][a-z0-9]+)*', edition_id) or len(edition_id) > 100 \
                or lang not in ('en', 'fr'):
            raise DomainError('validation_error')
        body = {'context': {'phase': 'out_of_combat', 'creatures': [{'id': 'table-trial'}]}, 'action': action}
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                response = client.post(self.origin + '/api/v1/editions/' + edition_id + '/resolve', json=body, params={'lang': lang},
                                       headers={'X-Request-ID': str(UUID(current_request_id())) if current_request_id() else str(uuid4())})
            if response.status_code == 422:
                raise DomainError('validation_error')
            response.raise_for_status()
            result = response.json().get('data')
            if not isinstance(result, dict) or len(response.content) > self.max_bytes:
                raise ValueError()
            return result
        except DomainError:
            raise
        except Exception:
            raise DomainError('service_unavailable') from None

    @staticmethod
    def _schema(schema):
        try:
            if not isinstance(schema, dict):
                raise ValueError()
            pending = [(schema, 0)]
            count = 0
            while pending:
                value, depth = pending.pop()
                count += 1
                if count > 10000 or depth > 40:
                    raise ValueError()
                if isinstance(value, dict):
                    for key in ("$ref", "$dynamicRef"):
                        if key in value and (not isinstance(value[key], str) or not value[key].startswith("#")):
                            raise ValueError()
                    pending.extend((child, depth + 1) for child in value.values())
                elif isinstance(value, list):
                    pending.extend((child, depth + 1) for child in value)
            Draft202012Validator.check_schema(schema)
            return Draft202012Validator(schema)
        except Exception:
            raise DomainError("service_unavailable") from None

    def load(self, reference):
        try:
            cls = MonsterReference if reference.get("ref", "").startswith("rules:monster/") else ItemReference
            value = cls.model_validate(reference)
        except (AttributeError, ValidationError):
            raise DomainError("validation_error") from None
        type, slug = value.ref.removeprefix("rules:").split("/", 1)
        root = "/api/v1/editions/" + value.edition_id
        types = self._get(root + "/entity-types", "en").get("data")
        if not isinstance(types, list) or len(types) > 200:
            raise DomainError("service_unavailable")
        matching = [entry for entry in types if isinstance(entry, dict) and entry.get("key") == type]
        if len(matching) != 1:
            raise DomainError("validation_error")
        validator = self._schema(matching[0].get("schema"))
        entities, sources = {}, []
        for lang in ("en", "fr"):
            bundle = self._get(root + "/entities/" + type + "/" + slug, lang)
            entity = bundle.get("data")
            if (not isinstance(entity, dict) or entity.get("id") != type + "/" + slug
                    or entity.get("type") != type or entity.get("edition_id") != value.edition_id
                    or not isinstance(entity.get("data"), dict)):
                raise DomainError("service_unavailable")
            try:
                validator.validate(entity["data"])
                localized = entity.get("localized")
                if type == "monster" and localized is not None:
                    if not isinstance(localized, dict) or not isinstance(localized.get("actions"), list):
                        raise ValueError()
                    for action in localized["actions"]:
                        RulesAction.model_validate(action)
            except Exception:
                raise DomainError("service_unavailable") from None
            entities[lang] = deepcopy(entity)
            sources.append({"ref": value.ref, "edition_id": value.edition_id, "lang": lang,
                            "license": bundle["license"], "attribution": bundle["attribution"], "modifications": None})
        if entities["en"]["data"] != entities["fr"]["data"]:
            raise DomainError("service_unavailable")
        return {"reference": value.model_dump(), "schema": matching[0]["schema"], "entities": entities, "sources": sources}

    def check_ref(self, edition_id, ref, *, types=OPTION_TYPES):
        """Existence d'une entité de l'édition, d'un des `types` (par défaut une option de personnage : `class/…`,
        `species/…` ou `ancestry/…` et `heritage/…`, `background/…` ; `monster/…` pour une table de rencontre) : 404 → validation_error."""
        if (not isinstance(edition_id, str) or len(edition_id) > 100 or not re.fullmatch(r'[a-z0-9]+(?:[_.-][a-z0-9]+)*', edition_id)
                or not isinstance(ref, str) or not re.fullmatch(r'[a-z_]+/[a-z0-9]+(?:[_-][a-z0-9]+)*', ref)
                or ref.split('/', 1)[0] not in types or len(ref) > 128):
            raise DomainError('validation_error')
        entity = self._get('/api/v1/editions/' + edition_id + '/entities/' + ref, 'en').get('data')
        if not isinstance(entity, dict):
            raise DomainError('service_unavailable')
        if entity.get('id') != ref or entity.get('type') != ref.split('/', 1)[0]:
            raise DomainError('validation_error')  # résolu par nom vers une autre option : la référence exacte n'existe pas
        return True

    def check_house_rule(self, edition_id, rule):
        """Contrôle à blanc d'une règle maison par rpg-rules (lot 8) : une résolution neutre qui la porte en contexte.

        Mêmes contrôles qu'en partie (briques, mode, cible). True : acceptée ; DomainError validation_error : refusée ;
        None : rpg-rules injoignable (la validation reste possible, rpg-rules refusera de toute façon une règle invalide)."""
        if not isinstance(edition_id, str) or not re.fullmatch(r'[a-z0-9]+(?:[_.-][a-z0-9]+)*', edition_id) or len(edition_id) > 100:
            raise DomainError('validation_error')
        # Au moins une créature : rpg-rules refuse un contexte vide.
        body = {"context": {"phase": "out_of_combat", "creatures": [{"id": "house-rule-check"}], "house_rules": [{**rule, "status": "validated"}]},
                "action": {"kind": "estimate_duration", "activity": {"type": "search"}}}
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                response = client.post(self.origin + "/api/v1/editions/" + edition_id + "/resolve", json=body,
                                       headers={"X-Request-ID": str(UUID(current_request_id())) if current_request_id() else str(uuid4())})
        except Exception:
            return None
        if response.status_code == 422:
            raise DomainError('validation_error')
        return True if response.status_code == 200 else None


def apply_overrides(loaded, overrides, *, lang="en"):
    """Validate the actual data schema after field replacement, never concatenate lists."""
    try:
        normalized = MonsterOverrides.model_validate(overrides)
    except ValidationError:
        raise DomainError("validation_error") from None
    source_lang = lang if loaded["entities"][lang].get("localized") is not None else "en"
    entity = deepcopy(loaded["entities"][source_lang])
    data = entity["data"]
    localized = entity.get("localized") or {}
    modified = []
    field_languages = {}
    if normalized.hit_points is not None:
        if not isinstance(data.get("hp"), dict) or "average" not in data["hp"]:
            raise DomainError("service_unavailable")
        data["hp"]["average"] = normalized.hit_points
        localized.pop("hp", None)  # Original prose would describe an obsolete value.
        modified.append("hit_points")
    if normalized.resistances is not None:
        data["damage_resistances"] = normalized.resistances
        localized.pop("resistances", None)
        modified.append("resistances")
    if normalized.actions is not None:
        actions_lang = lang if getattr(normalized.actions, lang) is not None else "en"
        actions = getattr(normalized.actions, actions_lang)
        if actions is None:
            actions_lang = "fr"
            actions = normalized.actions.fr
        localized["actions"] = [action.model_dump() for action in actions]
        field_languages["localized.actions"] = actions_lang
        if not isinstance(data.get("action_counts"), dict) or "actions" not in data["action_counts"]:
            raise DomainError("service_unavailable")
        data["action_counts"]["actions"] = len(actions)
        modified.append("actions")
    try:
        RulesProvider._schema(loaded["schema"]).validate(data)
    except SchemaError:
        raise DomainError("validation_error") from None
    except DomainError:
        raise
    except Exception:
        raise DomainError("service_unavailable") from None
    sources = [deepcopy(source) for source in loaded["sources"] if source["lang"] == source_lang]
    for source in sources:
        source["modifications"] = "Codex overrides: " + ", ".join(sorted(modified)) if modified else None
    return {"ref": loaded["reference"]["ref"], "edition_id": loaded["reference"]["edition_id"],
            "data": data, "localized": localized, "content_lang": source_lang,
            "field_content_lang": field_languages, "sources": sources}
