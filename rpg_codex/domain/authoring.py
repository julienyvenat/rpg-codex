"""Write errors an AI can act on (CDC « Créer un univers par chat », lot 0, UC-5).

Details name the field path, a stable issue code and a fix hint. They are built from the schema and from our own
validator messages only: never from a value supplied by the caller nor from stored lore."""
from __future__ import annotations

from pydantic import ValidationError

from .repository import detail
from .schemas import DATA_SCHEMAS

MAX_DETAILS = 20
# Pydantic messages that quote the caller's input are rewritten from the schema side.
QUOTING_TYPES = {"union_tag_invalid": "Unknown type: use one of the entity types listed by get_authoring_schema.",
                 "union_tag_not_found": "Missing 'type': it selects the schema of the element (location, npc, race…)."}


def _path(location):
    # Drop pydantic's internal union/validator labels and the `type` tag of the entity union; keep fields and indexes.
    kept = []
    for part in location:
        if isinstance(part, str) and ("[" in part or "(" in part):
            continue
        if kept and kept[-1] == "entity" and part in DATA_SCHEMAS:
            continue
        kept.append(str(part))
    return ".".join(kept)


def validation_details(error: ValidationError, *, prefix=""):
    values = []
    for item in error.errors(include_url=False, include_input=False, include_context=False):
        issue = item["type"]
        message = QUOTING_TYPES.get(issue, item["msg"])
        if issue == "value_error" and message.startswith("Value error, "):
            message = message[len("Value error, "):]
        path = _path(item["loc"])
        values.append(detail(".".join(part for part in (prefix, path) if part), issue, message))
        if len(values) == MAX_DETAILS:
            break
    return values


def schema_details(validator, arguments):
    """Fallback for arguments rejected by the published JSON schema before pydantic sees them."""
    values = []
    for error in sorted(validator.iter_errors(arguments), key=lambda value: list(map(str, value.absolute_path))):
        path = ".".join(str(part) for part in error.absolute_path)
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
