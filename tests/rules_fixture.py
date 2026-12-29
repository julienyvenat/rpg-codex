"""Server-side test provider; production uses the bounded HTTP RulesProvider."""
from copy import deepcopy

from rpg_codex.core.rules import OPTION_TYPES
from rpg_codex.domain.repository import DomainError


class RulesFixture:
    def __init__(self):
        self.calls = []
        self.unavailable = False
        self.arrived = []  # éditions publiées depuis par rpg-rules : {id, name, system_id, system_name}

    def check_ref(self, edition_id, ref, *, types=OPTION_TYPES):
        self.calls.append({"check": ref, "edition_id": edition_id})
        if self.unavailable:
            raise DomainError("service_unavailable")
        if ref.endswith("/missing") or ref.split("/", 1)[0] not in types or edition_id != "dnd5e-srd-5.2.1":
            raise DomainError("validation_error")
        return True

    def editions(self, lang="fr"):
        if self.unavailable:
            raise DomainError("service_unavailable")
        return {"items": [{"id": "dnd5e-srd-5.2.1", "name": "SRD 5.2.1", "text_only": False, "system_id": "dnd5e"},
                          {"id": "text-only", "name": "Texte seul", "text_only": True, "system_id": "text-only"},
                          *({"id": row["id"], "name": row["name"], "text_only": False, "system_id": row["system_id"]}
                            for row in self.arrived)]}

    def systems(self, lang="fr"):
        if self.unavailable:
            raise DomainError("service_unavailable")
        return {"dnd5e": "Fifth Edition (SRD)", "text-only": "Texte seul",
                **{row["system_id"]: row["system_name"] for row in self.arrived}}

    BASE_TABLES = [{"id": "random_table/trinkets", "name": "Trinkets", "category": "other", "origin": "rules", "status": "validated",
                    "dice": {"count": 1, "faces": 100}, "rows": 100},
                   {"id": "random_table/treasure", "name": "Treasure", "category": "loot", "origin": "rules", "status": "proposed",
                    "rows": 6}]

    def base_random_tables(self, edition_id, lang="en"):
        self.calls.append({"base_tables": edition_id, "lang": lang})
        if self.unavailable:
            raise DomainError("service_unavailable")
        return {"items": deepcopy(self.BASE_TABLES), "lang": lang}

    def roll_table(self, edition_id, action, lang="en"):
        """Tirage factice : la première ligne, ou `table_empty` pour une table sans ligne ; garde l'action reçue."""
        self.calls.append({"roll_table": edition_id, "action": deepcopy(action), "lang": lang})
        if self.unavailable:
            raise DomainError("service_unavailable")
        table = action["table"]
        if not table["rows"]:
            return {"outcome": "gm_referral", "referral": {"reason": "table_empty", "table": table["id"], "rules": []}}
        row = table["rows"][0]
        step = {"table": table["id"], "name": table["name"].get(lang) or next(iter(table["name"].values())), "category": table["category"],
                "origin": table["origin"], "status": table["status"], "die": {"faces": 6, "value": 1}, "chosen": False,
                "eligible": len(table["rows"]), "filtered": [], "row": {"table": table["id"], "row": row["id"], "label": (row.get("label") or {}).get(lang)}}
        return {"outcome": "effects", "effects": [{"brick": "outcome.table_roll", "table": table["id"], "steps": [step],
                                                   "result": step["row"], "context": {"party": action.get("party"), "seed": action.get("seed")}}]}

    def load(self, reference):
        self.calls.append(deepcopy(reference))
        if self.unavailable:
            raise DomainError("service_unavailable")
        type, slug = reference["ref"].removeprefix("rules:").split("/", 1)
        if slug == "missing":
            raise DomainError("validation_error")
        if type == "monster":
            data = {"hp": {"average": 11, "formula": "2d8 + 2"}, "damage_resistances": [], "action_counts": {"actions": 1}}
            schema = {"type": "object", "additionalProperties": False, "required": ["hp", "damage_resistances", "action_counts"], "properties": {
                "hp": {"type": "object", "properties": {"average": {"type": "integer", "minimum": 1}, "formula": {"type": "string"}}, "required": ["average", "formula"], "additionalProperties": False},
                "damage_resistances": {"type": "array", "items": {"enum": ["fire", "cold", "poison"]}},
                "action_counts": {"type": "object", "properties": {"actions": {"type": "integer", "minimum": 0}}, "required": ["actions"], "additionalProperties": False}}}
        else:
            data = {"category": "adventuring_gear"} if type == "equipment" else {"item_type": "wondrous_item"}
            schema = {"type": "object", "properties": {key: {"type": "string"} for key in data}, "required": list(data), "additionalProperties": False}
        entities = {lang: {"id": type+"/"+slug, "type": type, "edition_id": reference["edition_id"], "name": slug,
                    "data": deepcopy(data), "localized": {"hp": "11", "resistances": "None", "actions": [{"name": "Bite", "text_md": "Original bite."}]}} for lang in ("en", "fr")}
        sources = [{"ref": reference["ref"], "edition_id": reference["edition_id"], "lang": lang, "license": "CC-BY-4.0",
                    "attribution": "Original legal text "+lang, "modifications": None} for lang in ("en", "fr")]
        return {"reference": deepcopy(reference), "schema": schema, "entities": entities, "sources": sources}
