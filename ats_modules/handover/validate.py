"""Stdlib validation of a handover against contracts/handover.v1.json (no jsonschema dependency).

Only the JSON Schema keywords the contract uses are implemented; an unknown keyword in the
schema is rejected so a future schema cannot silently be checked less strictly than it reads.
"""
from __future__ import annotations

import json
import re

from .schema import SCHEMA_FILES, VERSION, HandoverError, load_schema, parse_time

KEYWORDS = {"$schema", "$id", "$defs", "$ref", "version", "title", "description", "x-max-json-chars",
            "type", "required", "properties", "additionalProperties", "items", "enum", "const",
            "pattern", "format", "minLength", "maxLength", "maxItems", "minimum", "anyOf"}
MAX_ERRORS = 20
TYPES = {"object": dict, "array": list, "string": str, "integer": int}

# from_version -> (to_version, function). A function takes a handover dict and returns a new one.
MIGRATIONS = {}


def register_migration(from_version, to_version, function):
    """Hook for a future ats.handover.v2: register how a v1 handover is upgraded."""
    MIGRATIONS[from_version] = (to_version, function)


def upgrade(handover):
    """Return the handover in the newest known version, applying registered migrations in order.

    An unknown version, or a known one with no path to a supported schema, is rejected.
    """
    if not isinstance(handover, dict):
        raise HandoverError("handover must be a JSON object")
    seen = []
    while True:
        version = handover.get("handover_version")
        if version in SCHEMA_FILES and version not in MIGRATIONS:
            return handover
        if version not in MIGRATIONS or version in seen:
            raise HandoverError(f"unsupported handover_version: {str(version)[:60]!r}")
        seen.append(version)
        target, function = MIGRATIONS[version]
        handover = function(dict(handover))
        if not isinstance(handover, dict) or handover.get("handover_version") != target:
            raise HandoverError(f"migration from {version} did not produce {target}")


def _resolve(schema, root):
    ref = schema.get("$ref")
    if ref is None:
        return schema
    if not ref.startswith("#/$defs/") or ref[8:] not in root.get("$defs", {}):
        raise HandoverError(f"schema has an unknown reference: {ref}")
    return root["$defs"][ref[8:]]


def _check(value, schema, root, path, errors):
    if len(errors) >= MAX_ERRORS:
        return
    schema = _resolve(schema, root)
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise HandoverError("schema uses unsupported keyword(s): " + ", ".join(sorted(unknown)))

    def fail(message):
        if len(errors) < MAX_ERRORS:
            errors.append(f"{path or '$'}: {message}")

    kind = schema.get("type")
    if kind and not (isinstance(value, TYPES[kind]) and not isinstance(value, bool)):
        return fail(f"expected {kind}, got {type(value).__name__}")
    if "const" in schema and value != schema["const"]:
        return fail(f"must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        return fail("must be one of " + ", ".join(map(repr, schema["enum"])))
    if isinstance(value, int) and "minimum" in schema and value < schema["minimum"]:
        fail(f"must be at least {schema['minimum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or not value.strip() and schema.get("minLength"):
            fail("must not be empty")
        if len(value) > schema.get("maxLength", len(value)):
            fail(f"too long ({len(value)} > {schema['maxLength']} characters)")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            fail("has an invalid format")
        if schema.get("format") == "date-time":
            if parse_time(value) is None:
                fail("must be an ISO 8601 date-time with a UTC offset (e.g. 2026-12-21T09:00:00+00:00)")
    if isinstance(value, list):
        if len(value) > schema.get("maxItems", len(value)):
            fail(f"too many items ({len(value)} > {schema['maxItems']})")
        for index, item in enumerate(value):
            _check(item, schema.get("items", {}), root, f"{path}[{index}]", errors)
    if isinstance(value, dict):
        for name in schema.get("required", ()):
            if name not in value:
                fail(f"missing required field {name!r}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for name in sorted(set(value) - set(properties)):
                fail(f"unknown field {str(name)[:40]!r}")
        extra = schema.get("additionalProperties")
        for name, item in value.items():
            if name in properties:
                _check(item, properties[name], root, f"{path}.{name}" if path else name, errors)
            elif isinstance(extra, dict):
                _check(item, extra, root, f"{path}.{name}" if path else name, errors)
        if "anyOf" in schema:
            options = []
            for option in schema["anyOf"]:
                found = []
                _check(value, option, root, path, found)
                options.append(found)
            if all(options):
                fail("must satisfy one of: " + " | ".join(o[0].split(": ", 1)[-1] for o in options))


def validate(handover):
    """List of problems (empty = valid). Never raises for a bad handover, only for a broken schema."""
    if not isinstance(handover, dict):
        return ["$: handover must be a JSON object"]
    version = handover.get("handover_version")
    if version not in SCHEMA_FILES:
        return [f"handover_version: unsupported version {str(version)[:60]!r} "
                f"(supported: {', '.join(sorted(SCHEMA_FILES))}; upgrade() applies registered migrations)"]
    schema = load_schema(version)
    errors = []
    _check(handover, schema, schema, "", errors)
    limit = schema.get("x-max-json-chars")
    if limit and not errors:
        size = len(json.dumps(handover, ensure_ascii=False))
        if size > limit:
            errors.append(f"$: handover too large ({size} > {limit} characters); summarise, do not paste files")
    return errors


def check(handover):
    """Upgrade and validate; return the usable handover or raise HandoverError listing the problems."""
    handover = upgrade(handover)
    problems = validate(handover)
    if problems:
        raise HandoverError("invalid handover: " + "; ".join(problems))
    return handover


__all__ = ["validate", "check", "upgrade", "register_migration", "MIGRATIONS", "VERSION"]
