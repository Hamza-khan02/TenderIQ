"""Token and cost accounting for LLM calls (Anthropic SDK and LiteLLM)."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from ..config import PRICES


@dataclass
class Usage:
    calls: int = 0
    cached_calls: int = 0           # answered from the local disk cache (free)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    cost_estimated: bool = True     # False when a provider/model had no known price (e.g. local Ollama)
    failed_calls: int = 0           # calls that errored and triggered a fallback (no tokens billed)
    models: list[str] = field(default_factory=list)   # models that answered, in order of first use
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def _note_model(self, model: str | None) -> None:
        if model and model not in self.models:
            self.models.append(model)

    def add_response(self, model: str, usage) -> None:
        """Add the ``usage`` object of one Anthropic SDK response (priced from the PRICES table)."""
        if usage is None:
            return
        inp = int(getattr(usage, "input_tokens", 0) or 0)
        out = int(getattr(usage, "output_tokens", 0) or 0)
        c_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        c_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        with self._lock:
            self.calls += 1
            self.input_tokens += inp
            self.output_tokens += out
            self.cache_read_tokens += c_read
            self.cache_write_tokens += c_write
            self.cost_usd += cost_of(model, inp, out, c_read, c_write)
            self._note_model(model)

    def add_tokens(self, model: str, input_tokens: int, output_tokens: int, cost_usd: float | None,
                   cache_read: int = 0) -> None:
        """Add one LiteLLM response; ``cost_usd`` is None when LiteLLM has no price for the model."""
        with self._lock:
            self.calls += 1
            self.input_tokens += int(input_tokens or 0)
            self.output_tokens += int(output_tokens or 0)
            self.cache_read_tokens += int(cache_read or 0)
            if cost_usd is None:
                self.cost_estimated = False
            else:
                self.cost_usd += float(cost_usd)
            self._note_model(model)

    def add_failure(self) -> None:
        with self._lock:
            self.failed_calls += 1

    def add_cached(self) -> None:
        with self._lock:
            self.cached_calls += 1

    def merge(self, other: "Usage") -> None:
        with self._lock:
            self.calls += other.calls
            self.cached_calls += other.cached_calls
            self.input_tokens += other.input_tokens
            self.output_tokens += other.output_tokens
            self.cache_read_tokens += other.cache_read_tokens
            self.cache_write_tokens += other.cache_write_tokens
            self.cost_usd += other.cost_usd
            self.cost_estimated = self.cost_estimated and other.cost_estimated
            self.failed_calls += other.failed_calls
            for model in other.models:
                self._note_model(model)

    def as_dict(self) -> dict:
        return {
            "calls": self.calls, "cached_calls": self.cached_calls, "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens, "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens, "cost_usd": round(self.cost_usd, 6),
            "cost_estimated": self.cost_estimated, "failed_calls": self.failed_calls, "models": list(self.models),
        }


def cost_of(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    price_in, price_out, price_read, price_write = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (input_tokens * price_in + output_tokens * price_out
            + cache_read * price_read + cache_write * price_write) / 1_000_000
