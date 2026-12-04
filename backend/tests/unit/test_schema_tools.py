from tender_extractor.ai.llm_client import AI_FIELDS, output_schema

from app.engine import load_schema
from app.llm.schema_tools import field_answer_schema, from_engine_output_schema, nullable, simplify

UNSUPPORTED = {"$ref", "pattern", "minLength", "maxLength", "format", "minItems", "maximum", "minimum", "not"}


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def test_engine_output_schema_becomes_structured_output_compatible():
    schema = from_engine_output_schema(output_schema(AI_FIELDS))
    for node in walk(schema):
        assert not (UNSUPPORTED & set(node)), node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
    assert set(schema["properties"]["fields"]["properties"]) == set(AI_FIELDS)


def test_ref_is_resolved_and_value_is_nullable():
    props = load_schema()["$defs"]["tender"]["properties"]
    simple = simplify(props["est_amount"])          # $ref Budget -> anyOf null/number
    assert "anyOf" in simple
    value = field_answer_schema({"est_amount": props["est_amount"]})["properties"]["fields"]["properties"]["est_amount"]
    assert {"type": "null"} in value["properties"]["value"]["anyOf"]


def test_nullable_variants():
    assert nullable({"type": "string"}) == {"type": ["string", "null"]}
    assert None in nullable({"enum": ["A", "B"]})["enum"]
    assert nullable({"anyOf": [{"type": "string"}]})["anyOf"][-1] == {"type": "null"}


def test_enum_kept_for_contract_type():
    props = load_schema()["$defs"]["tender"]["properties"]
    simple = simplify(props["notice_contract_type"])
    enums = [o.get("enum") for o in simple["anyOf"] if o.get("enum")]
    assert enums and "Works" in enums[0]
