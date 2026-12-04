"""Turn the client's JSON Schema fragments into schemas Claude structured outputs accept.

Structured outputs support types, ``enum``, ``const``, ``anyOf``, ``properties``/``items``
and require ``additionalProperties: false`` on every object. They do not support string
length, numeric range or ``pattern`` constraints, and ``$ref`` must resolve inside the
schema. We resolve refs against the client schema, keep only the supported keywords and
make every value nullable (so the model can say "not stated"). The engine's own
``validate_record`` enforces the full client schema afterwards, so nothing is lost.
"""
from __future__ import annotations

from copy import deepcopy

from ..engine import load_schema

_KEEP = {"type", "enum", "const", "anyOf", "properties", "items", "required", "description"}


def _resolve(node: dict, defs: dict) -> dict:
    ref = node.get("$ref")
    if not ref:
        return node
    name = ref.rsplit("/", 1)[-1]
    merged = deepcopy(defs.get(name, {}))
    merged.update({k: v for k, v in node.items() if k != "$ref"})
    return merged


def simplify(node, defs: dict | None = None, depth: int = 0):
    """Recursively strip unsupported keywords and resolve ``$ref``."""
    if defs is None:
        defs = load_schema()["$defs"]
    if not isinstance(node, dict):
        return node
    if depth > 12:
        return {"type": ["string", "number", "boolean", "null"]}
    node = _resolve(node, defs)
    out: dict = {}
    for key, value in node.items():
        if key not in _KEEP:
            continue
        if key == "anyOf":
            out[key] = [simplify(v, defs, depth + 1) for v in value]
        elif key == "properties":
            out[key] = {name: simplify(v, defs, depth + 1) for name, v in value.items()}
        elif key == "items":
            out[key] = simplify(value, defs, depth + 1)
        else:
            out[key] = deepcopy(value)
    if out.get("type") == "object" or "properties" in out:
        out["type"] = "object"
        out.setdefault("properties", {})
        out["required"] = list(out["properties"].keys())
        out["additionalProperties"] = False
    if not out:
        out = {"type": ["string", "number", "boolean", "null"]}
    return out


def nullable(node: dict) -> dict:
    """Allow ``null`` in addition to whatever ``node`` allows."""
    if not node:
        return {"type": ["string", "number", "boolean", "null"]}
    if "anyOf" in node:
        if any(o.get("type") == "null" for o in node["anyOf"] if isinstance(o, dict)):
            return node
        return {**node, "anyOf": [*node["anyOf"], {"type": "null"}]}
    if "enum" in node:
        values = list(node["enum"])
        if None not in values:
            values.append(None)
        rest = {k: v for k, v in node.items() if k not in ("enum", "type")}
        return {**rest, "enum": values}
    typ = node.get("type")
    if isinstance(typ, str):
        if typ == "null":
            return node
        if typ in ("object", "array"):
            return {"anyOf": [node, {"type": "null"}]}
        return {**node, "type": [typ, "null"]}
    if isinstance(typ, list):
        return node if "null" in typ else {**node, "type": [*typ, "null"]}
    return {"anyOf": [node, {"type": "null"}]}


def field_answer_schema(field_specs: dict[str, dict]) -> dict:
    """``{"fields": {name: {"value": <nullable spec>, "evidence": string|null}}}`` with every field required."""
    props = {
        name: {
            "type": "object",
            "properties": {
                "value": nullable(simplify(spec)),
                "evidence": {"type": ["string", "null"]},
            },
            "required": ["value", "evidence"],
            "additionalProperties": False,
        }
        for name, spec in field_specs.items()
    }
    return {
        "type": "object",
        "properties": {"fields": {
            "type": "object", "properties": props, "required": list(props), "additionalProperties": False,
        }},
        "required": ["fields"],
        "additionalProperties": False,
    }


def from_engine_output_schema(engine_schema: dict) -> dict:
    """Convert ``tender_extractor.ai.llm_client.output_schema(fields)`` into a structured-output schema."""
    field_props = (engine_schema.get("properties", {}).get("fields", {}).get("properties") or {})
    specs = {name: (spec.get("properties", {}).get("value") or {}) for name, spec in field_props.items()}
    return field_answer_schema(specs)
