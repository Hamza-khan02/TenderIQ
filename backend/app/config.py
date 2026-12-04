"""Runtime configuration, read from environment variables and ``backend/.env``.

Secrets (the Anthropic key, the optional app access token) live only here, on the
server. Nothing in this module is ever sent to the browser except the public
``AppConfig.public()`` view.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

# backend/.env first, then the project-level .env; real environment variables win over both.
load_dotenv(BACKEND_DIR / ".env", override=False)
load_dotenv(PROJECT_DIR / ".env", override=False)

DEFAULT_ENGINE_PATH = Path(r"C:\Users\hamza\OneDrive\Desktop\DG Market Extraction")

# USD per million tokens: input, output, cache read, cache write (5-minute TTL = 1.25 x input).
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-fable-5-2": (8.00, 40.00, 0.20, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}

AI_MODES = ("claude", "litellm", "rules", "mock")
LLM_PROVIDERS = ("anthropic", "litellm")


def _list(name: str) -> list[str]:
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _ant_profile_active() -> bool:
    """True when the ``ant`` CLI reports an active credential (the SDK picks it up itself)."""
    if not shutil.which("ant"):
        return False
    try:
        out = subprocess.run(["ant", "auth", "status"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "(active)" in (out.stdout or "")


def has_claude_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")) \
        or _ant_profile_active()


def resolve_ai_mode(requested: str | None, provider: str = "anthropic",
                    litellm_status: list | None = None) -> tuple[str, str]:
    """Returns ``(mode, why)``.

    ``auto`` with ``LLM_PROVIDER=anthropic`` (default) picks Claude through the Anthropic SDK
    when credentials exist; with ``LLM_PROVIDER=litellm`` it picks LiteLLM when at least one
    configured model (primary or fallback) is usable. Otherwise the app runs rules-only.
    """
    requested = (requested or "auto").strip().lower()
    if requested in ("rules", "mock"):
        return requested, f"AI_MODE={requested}"
    if requested == "litellm" or (requested == "auto" and provider == "litellm"):
        ready = [s for s in (litellm_status or []) if s.ready and s.role != "chat"]
        if ready:
            return "litellm", f"LiteLLM: {ready[0].model}" + (f" (+{len(ready) - 1} fallback)" if len(ready) > 1 else "")
        problems = "; ".join(f"{s.model}: {s.reason}" for s in (litellm_status or []) if s.role != "chat")
        return "rules", f"LiteLLM has no usable model ({problems or 'LITELLM_MODEL is not set'}); running rules-only"
    if requested == "claude":
        if has_claude_credentials():
            return "claude", "AI_MODE=claude"
        return "rules", "AI_MODE=claude but no Claude credentials were found; running rules-only"
    if has_claude_credentials():
        return "claude", "Claude credentials found"
    return "rules", "no Claude credentials found (set ANTHROPIC_API_KEY in backend/.env)"


@dataclass
class AppConfig:
    engine_path: Path = field(default_factory=lambda: Path(os.environ.get("DG_ENGINE_PATH") or DEFAULT_ENGINE_PATH))
    var_dir: Path = field(default_factory=lambda: Path(os.environ.get("DG_VAR_DIR") or BACKEND_DIR / "var"))
    data_dir: Path = field(default_factory=lambda: BACKEND_DIR / "data")
    model: str = field(default_factory=lambda: os.environ.get("DG_MODEL", "claude-opus-5-5"))
    chat_model: str = field(default_factory=lambda: os.environ.get("DG_CHAT_MODEL") or os.environ.get("DG_MODEL", "claude-opus-5-5"))
    extraction_effort: str = field(default_factory=lambda: os.environ.get("DG_EFFORT", "medium"))
    chat_effort: str = field(default_factory=lambda: os.environ.get("DG_CHAT_EFFORT", "low"))
    requested_mode: str = field(default_factory=lambda: os.environ.get("AI_MODE", "auto"))
    use_attachments: bool = field(default_factory=lambda: _bool("DG_USE_ATTACHMENTS", True))
    offline: bool = field(default_factory=lambda: _bool("DG_OFFLINE", False))
    llm_cache: bool = field(default_factory=lambda: _bool("DG_LLM_CACHE", True))
    max_upload_mb: float = field(default_factory=lambda: _float("MAX_UPLOAD_MB", 25.0))
    max_cost_per_batch: float = field(default_factory=lambda: _float("MAX_COST_PER_BATCH", 5.0))
    batch_workers: int = field(default_factory=lambda: int(_float("BATCH_WORKERS", 4)))
    access_token: str = field(default_factory=lambda: os.environ.get("APP_ACCESS_TOKEN", ""))
    cors_origins: list[str] = field(default_factory=lambda: [
        o.strip() for o in os.environ.get("CORS_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080").split(",")
        if o.strip()])
    # --- LiteLLM (unified provider layer: Gemini, OpenRouter, Anthropic, Ollama, LiteLLM Gateway) ---
    llm_provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "anthropic").strip().lower())
    litellm_model: str = field(default_factory=lambda: os.environ.get("LITELLM_MODEL", "").strip())
    litellm_chat_model: str = field(default_factory=lambda: os.environ.get("LITELLM_CHAT_MODEL", "").strip())
    litellm_fallbacks: list[str] = field(default_factory=lambda: _list("LITELLM_FALLBACK_MODELS"))
    litellm_json_mode: str = field(default_factory=lambda: os.environ.get("LITELLM_JSON_MODE", "auto").strip().lower())
    litellm_timeout: float = field(default_factory=lambda: _float("LITELLM_TIMEOUT", 120.0))
    litellm_num_retries: int = field(default_factory=lambda: int(_float("LITELLM_NUM_RETRIES", 2)))
    litellm_max_tokens: int = field(default_factory=lambda: int(_float("LITELLM_MAX_TOKENS", 8192)))
    litellm_reasoning_effort: str = field(default_factory=lambda: os.environ.get("LITELLM_REASONING_EFFORT", "").strip())

    def __post_init__(self) -> None:
        if self.llm_provider not in LLM_PROVIDERS:
            self.llm_provider = "anthropic"
        self.litellm_status: list = []
        if self.llm_provider == "litellm" or self.requested_mode.strip().lower() == "litellm":
            self.litellm_status = self._check_litellm_models()
        self.ai_mode, self.ai_mode_reason = resolve_ai_mode(self.requested_mode, self.llm_provider,
                                                            self.litellm_status)

    # --- LiteLLM model lists -----------------------------------------------------------------
    def _check_litellm_models(self) -> list:
        from .llm.litellm_support import model_status
        statuses = []
        seen = set()
        for role, model in [("primary", self.litellm_model), *[("fallback", m) for m in self.litellm_fallbacks]]:
            if model and model not in seen:
                seen.add(model)
                statuses.append(model_status(model, role))
        if self.litellm_chat_model and self.litellm_chat_model not in seen:
            statuses.append(model_status(self.litellm_chat_model, "chat"))
        return statuses

    @property
    def litellm_extraction_models(self) -> list[str]:
        """Primary + fallbacks that are usable, in order (unusable ones are skipped, not retried)."""
        return [s.model for s in self.litellm_status if s.ready and s.role in ("primary", "fallback")]

    @property
    def litellm_chat_models(self) -> list[str]:
        chat = [s.model for s in self.litellm_status if s.ready and s.role == "chat"]
        return chat + [m for m in self.litellm_extraction_models if m not in chat]

    @property
    def active_model(self) -> str | None:
        if self.ai_mode == "claude":
            return self.model
        if self.ai_mode == "litellm":
            models = self.litellm_extraction_models
            return models[0] if models else None
        return None

    @property
    def db_path(self) -> Path:
        return self.var_dir / "dgmarket_ai.sqlite3"

    @property
    def uploads_dir(self) -> Path:
        return self.var_dir / "uploads"

    @property
    def results_dir(self) -> Path:
        return self.var_dir / "results"

    @property
    def llm_cache_dir(self) -> Path:
        return self.var_dir / "llm_cache"

    def public(self) -> dict:
        """What the frontend may see (no secrets, no filesystem paths)."""
        return {
            "ai_mode": self.ai_mode,
            "ai_mode_reason": self.ai_mode_reason,
            "provider": self.llm_provider,
            "model": self.active_model,
            "fallback_models": self.litellm_extraction_models[1:] if self.ai_mode == "litellm" else [],
            # readiness of each configured LiteLLM model (names and reasons only, never keys)
            "llm_models": [s.as_dict() for s in self.litellm_status],
            "max_upload_mb": self.max_upload_mb,
        }


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    return AppConfig()
