"""LiteLLM helpers: lazy import, model readiness checks, JSON-mode selection.

LiteLLM is imported only when ``LLM_PROVIDER=litellm`` (or ``AI_MODE=litellm``) so the
default Anthropic path keeps its current startup time and dependencies.

Model names use LiteLLM's provider prefixes:

* ``gemini/<model>``            Google AI Studio   - ``GEMINI_API_KEY`` (or ``GOOGLE_API_KEY``)
* ``openrouter/<vendor>/<model>`` OpenRouter       - ``OPENROUTER_API_KEY``
* ``anthropic/<model>``         Anthropic Claude   - ``ANTHROPIC_API_KEY``
* ``ollama_chat/<model>``       local Ollama       - ``OLLAMA_API_BASE`` (default http://localhost:11434)
* ``litellm_proxy/<alias>``     a LiteLLM Gateway  - ``LITELLM_PROXY_API_BASE`` (+ ``LITELLM_PROXY_API_KEY``)
"""
from __future__ import annotations

import os
import threading
from dataclasses import asdict, dataclass

_lock = threading.Lock()
_litellm = None

OLLAMA_PROVIDERS = ("ollama", "ollama_chat")
GATEWAY_PROVIDER = "litellm_proxy"


def get_litellm():
    """Import and configure LiteLLM once (local model-cost map, no debug banners)."""
    global _litellm
    with _lock:
        if _litellm is None:
            # use the cost/capability map shipped with the package instead of fetching it from GitHub
            os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
            import litellm
            litellm.suppress_debug_info = True
            litellm.drop_params = True          # drop optional params a provider does not support
            _litellm = litellm
        return _litellm


def provider_of(model: str) -> str | None:
    try:
        return get_litellm().get_llm_provider(model)[1]
    except Exception:
        return None


def ollama_base() -> str:
    return (os.environ.get("OLLAMA_API_BASE") or "http://localhost:11434").rstrip("/")


@dataclass
class ModelStatus:
    model: str
    role: str                  # primary | fallback | chat
    provider: str | None
    ready: bool
    reason: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _ollama_status(model: str) -> tuple[bool, str]:
    import httpx
    name = model.split("/", 1)[1]
    try:
        response = httpx.get(f"{ollama_base()}/api/tags", timeout=2.5)
        response.raise_for_status()
        tags = [m.get("name", "") for m in response.json().get("models", [])]
    except Exception as exc:
        return False, f"Ollama not reachable at {ollama_base()} ({type(exc).__name__})"
    if any(tag == name or tag.startswith(name + ":") for tag in tags):
        return True, "Ollama model available"
    return False, f"model not pulled in Ollama (run: ollama pull {name})"


def model_status(model: str, role: str) -> ModelStatus:
    provider = provider_of(model)
    if provider is None:
        return ModelStatus(model, role, None, False, "unknown provider prefix (e.g. gemini/, openrouter/, "
                                                     "anthropic/, ollama_chat/, litellm_proxy/)")
    if provider == GATEWAY_PROVIDER:
        # the LiteLLM SDK refuses the litellm_proxy route without a key (verified against LiteLLM 1.111),
        # so both the gateway URL and a virtual/master key are required
        missing = [name for name in ("LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY") if not os.environ.get(name)]
        if not missing:
            return ModelStatus(model, role, provider, True, "LiteLLM Gateway configured")
        return ModelStatus(model, role, provider, False, " and ".join(missing) + " not set (gateway URL and "
                                                                                 "virtual/master key)")
    if provider in OLLAMA_PROVIDERS:
        ready, reason = _ollama_status(model)
        return ModelStatus(model, role, provider, ready, reason)
    try:
        env = get_litellm().validate_environment(model)
    except Exception as exc:
        return ModelStatus(model, role, provider, False, f"cannot validate environment ({type(exc).__name__})")
    if env.get("keys_in_environment"):
        return ModelStatus(model, role, provider, True, "credentials found")
    missing = " or ".join(env.get("missing_keys") or []) or "credentials"
    return ModelStatus(model, role, provider, False, f"missing {missing}")


def json_mode_for(model: str, configured: str = "auto") -> str:
    """``json_schema`` (constrained output), ``json_object`` (JSON, schema in the prompt) or ``prompt``.

    ``auto``: providers with native schema support and Ollama (which maps the schema to its
    ``format`` parameter) get ``json_schema``; gateway aliases and unknown models get
    ``json_object``, because their capabilities cannot be looked up from an alias.
    """
    if configured in ("json_schema", "json_object", "prompt"):
        return configured
    provider = provider_of(model)
    if provider in OLLAMA_PROVIDERS:
        return "json_schema"
    if provider == GATEWAY_PROVIDER:
        return "json_object"
    try:
        return "json_schema" if get_litellm().supports_response_schema(model) else "json_object"
    except Exception:
        return "json_object"


def supports_tools(model: str) -> bool:
    provider = provider_of(model)
    if provider == GATEWAY_PROVIDER:
        return True              # unknown alias: try, and fall back to the built-in assistant on failure
    try:
        return bool(get_litellm().supports_function_calling(model))
    except Exception:
        return False
