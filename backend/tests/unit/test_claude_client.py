import anthropic
import httpx2
import pytest

from app.llm.cache import ResponseCache
from app.llm.claude_client import FALLBACK_BETA, ClaudeLLM, LLMError
from app.llm.usage import Usage, cost_of
from tests.fakes import FakeExtractionClient

SCHEMA = {"type": "object", "properties": {"fields": {"type": "object", "properties": {
    "est_amount": {"type": "object", "properties": {"value": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                                                    "evidence": {"type": ["string", "null"]}},
                   "required": ["value", "evidence"], "additionalProperties": False}},
    "required": ["est_amount"], "additionalProperties": False}}, "required": ["fields"], "additionalProperties": False}


def make(client, tmp_path, **kw):
    return ClaudeLLM(client=client, model="claude-opus-5-5", effort="medium", usage=Usage(),
                     cache=ResponseCache(tmp_path, enabled=kw.pop("cache", False)), **kw)


def test_request_shape(tmp_path):
    client = FakeExtractionClient({"est_amount": (1200.0, "Rs. 1200")})
    llm = make(client, tmp_path)
    answer = llm.complete_json("system", "user", SCHEMA)
    assert answer["fields"]["est_amount"]["value"] == 1200.0
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert call["output_config"]["effort"] == "medium"
    assert call["cache_control"] == {"type": "ephemeral"}
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    assert "thinking" not in call and "temperature" not in call
    assert llm.usage.calls == 1 and llm.usage.cost_usd == pytest.approx(cost_of("claude-opus-5-5", 1000, 200))


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_bad_stop_reasons_raise(tmp_path, stop):
    with pytest.raises(LLMError):
        make(FakeExtractionClient(stop_reason=stop), tmp_path).complete_json("s", "u", SCHEMA)


def test_invalid_json_raises(tmp_path):
    with pytest.raises(LLMError, match="invalid JSON"):
        make(FakeExtractionClient(raw_text="not json"), tmp_path).complete_json("s", "u", SCHEMA)


def test_connection_error_is_wrapped(tmp_path):
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(LLMError, match="network"):
        make(FakeExtractionClient(error=error), tmp_path).complete_json("s", "u", SCHEMA)


def test_disk_cache_avoids_second_call(tmp_path):
    client = FakeExtractionClient({"est_amount": (5.0, "5")})
    llm = make(client, tmp_path, cache=True)
    first = llm.complete_json("s", "u", SCHEMA)
    second = llm.complete_json("s", "u", SCHEMA)
    assert first == second and len(client.calls) == 1
    assert llm.usage.cached_calls == 1


def test_engine_protocol_extract(tmp_path):
    from tender_extractor.ai.llm_client import output_schema
    client = FakeExtractionClient({"est_amount": (10.0, "10")})
    answer = make(client, tmp_path).extract("prompt", output_schema(("est_amount",)))
    assert answer["fields"]["est_amount"]["value"] == 10.0
    sent = client.calls[0]["output_config"]["format"]["schema"]
    assert "$ref" not in str(sent)
