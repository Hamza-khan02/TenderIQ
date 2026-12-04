"""Logic tests for the LiteLLM client: request shape, JSON handling, fallback order, error mapping.

These inject a ``completion`` function to drive specific branches (e.g. "first model rate
limited, second answers"). They test this project's code paths only - they are NOT evidence
that any provider works. Real-endpoint behaviour is covered in tests/integration and
tests/live (which run against real providers when credentials are available).
"""
from types import SimpleNamespace

import litellm
import pytest

from app.config import get_config
from app.llm.cache import ResponseCache
from app.llm.claude_client import LLMError
from app.llm.litellm_client import LiteLLMClient, check_shape, parse_json_text, scrub, to_provider_error
from app.llm.litellm_support import json_mode_for

SCHEMA = {"type": "object", "properties": {"cpv_codes": {"type": "array", "items": {"type": "string"}},
                                           "reason": {"type": "string"}},
          "required": ["cpv_codes", "reason"], "additionalProperties": False}


def response(text, finish="stop", inp=100, out=20):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)],
                           usage=SimpleNamespace(prompt_tokens=inp, completion_tokens=out, prompt_tokens_details=None),
                           model="x")


class Script:
    """Returns/raises the scripted items in order and records every request."""

    def __init__(self, *items):
        self.items, self.calls = list(items), []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client(models, script, **kw):
    return LiteLLMClient(models=models, completion=script, cache=ResponseCache(None, enabled=False), **kw)


@pytest.fixture(autouse=True)
def no_retries(monkeypatch):
    monkeypatch.setattr(get_config(), "litellm_num_retries", 0)


def test_json_schema_request_shape():
    script = Script(response('{"cpv_codes": ["45233120"], "reason": "road"}'))
    data = client(["gemini/gemini-2.5-flash"], script).complete_json("sys", "user", SCHEMA)
    assert data["cpv_codes"] == ["45233120"]
    call = script.calls[0]
    assert call["model"] == "gemini/gemini-2.5-flash"
    assert call["response_format"]["type"] == "json_schema"
    assert call["response_format"]["json_schema"]["schema"] == SCHEMA
    assert call["messages"][0] == {"role": "system", "content": "sys"}
    assert "temperature" not in call and "api_key" not in call


def test_json_object_mode_puts_schema_in_prompt():
    script = Script(response('```json\n{"cpv_codes": [], "reason": "none"}\n```'))
    data = client(["openrouter/x/y"], script, json_mode="json_object").complete_json("sys", "user", SCHEMA)
    assert data == {"cpv_codes": [], "reason": "none"}
    call = script.calls[0]
    assert call["response_format"] == {"type": "json_object"}
    assert '"cpv_codes"' in call["messages"][0]["content"]


def test_fallback_order_and_usage():
    rate_limited = litellm.exceptions.RateLimitError("slow down", "gemini", "gemini-2.5-flash")
    script = Script(rate_limited, response('{"cpv_codes": ["45000000"], "reason": "ok"}'))
    llm = client(["gemini/gemini-2.5-flash", "openrouter/google/gemini-2.5-flash"], script)
    assert llm.complete_json("s", "u", SCHEMA)["cpv_codes"] == ["45000000"]
    assert [c["model"] for c in script.calls] == ["gemini/gemini-2.5-flash", "openrouter/google/gemini-2.5-flash"]
    usage = llm.usage.as_dict()
    assert usage["failed_calls"] == 1 and usage["calls"] == 1
    assert usage["models"] == ["openrouter/google/gemini-2.5-flash"]


def test_all_models_fail_lists_every_failure():
    auth = litellm.exceptions.AuthenticationError("bad key sk-abcdefghijklmnop", "anthropic", "claude")
    down = litellm.exceptions.APIConnectionError("refused", "ollama_chat", "llama3.1")
    llm = client(["anthropic/claude-haiku-5-5", "ollama_chat/llama3.1"], Script(auth, down))
    with pytest.raises(LLMError) as err:
        llm.complete_json("s", "u", SCHEMA)
    text = str(err.value)
    assert text.index("anthropic/claude-haiku-5-5") < text.index("ollama_chat/llama3.1")
    assert "authentication failed" in text and "unreachable" in text
    assert "sk-abcdefghijklmnop" not in text                      # credentials are scrubbed


def test_schema_rejection_degrades_to_json_mode_once():
    rejected = litellm.exceptions.BadRequestError("unsupported schema keyword", "gemini-2.5-flash", "gemini")
    script = Script(rejected, response('{"cpv_codes": ["1"], "reason": "r"}'))
    data = client(["gemini/gemini-2.5-flash"], script).complete_json("s", "u", SCHEMA)
    assert data["cpv_codes"] == ["1"]
    assert script.calls[0]["response_format"]["type"] == "json_schema"
    assert script.calls[1]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("bad", [response("not json at all"), response('{"reason": "no codes"}'),
                                 response('{"cpv_codes": []}', finish="length")])
def test_invalid_output_moves_to_next_model(bad):
    script = Script(bad, response('{"cpv_codes": ["2"], "reason": "r"}'))
    data = client(["gemini/a", "gemini/b"], script).complete_json("s", "u", SCHEMA)
    assert data["cpv_codes"] == ["2"] and len(script.calls) == 2


def test_gateway_passes_base_and_key(monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://gateway.local:4000")
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "sk-virtual-key")
    script = Script(response('{"cpv_codes": [], "reason": "r"}'))
    client(["litellm_proxy/dgmarket-default"], script).complete_json("s", "u", SCHEMA)
    call = script.calls[0]
    assert call["api_base"] == "http://gateway.local:4000" and call["api_key"] == "sk-virtual-key"
    assert call["response_format"] == {"type": "json_object"}           # alias capabilities unknown


def test_unknown_price_marks_cost_not_estimated():
    script = Script(response('{"cpv_codes": [], "reason": "r"}'))
    llm = client(["litellm_proxy/alias"], script)
    llm.complete_json("s", "u", SCHEMA)
    assert llm.usage.as_dict()["cost_estimated"] is False


def test_engine_protocol_extract():
    from tender_extractor.ai.llm_client import output_schema
    script = Script(response('{"fields": {"est_amount": {"value": 10, "evidence": "10"}}}'))
    answer = client(["gemini/gemini-2.5-flash"], script).extract("prompt", output_schema(("est_amount",)))
    assert answer["fields"]["est_amount"]["value"] == 10
    assert "$ref" not in str(script.calls[0]["response_format"])


def test_helpers():
    assert parse_json_text('Here: {"a": 1} thanks') == {"a": 1}
    assert check_shape([], SCHEMA) == "answer is not a JSON object"
    assert check_shape({"cpv_codes": "x", "reason": "r"}, SCHEMA) == "'cpv_codes' is not a list"
    assert "[redacted]" in scrub("key AIzaSyA1234567890abcdefghijk leaked")
    assert json_mode_for("ollama_chat/llama3.1") == "json_schema"
    assert json_mode_for("litellm_proxy/a") == "json_object"
    ctx = litellm.exceptions.ContextWindowExceededError("too long", "m", "p")
    assert to_provider_error("m", ctx).kind == "context"


def test_no_models_is_an_error():
    with pytest.raises(LLMError):
        LiteLLMClient(models=[], completion=Script())
