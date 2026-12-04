"""Claude adapter that plugs into the engine's ``LLMClient`` protocol.

The engine calls ``extract(prompt, schema)`` and expects
``{"fields": {<field>: {"value": ..., "evidence": "..."}}}``. Every value it gets back is
still put through the engine's evidence check (``validate/evidence.is_supported``) and the
client JSON schema, so the model can only add values that the notice supports.

All API calls go through ``complete_json`` which adds:

* structured outputs (``output_config.format``) so the answer is always parseable JSON;
* prompt caching (top-level ``cache_control``) on the stable system prompt;
* server-side refusal fallback (``fallbacks="default"``);
* a local disk cache keyed on model + prompt + schema (re-runs are free);
* token / cost accounting into a ``Usage`` object.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import anthropic

from ..config import get_config
from .cache import ResponseCache
from .schema_tools import from_engine_output_schema
from .usage import Usage

log = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).parent / "prompts"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    """A Claude call failed in a way the pipeline should record (never crash the batch)."""


def _system(name: str) -> str:
    return (PROMPT_DIR / name).read_text(encoding="utf-8")


_client_singleton: anthropic.Anthropic | None = None


def get_anthropic_client() -> anthropic.Anthropic:
    """One SDK client per process (it is thread-safe and pools connections)."""
    global _client_singleton
    if _client_singleton is None:
        _client_singleton = anthropic.Anthropic(max_retries=3)
    return _client_singleton


class ClaudeLLM:
    """Engine-compatible client. Create one per record so ``usage`` is per record."""

    name = "claude"
    enabled = True

    def __init__(self, client=None, model: str | None = None, effort: str | None = None,
                 usage: Usage | None = None, cache: ResponseCache | None = None):
        cfg = get_config()
        self._client = client
        self.model = model or cfg.model
        self.effort = effort or cfg.extraction_effort
        self.usage = usage if usage is not None else Usage()
        self.cache = cache if cache is not None else ResponseCache(cfg.llm_cache_dir, cfg.llm_cache)

    @property
    def client(self):
        if self._client is None:
            self._client = get_anthropic_client()
        return self._client

    # -- engine protocol -----------------------------------------------------------
    def extract(self, prompt: str, schema: dict) -> dict:
        """Called by the engine's ``apply_llm`` / ``repair_with_llm``."""
        answer = self.complete_json(_system("extract_system.md"), prompt, from_engine_output_schema(schema))
        if not isinstance(answer.get("fields"), dict):
            raise LLMError("answer has no 'fields' object")
        return answer

    # -- generic structured call ----------------------------------------------------
    def complete_json(self, system: str, user: str, schema: dict, *, effort: str | None = None,
                      max_tokens: int = 16000) -> dict:
        effort = effort or self.effort
        key = ResponseCache.key(self.model, effort, system, user, schema)
        cached = self.cache.get(key)
        if cached is not None:
            self.usage.add_cached()
            return cached
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                cache_control={"type": "ephemeral"},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as exc:
            raise LLMError("Claude authentication failed - check ANTHROPIC_API_KEY") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMError("the API key is not allowed to use this model") from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"model {self.model!r} not found") from exc
        except anthropic.BadRequestError as exc:
            raise LLMError(f"Claude rejected the request: {exc.message}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Claude rate limit reached after retries") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Claude API error {exc.status_code}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("could not reach the Claude API (network)") from exc

        self.usage.add_response(getattr(response, "model", None) or self.model, getattr(response, "usage", None))
        stop = getattr(response, "stop_reason", None)
        if stop == "refusal":
            raise LLMError("Claude declined this request (refusal)")
        if stop == "max_tokens":
            raise LLMError("Claude answer was cut off (max_tokens)")
        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
        if not text:
            raise LLMError("Claude returned no text block")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError("Claude returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise LLMError("Claude returned JSON that is not an object")
        self.cache.put(key, data)
        return data


class DemoLLM:
    """Clearly-labelled demo/mock mode: an *enabled* client that never calls an API.

    It exercises the whole AI code path (gap-fill, CPV, lots, repair) but always answers
    ``null`` - it never invents values. Because no real AI ran, the pipeline adds a
    ``demo_mode_no_real_ai`` review reason to every record, so mock output can never be
    mistaken for a validated production record.
    """

    name = "mock"
    enabled = True

    def __init__(self, usage: Usage | None = None):
        self.usage = usage if usage is not None else Usage()

    def extract(self, prompt: str, schema: dict) -> dict:
        fields = list((schema.get("properties", {}).get("fields", {}).get("properties") or {}).keys())
        return {"fields": {name: {"value": None, "evidence": None} for name in fields}}

    def complete_json(self, system: str, user: str, schema: dict, **_) -> dict:
        props = (schema.get("properties", {}).get("fields", {}).get("properties") or {})
        return {"fields": {name: {"value": None, "evidence": None} for name in props}}
