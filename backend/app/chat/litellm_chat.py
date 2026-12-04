"""Conversational turn through LiteLLM (Gemini, OpenRouter, Anthropic, Ollama, LiteLLM Gateway).

Same behaviour as the Anthropic-SDK loop in ``claude_chat``: the model reads the request and
the upload summaries, calls the extraction tools, and summarises real tool results. Tools,
tool execution, history and the system prompt are shared with ``claude_chat``; only the wire
format differs (OpenAI-style ``tools`` / ``tool_calls`` / ``role: tool`` messages).

Fallbacks: chat models are tried in order until one starts answering. Models without tool
calling are skipped. If no model can hold the conversation, ``ChatUnavailable`` makes the
caller use the built-in assistant - extraction itself still runs on LiteLLM.
"""
from __future__ import annotations

import json
import logging

from ..config import get_config
from ..db import ChatUsage, Upload, session
from ..llm.litellm_client import to_provider_error
from ..llm.litellm_support import GATEWAY_PROVIDER, OLLAMA_PROVIDERS, get_litellm, provider_of, supports_tools
from .claude_chat import MAX_TOOL_ROUNDS, PROMPT, TOOLS, history_messages, run_tool, upload_note
from .common import ChatUnavailable
from .router import TurnResult

log = logging.getLogger(__name__)

OPENAI_TOOLS = [
    {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
    for t in TOOLS
]


class _ModelFailed(Exception):
    def __init__(self, model: str, message: str, streamed: bool):
        super().__init__(f"{model}: {message}")
        self.streamed = streamed


def _record_usage(chat_id: str, model: str, response) -> None:
    usage = getattr(response, "usage", None)
    inp = int(getattr(usage, "prompt_tokens", 0) or 0)
    out = int(getattr(usage, "completion_tokens", 0) or 0)
    cost = 0.0
    if provider_of(model) not in OLLAMA_PROVIDERS:
        try:
            cost = float(get_litellm().completion_cost(completion_response=response))
        except Exception:
            cost = 0.0
    with session() as db:
        db.add(ChatUsage(chat_id=chat_id, model=model, input_tokens=inp, output_tokens=out, cost_usd=cost))
        db.commit()


def _stream_once(model: str, messages: list[dict], emit, collected: list[str]):
    """One streamed request. Returns the assembled final response."""
    import os
    cfg = get_config()
    litellm = get_litellm()
    kwargs: dict = {"model": model, "messages": messages, "tools": OPENAI_TOOLS, "stream": True,
                    "stream_options": {"include_usage": True}, "timeout": cfg.litellm_timeout,
                    "max_tokens": 4096}
    if provider_of(model) == GATEWAY_PROVIDER:
        kwargs["api_base"] = os.environ.get("LITELLM_PROXY_API_BASE")
        if os.environ.get("LITELLM_PROXY_API_KEY"):
            kwargs["api_key"] = os.environ["LITELLM_PROXY_API_KEY"]
    streamed = False
    chunks = []
    try:
        for chunk in litellm.completion(**kwargs):
            chunks.append(chunk)
            choices = getattr(chunk, "choices", None) or []
            delta = getattr(choices[0], "delta", None) if choices else None
            text = getattr(delta, "content", None) if delta is not None else None
            if text:
                streamed = True
                collected.append(text)
                emit("token", text=text)
    except Exception as exc:  # litellm maps every provider error to its exception types
        error = to_provider_error(model, exc)
        raise _ModelFailed(model, str(error).split(": ", 1)[-1], streamed) from exc
    final = litellm.stream_chunk_builder(chunks, messages=messages)
    if final is None:
        raise _ModelFailed(model, "empty response", streamed)
    return final


def litellm_turn(*, chat_id: str, user_message_id: str, user_text: str, uploads: list[Upload],
                 allowed_uploads: set[str], emit) -> TurnResult:
    cfg = get_config()
    candidates = [m for m in cfg.litellm_chat_models if supports_tools(m)]
    if not candidates:
        raise ChatUnavailable("none of the configured LiteLLM models supports tool calling")
    out = TurnResult()
    messages: list[dict] = [{"role": "system", "content": PROMPT}]
    messages += history_messages(chat_id, exclude_id=user_message_id)
    current = "\n".join([user_text or "", *[upload_note(u) for u in uploads]]).strip() or "(no text)"
    if messages[-1]["role"] == "user":
        messages[-1]["content"] += "\n\n" + current
    else:
        messages.append({"role": "user", "content": current})

    collected: list[str] = []
    model_index = 0
    failures: list[str] = []
    for _round in range(MAX_TOOL_ROUNDS):
        while True:
            if model_index >= len(candidates):
                raise ChatUnavailable("all LiteLLM chat models failed - " + " | ".join(failures))
            model = candidates[model_index]
            try:
                final = _stream_once(model, messages, emit, collected)
                break
            except _ModelFailed as exc:
                failures.append(str(exc))
                log.warning("LiteLLM chat model failed: %s", exc)
                if exc.streamed:          # part of an answer is already on screen: do not mix models
                    raise ChatUnavailable(str(exc)) from exc
                model_index += 1          # try the next model for this and later rounds
                if model_index < len(candidates):
                    emit("notice", message=f"{model} failed; switching to {candidates[model_index]}")
        _record_usage(chat_id, model, final)
        choice = final.choices[0]
        message = choice.message
        tool_calls = list(getattr(message, "tool_calls", None) or [])
        if getattr(choice, "finish_reason", None) == "length" and tool_calls:
            raise ChatUnavailable(f"{model}: tool call was cut off")
        if not tool_calls:
            break
        messages.append({
            "role": "assistant",
            "content": message.content or None,
            "tool_calls": [{"id": tc.id, "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
                           for tc in tool_calls],
        })
        for tc in tool_calls:
            emit("tool", name=tc.function.name)
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                result = {"error": "tool arguments were not valid JSON"}
            else:
                result = run_tool(tc.function.name, args, chat_id=chat_id, emit=emit, out=out,
                                  allowed_uploads=allowed_uploads, message=user_text)
            messages.append({"role": "tool", "tool_call_id": tc.id,
                             "content": json.dumps(result, ensure_ascii=False, default=str)})
        if collected and not collected[-1].endswith("\n"):
            collected.append("\n\n")
            emit("token", text="\n\n")
    out.text_parts.append("".join(collected).strip())
    return out
