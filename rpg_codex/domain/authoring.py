"""Write errors an AI can act on (CDC « Créer un univers par chat », lot 0, UC-5).

Details name the field path, a stable issue code and a fix hint. They are built from the schema and from our own
validator messages only: never from a value supplied by the caller nor from stored lore."""
from __future__ import annotations

from functools import lru_cache

from pydantic import ValidationError

from .repository import detail
from .schemas import (DATA_SCHEMAS, EntityCreate, EntityPatch, RelationCreate, RelationPatch, ReorderRequest, Source,
                      UniverseCreate, UniversePatch)

MAX_DETAILS = 20
# Pydantic messages that quote the caller's input are rewritten from the schema side.
QUOTING_TYPES = {"union_tag_invalid": "Unknown type: use one of the entity types listed by get_authoring_schema.",
                 "union_tag_not_found": "Missing 'type': it selects the schema of the element (location, npc, race…).",
                 "extra_forbidden": "Unknown field here. The allowed fields are listed by get_authoring_schema."}
ENTITY_FIELDS = frozenset(EntityCreate.model_fields)


def schema_names(schema):
    """Every property name declared in a JSON schema: the only names an error path may repeat."""
    names = set()
    if isinstance(schema, dict):
        names.update(name for name in schema.get("properties", {}) if isinstance(name, str))
        for value in schema.values():
            names |= schema_names(value)
    elif isinstance(schema, list):
        for value in schema:
            names |= schema_names(value)
    return names


@lru_cache(maxsize=1)
def known_names():
    models = (*DATA_SCHEMAS.values(), Source, EntityCreate, EntityPatch, RelationCreate, RelationPatch, UniverseCreate,
              UniversePatch, ReorderRequest)
    return frozenset().union(*(schema_names(model.model_json_schema()) for model in models))


def _path(location, issue, title, known):
    """Field path of an error, without anything the caller chose: dict keys outside the schema end the path."""
    kept = []
    for part in location:
        if isinstance(part, str) and ("[" in part or "(" in part):
            continue  # pydantic's internal union/validator labels
        if kept and kept[-1] == "entity" and part in DATA_SCHEMAS:
            continue  # tag of the entity union
        kept.append(part)
    if issue == "extra_forbidden" and kept:
        kept.pop()  # the unknown key itself was chosen by the caller
    # Errors of the typed `data` model surface relative to it when EntityCreate revalidates a stored element.
    if title == "EntityCreate" and location and isinstance(location[0], str) and location[0] not in ENTITY_FIELDS:
        kept.insert(0, "data")
    safe = []
    for part in kept:
        if isinstance(part, int):
            safe.append(str(part))
        elif part in known:
            safe.append(part)
        else:
            break
    return ".".join(safe)


def validation_details(error: ValidationError, *, prefix="", known=()):
    names = known_names() | frozenset(known)
    values = []
    for item in error.errors(include_url=False, include_input=False, include_context=False):
        issue = item["type"]
        message = QUOTING_TYPES.get(issue, item["msg"])
        if issue == "value_error" and message.startswith("Value error, "):
            message = message[len("Value error, "):]
        path = _path(item["loc"], issue, error.title, names)
        values.append(detail(".".join(part for part in (prefix, path) if part), issue, message))
        if len(values) == MAX_DETAILS:
            break
    return values


def schema_details(validator, arguments):
    """Fallback for arguments rejected by the published JSON schema before pydantic sees them."""
    names = known_names() | schema_names(validator.schema)
    values = []
    for error in sorted(validator.iter_errors(arguments), key=lambda value: list(map(str, value.absolute_path))):
        safe = []
        for part in error.absolute_path:
            if not isinstance(part, int) and part not in names:
                break  # a key chosen by the caller ends the path
            safe.append(str(part))
        path = ".".join(safe)
        keyword = error.validator
        if keyword == "additionalProperties":
            allowed = sorted(error.schema.get("properties", {}))
            message = "Unknown field. Allowed fields here: " + ", ".join(allowed) + "." if allowed else "No extra field allowed here."
        elif keyword == "required":
            missing = [name for name in error.validator_value if isinstance(error.instance, dict) and name not in error.instance]
            message = "Missing required field(s): " + ", ".join(missing) + "."
        elif keyword in ("type", "enum", "const", "pattern", "minLength", "maxLength", "minimum", "maximum",
                         "minItems", "maxItems"):
            message = f"Value must satisfy {keyword} = {error.validator_value!r}."
        else:
            message = f"Value does not match the schema ({keyword})."
        values.append(detail(path, keyword, message))
        if len(values) == MAX_DETAILS:
            break
    return values
