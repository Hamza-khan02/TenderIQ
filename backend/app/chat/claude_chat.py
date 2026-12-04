"""Conversational turn with Claude: a small tool loop hosted by this backend.

Claude reads the user's request and the upload summaries, decides whether to extract,
asks when the source is unknown, and summarises results. The tools run the real
extraction pipeline; Claude never produces extraction values itself in this loop.

Streaming: text deltas are forwarded to the browser as ``token`` events. Each tool call
emits ``stage`` / ``result`` / ``batch`` events while it runs.
"""
from __future__ import annotations

import json
from pathlib import Path

import anthropic

from ..config import get_config
from ..db import ChatUsage, Upload, messages_for, session
from ..extraction.pipeline import InputError
from ..llm.claude_client import FALLBACK_BETA, get_anthropic_client
from ..llm.usage import cost_of
from ..services import extract_one, run_batch
from ..storage import get_upload, load_result, load_upload_text
from .common import ChatUnavailable, result_summary
from .input_parser import SCRIPT_NAMES, detect, parse_crawled_at
from .router import TurnResult

PROMPT = (Path(__file__).resolve().parents[1] / "llm" / "prompts" / "chat_system.md").read_text(encoding="utf-8")
MAX_TOOL_ROUNDS = 6
HISTORY_MESSAGES = 24

TOOLS = [
    {
        "name": "extract_tender",
        "description": ("Run the DGMarket extraction pipeline (rules engine, Claude gap-filling, CPV classification, "
                        "JSON-schema validation) on one notice from an upload and return the result summary. "
                        "Use it whenever the user wants a notice extracted."),
        "eager_input_streaming": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "upload_id": {"type": "string", "description": "id of the upload holding the notice"},
                "record_index": {"type": "integer", "description": "record number inside a scraper JSON (default 0)"},
                "script_name": {"type": "string", "enum": SCRIPT_NAMES,
                                "description": "source of the notice; required when the detection has none"},
                "notice_url": {"type": "string", "description": "the notice URL, if the user gave one"},
                "crawled_at": {"type": "string",
                               "description": "when the page was crawled (ISO 8601), only if the user gave it"},
            },
            "required": ["upload_id"],
        },
    },
    {
        "name": "extract_batch",
        "description": "Extract every record of a scraper JSON upload that holds several records; returns batch counts.",
        "eager_input_streaming": True,
        "input_schema": {
            "type": "object",
            "properties": {"upload_id": {"type": "string"}},
            "required": ["upload_id"],
        },
    },
    {
        "name": "get_result_field",
        "description": "Read one field (or a dotted path such as customer_details.0.org_email) of an earlier result.",
        "eager_input_streaming": True,
        "input_schema": {
            "type": "object",
            "properties": {"result_id": {"type": "string"}, "field": {"type": "string"}},
            "required": ["result_id", "field"],
        },
    },
]


def upload_note(upload: Upload) -> str:
    s = upload.summary
    parts = [f"upload_id={upload.id}", f"file={upload.filename}", f"type={s.get('kind')}",
             f"records={s.get('records')}"]
    if s.get("kind") == "field":         # a file holding one input value, applied automatically
        return f"[Attached input file: {upload.filename}, {s.get('field')}={json.dumps(s.get('value'))[:300]}]"
    for key in ("script_name", "notice_url"):
        if s.get(key):
            parts.append(f"{key}={s[key]}")
    if s.get("missing"):
        parts.append("missing=" + ",".join(s["missing"]))
    if s.get("assumptions"):
        parts.append("assumptions=" + "; ".join(s["assumptions"]))
    return "[Attached upload: " + ", ".join(parts) + "]"


def history_messages(chat_id: str, exclude_id: str | None) -> list[dict]:
    """Earlier turns as plain text (uploads and results summarised, never the raw HTML)."""
    with session() as db:
        rows = messages_for(db, chat_id)
    rows = [r for r in rows if r.id != exclude_id][-HISTORY_MESSAGES:]
    out: list[dict] = []
    for row in rows:
        data = row.data
        text = row.content or ""
        if row.role == "user":
            notes = [upload_note(u) for u in filter(None, (get_upload(i) for i in data.get("upload_ids", [])))]
            text = "\n".join([text, *notes]).strip() or "(no text)"
        else:
            for rid in data.get("result_ids", []):
                loaded = load_result(rid)
                if loaded:
                    text += "\n[Result: " + json.dumps(result_summary(loaded[1] | {"result_id": rid}),
                                                      ensure_ascii=False)[:1500] + "]"
            text = text.strip() or "(no text)"
        role = "user" if row.role == "user" else "assistant"
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def _record_usage(chat_id: str, model: str, usage) -> None:
    if usage is None:
        return
    inp = int(getattr(usage, "input_tokens", 0) or 0)
    out = int(getattr(usage, "output_tokens", 0) or 0)
    c_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    c_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    with session() as db:
        db.add(ChatUsage(chat_id=chat_id, model=model, input_tokens=inp, output_tokens=out,
                         cache_read_tokens=c_read, cache_write_tokens=c_write,
                         cost_usd=cost_of(model, inp, out, c_read, c_write)))
        db.commit()


def _dig(value, path: str):
    for part in path.split("."):
        if isinstance(value, list):
            try:
                value = value[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(value, dict):
            value = value.get(part)
        else:
            return None
    return value


def run_tool(name: str, args: dict, *, chat_id: str, emit, out: TurnResult, allowed_uploads: set[str],
             message: str = "") -> dict:
    """Execute one tool call. Inputs are untrusted model output: validate everything.

    ``message``: the user's text for this turn; inputs stated there (``script_name: ...``,
    ``crawled_at: ...``, field files) are applied by the detection, whatever the model passes.
    """
    if not isinstance(args, dict):
        return {"error": "invalid tool input"}
    if name in ("extract_tender", "extract_batch"):
        upload_id = args.get("upload_id")
        if not isinstance(upload_id, str) or upload_id not in allowed_uploads:
            return {"error": "unknown upload_id for this chat"}
        upload = get_upload(upload_id)
        if upload is None:
            return {"error": "upload not found"}
        detection = detect(load_upload_text(upload), filename=upload.filename, message=message)
        if name == "extract_batch":
            if detection.kind != "batch":
                return {"error": "this upload holds a single record; use extract_tender"}
            view = run_batch(upload_id, chat_id=chat_id, emit=emit)
            out.batch_ids.append(view["id"])
            return {"batch": view}
        if detection.kind not in ("record", "notice", "batch") or not detection.records:
            return {"error": "no notice or scraper record found in this upload"}
        index = args.get("record_index") or 0
        if not isinstance(index, int) or not 0 <= index < len(detection.records):
            return {"error": f"record_index must be between 0 and {len(detection.records) - 1}"}
        record = dict(detection.records[index])
        script = args.get("script_name")
        if script:
            if script not in SCRIPT_NAMES:
                return {"error": f"unknown script_name {script!r}"}
            record["script_name"] = script
        if args.get("notice_url") and isinstance(args["notice_url"], str) and not record.get("notice_url"):
            record["notice_url"] = args["notice_url"][:2000]
        if args.get("crawled_at") and "crawled_at" not in detection.given:
            stamp = parse_crawled_at(args["crawled_at"])
            if stamp is None:
                return {"error": f"crawled_at {str(args['crawled_at'])[:40]!r} is not a readable date/time"}
            record["crawled_at"] = stamp
        record.update(detection.given)            # values the user typed win over the model's arguments
        missing = [f for f in ("script_name", "notice_url") if not record.get(f)]
        if missing:
            return {"error": "missing essential input(s): " + ", ".join(missing)
                    + " - ask the user (notice_url is required by the DGMarket schema)",
                    "missing": missing, **({"options": SCRIPT_NAMES} if "script_name" in missing else {})}
        try:
            view = extract_one(record, chat_id=chat_id, upload_id=upload_id, record_index=index, emit=emit)
        except InputError as exc:
            return {"error": str(exc)}
        out.result_ids.append(view["result_id"])
        out.clear_pending = True
        extra = {"detection_assumptions": detection.assumptions}
        if detection.given:
            extra["inputs_from_user"] = {k: (v if not isinstance(v, list) else f"{len(v)} attachment(s)")
                                         for k, v in detection.given.items()}
        if detection.problems:
            extra["inputs_not_used"] = detection.problems
        return result_summary(view) | extra
    if name == "get_result_field":
        loaded = load_result(str(args.get("result_id") or ""))
        if loaded is None or loaded[0].chat_id != chat_id:
            return {"error": "result not found in this chat"}
        value = _dig(loaded[2], str(args.get("field") or ""))
        text = json.dumps(value, ensure_ascii=False, default=str)
        return {"field": args.get("field"), "value": value if len(text) <= 4000 else text[:4000] + "…"}
    return {"error": f"unknown tool {name}"}


def claude_turn(*, chat_id: str, user_message_id: str, user_text: str, uploads: list[Upload],
                allowed_uploads: set[str], emit) -> TurnResult:
    cfg = get_config()
    out = TurnResult()
    client = get_anthropic_client()
    messages = history_messages(chat_id, exclude_id=user_message_id)
    current = "\n".join([user_text or "", *[upload_note(u) for u in uploads]]).strip() or "(no text)"
    if messages and messages[-1]["role"] == "user":
        messages[-1]["content"] += "\n\n" + current
    else:
        messages.append({"role": "user", "content": current})

    collected_text: list[str] = []
    for _round in range(MAX_TOOL_ROUNDS):
        try:
            with client.beta.messages.stream(
                model=cfg.chat_model,
                max_tokens=16000,
                system=PROMPT,
                tools=TOOLS,
                messages=messages,
                output_config={"effort": cfg.chat_effort},
                cache_control={"type": "ephemeral"},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                for event in stream:
                    if getattr(event, "type", None) == "text":
                        collected_text.append(event.text)
                        emit("token", text=event.text)
                response = stream.get_final_message()
        except ValueError as exc:       # tool input JSON the SDK could not parse at all
            raise ChatUnavailable(f"could not parse Claude's tool call ({exc})") from exc
        except anthropic.AuthenticationError as exc:
            raise ChatUnavailable("Claude authentication failed - check ANTHROPIC_API_KEY") from exc
        except anthropic.RateLimitError as exc:
            raise ChatUnavailable("Claude rate limit reached") from exc
        except anthropic.APIStatusError as exc:
            raise ChatUnavailable(f"Claude API error {exc.status_code}") from exc
        except anthropic.APIConnectionError as exc:
            raise ChatUnavailable("could not reach the Claude API") from exc

        _record_usage(chat_id, getattr(response, "model", None) or cfg.chat_model, getattr(response, "usage", None))
        if response.stop_reason == "refusal":
            emit("notice", message="Claude declined to answer this message.")
            break
        tool_uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
        if response.stop_reason == "max_tokens" and tool_uses:
            raise ChatUnavailable("Claude's tool call was cut off")
        if response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        if not tool_uses:
            break
        results = []
        for block in tool_uses:
            emit("tool", name=block.name)
            result = run_tool(block.name, block.input, chat_id=chat_id, emit=emit, out=out,
                              allowed_uploads=allowed_uploads, message=user_text)
            results.append({"type": "tool_result", "tool_use_id": block.id,
                            "content": json.dumps(result, ensure_ascii=False, default=str),
                            **({"is_error": True} if "error" in result else {})})
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": results})
        if collected_text and not collected_text[-1].endswith("\n"):
            collected_text.append("\n\n")
            emit("token", text="\n\n")
    out.text_parts.append("".join(collected_text).strip())
    return out
