"""LiteLLM provider layer: one client for Gemini, OpenRouter, Anthropic, Ollama and a LiteLLM Gateway.

``LiteLLMClient`` implements the same interface as ``ClaudeLLM`` (the engine's ``LLMClient``
protocol plus ``complete_json``), so the whole extraction pipeline - engine ``apply_llm`` /
``repair_with_llm``, gap-fill, CPV classification, lot translations - runs unchanged on it.
Every value it returns still goes through the engine's evidence check, the CPV master list
and the client JSON schema; the model cannot bypass validation.

Fallbacks: the configured models are tried in order (primary, then ``LITELLM_FALLBACK_MODELS``).
LiteLLM retries transient errors inside each model (``LITELLM_NUM_RETRIES``); any error that
survives the retries moves on to the next model. If every model fails, ``LLMError`` is raised
and the pipeline records ``llm_unavailable`` on the record (it never crashes a run).
"""
from __future__ import annotations

import json
import logging
import re

from ..config import get_config
from .cache import ResponseCache
from .claude_client import PROMPT_DIR, LLMError
from .litellm_support import GATEWAY_PROVIDER, OLLAMA_PROVIDERS, get_litellm, json_mode_for, provider_of
from .schema_tools import from_engine_output_schema
from .usage import Usage

log = logging.getLogger(__name__)

_SECRETISH = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z_\-]{20,}|Bearer\s+[A-Za-z0-9._\-]{8,}|key=[^&\s]{8,})")


class ProviderError(LLMError):
    """One model failed; ``kind`` says why (auth, not_found, rate_limit, context, refused, rejected,
    unreachable, invalid_output, error)."""

    def __init__(self, model: str, kind: str, message: str):
        super().__init__(f"{model}: {message}")
        self.model, self.kind = model, kind


def scrub(text: str, limit: int = 240) -> str:
    """Provider error text without anything that looks like a credential, shortened."""
    text = _SECRETISH.sub("[redacted]", " ".join(str(text).split()))
    return text[:limit] + ("…" if len(text) > limit else "")


def to_provider_error(model: str, exc: Exception) -> ProviderError:
    """Map any LiteLLM / provider exception to a ``ProviderError`` with a short, scrubbed reason."""
    ex = get_litellm().exceptions
    detail = scrub(exc, 160)
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, ex.AuthenticationError):
        return ProviderError(model, "auth", f"authentication failed ({detail})")
    if isinstance(exc, ex.PermissionDeniedError):
        return ProviderError(model, "auth", f"permission denied ({detail})")
    if isinstance(exc, ex.NotFoundError):
        return ProviderError(model, "not_found", f"model not found ({detail})")
    if isinstance(exc, ex.RateLimitError):
        return ProviderError(model, "rate_limit", "rate limit / quota exceeded after retries")
    if isinstance(exc, ex.ContextWindowExceededError):
        return ProviderError(model, "context", "the notice is too long for this model's context window")
    if isinstance(exc, ex.ContentPolicyViolationError):
        return ProviderError(model, "refused", "the provider refused the request (content policy)")
    if isinstance(exc, ex.BadRequestError):
        return ProviderError(model, "rejected", f"request rejected ({detail})")
    if isinstance(exc, (ex.Timeout, ex.APIConnectionError, ex.ServiceUnavailableError, ex.InternalServerError,
                        ex.BadGatewayError)):
        return ProviderError(model, "unreachable", f"provider unreachable or failing ({detail})")
    if isinstance(exc, ex.APIError):
        return ProviderError(model, "error", f"provider error ({detail})")
    return ProviderError(model, "error", f"{type(exc).__name__}: {detail}")


def parse_json_text(text: str) -> object:
    """JSON from a model answer; tolerates ```json fences and text around one object."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start != -1 and end > start:
            return json.loads(t[start:end + 1])
        raise


def check_shape(data: object, schema: dict) -> str | None:
    """Top-level shape check (object with the required containers). Deeper values are not
    rejected here: each one is re-validated downstream (evidence check, CPV list, client schema)."""
    if not isinstance(data, dict):
        return "answer is not a JSON object"
    props = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in data:
            return f"answer has no '{key}'"
        expected = (props.get(key) or {}).get("type")
        if expected == "object" and not isinstance(data[key], dict):
            return f"'{key}' is not an object"
        if expected == "array" and not isinstance(data[key], list):
            return f"'{key}' is not a list"
    return None


def _system(name: str) -> str:
    return (PROMPT_DIR / name).read_text(encoding="utf-8")


class LiteLLMClient:
    """Engine-compatible client backed by LiteLLM. Create one per record so ``usage`` is per record."""

    name = "litellm"
    enabled = True

    def __init__(self, models: list[str] | None = None, usage: Usage | None = None,
                 cache: ResponseCache | None = None, completion=None, json_mode: str | None = None):
        cfg = get_config()
        self.models = list(models if models is not None else cfg.litellm_extraction_models)
        self.usage = usage if usage is not None else Usage()
        self.cache = cache if cache is not None else ResponseCache(cfg.llm_cache_dir, cfg.llm_cache)
        self.json_mode = json_mode or cfg.litellm_json_mode
        self._completion = completion          # injectable for unit tests of the fallback logic
        if not self.models:
            raise LLMError("no usable LiteLLM model is configured (see LITELLM_MODEL / LITELLM_FALLBACK_MODELS)")

    @property
    def model(self) -> str:
        return self.models[0]

    def completion(self, **kwargs):
        if self._completion is not None:
            return self._completion(**kwargs)
        return get_litellm().completion(**kwargs)

    # -- engine protocol -----------------------------------------------------------
    def extract(self, prompt: str, schema: dict) -> dict:
        answer = self.complete_json(_system("extract_system.md"), prompt, from_engine_output_schema(schema))
        if not isinstance(answer.get("fields"), dict):
            raise LLMError("answer has no 'fields' object")
        return answer

    # -- generic structured call with fallbacks -------------------------------------------
    def complete_json(self, system: str, user: str, schema: dict, *, effort: str | None = None,
                      max_tokens: int | None = None) -> dict:
        key = ResponseCache.key("litellm", self.models, self.json_mode, system, user, schema)
        cached = self.cache.get(key)
        if cached is not None:
            self.usage.add_cached()
            return cached
        failures: list[str] = []
        for model in self.models:
            try:
                data = self._call_model(model, system, user, schema, max_tokens)
            except ProviderError as exc:
                self.usage.add_failure()
                failures.append(str(exc))
                log.warning("LiteLLM model failed, trying next: %s", exc)
                continue
            self.cache.put(key, data)
            return data
        raise LLMError("all LiteLLM models failed - " + " | ".join(failures))

    # -- one model ---------------------------------------------------------------------------
    def _call_model(self, model: str, system: str, user: str, schema: dict, max_tokens: int | None) -> dict:
        mode = json_mode_for(model, self.json_mode)
        try:
            return self._request(model, system, user, schema, max_tokens, mode)
        except ProviderError as exc:
            # some providers accept JSON but not every schema construct: degrade once to JSON mode
            if exc.kind == "rejected" and mode == "json_schema":
                log.info("%s rejected the JSON schema; retrying in json_object mode", model)
                return self._request(model, system, user, schema, max_tokens, "json_object")
            raise

    def _request(self, model: str, system: str, user: str, schema: dict, max_tokens: int | None,
                 mode: str) -> dict:
        cfg = get_config()
        system_text = system
        if mode != "json_schema":
            system_text += ("\n\nAnswer with one JSON object only (no prose, no code fences) that matches this "
                            "JSON Schema:\n" + json.dumps(schema, ensure_ascii=False))
        kwargs: dict = {
            "model": model,
            "messages": [{"role": "system", "content": system_text}, {"role": "user", "content": user}],
            "timeout": cfg.litellm_timeout,
            "num_retries": cfg.litellm_num_retries,
            "max_tokens": max_tokens or cfg.litellm_max_tokens,
        }
        if mode == "json_schema":
            kwargs["response_format"] = {"type": "json_schema",
                                         "json_schema": {"name": "dgmarket_answer", "schema": schema, "strict": True}}
        elif mode == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        if cfg.litellm_reasoning_effort:
            kwargs["reasoning_effort"] = cfg.litellm_reasoning_effort
        provider = provider_of(model)
        if provider == GATEWAY_PROVIDER:
            import os
            kwargs["api_base"] = os.environ.get("LITELLM_PROXY_API_BASE")
            if os.environ.get("LITELLM_PROXY_API_KEY"):
                kwargs["api_key"] = os.environ["LITELLM_PROXY_API_KEY"]

        try:
            response = self.completion(**kwargs)
        except Exception as exc:  # every LiteLLM/provider error becomes a typed ProviderError
            raise to_provider_error(model, exc) from exc

        self._record_usage(model, response)
        choice = response.choices[0] if getattr(response, "choices", None) else None
        if choice is None:
            raise ProviderError(model, "invalid_output", "empty response")
        finish = getattr(choice, "finish_reason", None)
        if finish == "length":
            raise ProviderError(model, "invalid_output", "answer was cut off (max_tokens)")
        if finish == "content_filter":
            raise ProviderError(model, "refused", "answer blocked by the provider's content filter")
        text = getattr(choice.message, "content", None) or ""
        try:
            data = parse_json_text(text)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ProviderError(model, "invalid_output", "answer is not valid JSON") from exc
        problem = check_shape(data, schema)
        if problem:
            raise ProviderError(model, "invalid_output", problem)
        return data

    def _record_usage(self, model: str, response) -> None:
        usage = getattr(response, "usage", None)
        inp = int(getattr(usage, "prompt_tokens", 0) or 0)
        out = int(getattr(usage, "completion_tokens", 0) or 0)
        details = getattr(usage, "prompt_tokens_details", None)
        cached = int(getattr(details, "cached_tokens", 0) or 0) if details else 0
        if provider_of(model) in OLLAMA_PROVIDERS:
            cost: float | None = 0.0                     # local model: no per-token charge
        else:
            try:
                cost = float(get_litellm().completion_cost(completion_response=response))
            except Exception:
                cost = None                              # unknown price (e.g. gateway alias)
        self.usage.add_tokens(model, inp, out, cost, cached)       # configured name, with provider prefix
