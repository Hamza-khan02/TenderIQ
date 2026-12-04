"""LiteLLM error handling and fallbacks against REAL endpoints - no fake responses.

* local (always run): connections to closed local ports go through LiteLLM's real Ollama and
  LiteLLM-Gateway transports and fail for real;
* network (DG_NETWORK_TESTS=1): real requests to Gemini, OpenRouter and Anthropic with
  deliberately invalid keys; the providers' real error responses must map to ``auth``;
* gateway (LITELLM_TEST_GATEWAY_URL + LITELLM_TEST_GATEWAY_KEY): requests through a running
  LiteLLM Gateway to an alias whose upstream is unavailable.
"""
import os

import pytest

from app.config import get_config
from app.extraction.cpv import SCHEMA
from app.extraction.pipeline import process
from app.llm.cache import ResponseCache
from app.llm.claude_client import LLMError
from app.llm.litellm_client import LiteLLMClient, ProviderError

CLOSED = "http://127.0.0.1:9"          # discard port: nothing listens there


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(get_config(), "litellm_num_retries", 0)
    monkeypatch.setattr(get_config(), "litellm_timeout", 30.0)


def real_client(models):
    return LiteLLMClient(models=models, cache=ResponseCache(None, enabled=False))


def attempt(model):
    with pytest.raises(ProviderError) as err:
        real_client([model])._call_model(model, "Classify.", "Road construction works", SCHEMA, 100)
    return err.value


def test_ollama_unreachable_is_reported(monkeypatch):
    monkeypatch.setenv("OLLAMA_API_BASE", CLOSED)
    assert attempt("ollama_chat/llama3.1").kind == "unreachable"


def test_gateway_unreachable_is_reported(monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", CLOSED)
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "sk-test")
    assert attempt("litellm_proxy/dgmarket-default").kind == "unreachable"


@pytest.mark.gold
def test_real_fallback_chain_and_pipeline(monkeypatch, gold_records, offline_settings):
    monkeypatch.setenv("OLLAMA_API_BASE", CLOSED)
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", CLOSED)
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "sk-test")
    models = ["ollama_chat/llama3.1", "litellm_proxy/dgmarket-default"]
    llm = real_client(models)
    with pytest.raises(LLMError) as err:
        llm.complete_json("Classify.", "Road works", SCHEMA)
    text = str(err.value)
    assert text.index(models[0]) < text.index(models[1])
    assert llm.usage.failed_calls == 2 and llm.usage.calls == 0

    raw = next(r for r in gold_records if r.raw.script_name == "in_ireps_spn").raw
    outcome = process(raw, "litellm", settings=offline_settings, llm=real_client(models))
    reasons = {f.reason for f in outcome.result.flags}
    assert "llm_unavailable" in reasons and outcome.status == "review"
    assert outcome.to_api()["field_count"] == 72                    # the record is still produced


network = pytest.mark.skipif(os.environ.get("DG_NETWORK_TESTS") != "1",
                             reason="set DG_NETWORK_TESTS=1 to send invalid-key requests to real providers")


@network
@pytest.mark.parametrize("model,key_var", [
    ("gemini/gemini-2.5-flash", "GEMINI_API_KEY"),
    ("openrouter/google/gemini-2.5-flash", "OPENROUTER_API_KEY"),
    ("anthropic/claude-haiku-5-5", "ANTHROPIC_API_KEY"),
])
def test_invalid_key_is_auth_error(monkeypatch, model, key_var):
    monkeypatch.setenv(key_var, "invalid-key-for-dgmarket-tests")
    if key_var == "GEMINI_API_KEY":
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert attempt(model).kind == "auth"


gateway = pytest.mark.skipif(not (os.environ.get("LITELLM_TEST_GATEWAY_URL") and os.environ.get("LITELLM_TEST_GATEWAY_KEY")),
                             reason="set LITELLM_TEST_GATEWAY_URL/KEY to test against a running LiteLLM Gateway")


@gateway
def test_gateway_routes_and_maps_errors(monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", os.environ["LITELLM_TEST_GATEWAY_URL"])
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", os.environ["LITELLM_TEST_GATEWAY_KEY"])
    assert attempt("litellm_proxy/no-such-alias-for-tests").kind == "rejected"
    alias = os.environ.get("LITELLM_TEST_GATEWAY_FAILING_ALIAS")
    if alias:
        assert attempt(f"litellm_proxy/{alias}").kind in ("auth", "unreachable")
