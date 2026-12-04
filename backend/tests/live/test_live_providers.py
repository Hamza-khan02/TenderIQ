"""LIVE provider tests: real model calls, real tokens, real cost. Never faked.

Run with DG_LIVE_TESTS=1. Each provider runs only when its credentials are present:

  provider            needs                                   model (override)
  Gemini              GEMINI_API_KEY or GOOGLE_API_KEY        LIVE_GEMINI_MODEL      (gemini/gemini-2.5-flash)
  OpenRouter          OPENROUTER_API_KEY                      LIVE_OPENROUTER_MODEL  (openrouter/google/gemini-2.5-flash)
  Anthropic/LiteLLM   ANTHROPIC_API_KEY                       LIVE_ANTHROPIC_MODEL   (anthropic/claude-haiku-5-5)
  Ollama              reachable server + LIVE_OLLAMA_MODEL    e.g. ollama_chat/qwen2.5:3b
  LiteLLM Gateway     LITELLM_PROXY_API_BASE/_KEY + LIVE_GATEWAY_MODEL   e.g. litellm_proxy/dgmarket-default
  Claude (native SDK) ANTHROPIC_API_KEY                       DG_MODEL (claude-opus-5-5)
"""
import os

import pytest

from app.config import get_config, has_claude_credentials
from app.extraction.cpv import SCHEMA, cpv_table
from app.extraction.pipeline import process
from app.llm.cache import ResponseCache
from app.llm.litellm_client import LiteLLMClient
from app.llm.litellm_support import model_status

pytestmark = [pytest.mark.live, pytest.mark.gold,
              pytest.mark.skipif(os.environ.get("DG_LIVE_TESTS") != "1",
                                 reason="live provider calls cost money: set DG_LIVE_TESTS=1")]

PROVIDERS = {
    "gemini": os.environ.get("LIVE_GEMINI_MODEL", "gemini/gemini-2.5-flash"),
    "openrouter": os.environ.get("LIVE_OPENROUTER_MODEL", "openrouter/google/gemini-2.5-flash"),
    "anthropic": os.environ.get("LIVE_ANTHROPIC_MODEL", "anthropic/claude-haiku-5-5"),
    "ollama": os.environ.get("LIVE_OLLAMA_MODEL", ""),
    "gateway": os.environ.get("LIVE_GATEWAY_MODEL", ""),
}


def ready_model(provider: str) -> str:
    model = PROVIDERS[provider]
    if not model:
        pytest.skip(f"set LIVE_{provider.upper()}_MODEL to run the {provider} live test")
    status = model_status(model, "primary")
    if not status.ready:
        pytest.skip(f"{model}: {status.reason}")
    return model


def live_client(model):
    return LiteLLMClient(models=[model], cache=ResponseCache(None, enabled=False))


@pytest.fixture(autouse=True)
def online(monkeypatch):
    monkeypatch.setattr(get_config(), "offline", False)


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_structured_json_answer(provider):
    model = ready_model(provider)
    llm = live_client(model)
    answer = llm.complete_json(
        "You classify public tenders with EU CPV 2008 codes (8 digits).",
        "Tender: construction and resurfacing of a district road, 4.2 km, bituminous paving.", SCHEMA)
    assert isinstance(answer["cpv_codes"], list) and answer["cpv_codes"], answer
    assert llm.usage.calls >= 1 and llm.usage.models == [model]
    print(f"\n{model}: {answer} | usage {llm.usage.as_dict()}")


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_pipeline_cpv_with_evidence_and_schema_checks(provider, gold_records, offline_settings):
    model = ready_model(provider)
    raw = next(r for r in gold_records if r.raw.script_name == "in_ireps_spn").raw
    outcome = process(raw, "litellm", settings=offline_settings, llm=live_client(model))
    reasons = {f.reason for f in outcome.result.flags}
    assert "llm_unavailable" not in reasons, [f.as_dict() for f in outcome.result.flags if f.reason == "llm_unavailable"]
    assert outcome.usage.calls >= 1
    codes = [c["cpv_code"] for c in outcome.result.record["cpvs"]]
    assert codes and all(code in cpv_table() for code in codes)        # master-list check still enforced
    assert outcome.to_api()["field_count"] == 72
    print(f"\n{model}: status={outcome.status} cpvs={codes} ai_fields={outcome.ai_fields} usage={outcome.usage.as_dict()}")


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_translation_of_non_english_notice(provider, gold_records, offline_settings):
    model = ready_model(provider)
    loaded = next(r for r in gold_records if r.raw.script_name == "eu_tedeuropa_spn"
                  and (r.gold.get("main_language") or "EN") != "EN")
    outcome = process(loaded.raw, "litellm", settings=offline_settings, llm=live_client(model))
    reasons = {f.reason for f in outcome.result.flags}
    assert "llm_unavailable" not in reasons and "needs_translation" not in reasons
    print(f"\n{model}: notice_title={outcome.result.record['notice_title']!r} (gold: {loaded.gold.get('notice_title')!r})")


def test_native_claude_sdk_still_works(gold_records, offline_settings):
    if not has_claude_credentials():
        pytest.skip("ANTHROPIC_API_KEY not set")
    raw = next(r for r in gold_records if r.raw.script_name == "in_ireps_spn").raw
    outcome = process(raw, "claude", settings=offline_settings)
    assert "llm_unavailable" not in {f.reason for f in outcome.result.flags}
    assert outcome.usage.calls >= 1
