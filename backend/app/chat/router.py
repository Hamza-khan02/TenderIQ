"""Deterministic conversation handling (rules-only and demo modes, and the AI-chat fallback).

It does what the AI chat loop would do, without a model: extract when the inputs are there,
ask one short question when an essential input (source or notice URL) is missing,
otherwise explain how to use the assistant. Replies are templates built from the real
results - nothing is invented.
"""
from __future__ import annotations

from ..config import get_config
from ..db import Upload
from ..extraction.pipeline import InputError
from ..services import extract_one, run_batch
from ..storage import load_upload_text
from .common import describe_reason, script_options
from .input_parser import detect, first_url, message_fields, resolve_script_answer

HELP = (
    "Paste a tender notice (HTML or page text) or a scraper JSON record, or attach a file (HTML, text, JSON, "
    "PDF, Word, image or ZIP), and I'll generate the complete validated DGMarket JSON (72 fields).\n\n"
    "Tip: include the notice URL in your message — it is required by the DGMarket schema and lets me "
    "recognise the source automatically. You can also state any input yourself, one per line:\n\n"
    "```\nnotice_url: https://...\nscript_name: in_ireps_spn\ncrawled_at: 2026-01-30T10:30:00Z\n"
    "notice_text: <paste the notice here>\n```"
)


class TurnResult:
    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.result_ids: list[str] = []
        self.batch_ids: list[str] = []
        self.question: dict | None = None
        self.pending: dict | None = None        # new pending state for the chat
        self.clear_pending = False

    @property
    def text(self) -> str:
        return "\n\n".join(p for p in self.text_parts if p)


def mode_note(mode: str) -> str:
    if mode == "rules":
        return ("_Rules-only mode: AI gap-filling, English translation and CPV classification were skipped. "
                "Configure Claude or a LiteLLM provider in backend/.env to enable them._")
    if mode == "mock":
        return "_Demo mode: AI steps ran with a mock model that fills nothing, so results are marked for review._"
    return ""


def unique_reasons(reasons: list[dict]) -> list[dict]:
    seen, out = set(), []
    for reason in reasons:
        key = (reason.get("field"), reason.get("reason"), reason.get("detail") if reason.get("reason") == "schema_violation" else "")
        if key not in seen:
            seen.add(key)
            out.append(reason)
    return out


def result_text(view: dict) -> str:
    status = view["status"]
    record = view.get("record") or {}
    title = record.get("notice_title") or record.get("local_title") or "the tender"
    if status == "valid":
        lines = [f"Your tender has been processed successfully — **{view['field_count']} fields generated** "
                 f"and validated against the DGMarket schema.",
                 f"**{title[:160]}** · `{view['script_name']}`"]
    else:
        lines = [f"I extracted **{title[:120]}** ({view['field_count']} fields), but it needs **review** before "
                 f"publishing:"]
    reasons = unique_reasons(view.get("review_reasons") or [])
    for reason in reasons[:8]:
        lines.append(f"- {describe_reason(reason)}")
    if len(reasons) > 8:
        lines.append(f"- … and {len(reasons) - 8} more (see the result card)")
    if view.get("ai_fields"):
        who = "Claude" if view.get("mode") == "claude" else "The AI model"
        lines.append(f"{who} filled {len(view['ai_fields'])} field(s); they are marked *AI* in the result.")
    return "\n".join(lines)


def ask_for(missing: list[str], upload: Upload, family: str | None, known: dict, out: TurnResult) -> None:
    parts = []
    if "notice_url" in missing:
        parts.append("the **notice URL** (the DGMarket schema requires it, and it is used to fetch attachments)")
    if "script_name" in missing:
        hint = f" — it looks like **{family}**, but I can't tell the notice type" if family else ""
        parts.append(f"which **source** the notice is from{hint}")
    out.text_parts.append("I found the notice, but I still need " + " and ".join(parts) + ".")
    out.question = {
        "fields": missing, "upload_id": upload.id,
        "text": "Paste the notice URL" if missing == ["notice_url"] else "Which source is this notice from?",
        "options": script_options(family) if "script_name" in missing else [],
    }
    out.pending = {"upload_id": upload.id, "missing": missing, "family": family, **known}


def extract_upload(upload: Upload, message: str, chat_id: str, emit, out: TurnResult,
                   overrides: dict | None = None, record_index: int = 0) -> None:
    overrides = {k: v for k, v in (overrides or {}).items() if v}
    detection = detect(load_upload_text(upload), message=message, filename=upload.filename)
    if detection.kind == "batch":
        emit("stage", stage="batch", label=f"Processing {len(detection.records)} records from {upload.filename}")
        view = run_batch(upload.id, chat_id=chat_id, emit=emit)
        out.batch_ids.append(view["id"])
        out.text_parts.append(
            f"Processed **{view['total']} records** from `{upload.filename}`: "
            f"**{view['valid']} valid**, **{view['review']} for review**"
            + (f", {view['failed']} failed" if view["failed"] else "")
            + (f", {view['skipped']} skipped (cost cap)" if view["skipped"] else "")
            + (f"; {view['duplicates']} re-crawled duplicates removed" if view["duplicates"] else "")
            + ". Download the zip from the batch card.")
        return
    if detection.kind not in ("record", "notice"):
        out.text_parts.append(f"I couldn't find a tender notice or scraper record in `{upload.filename}`.")
        return
    record = dict(detection.records[min(record_index, len(detection.records) - 1)])
    record.update({k: v for k, v in overrides.items() if k != "given"})
    record.update(overrides.get("given") or {})    # values stated before the question
    record.update(detection.given)                # what the user states in this message wins
    if detection.problems:
        emit("notice", message="Not used: " + "; ".join(detection.problems))
    missing = [f for f in ("notice_url", "script_name") if not record.get(f)]
    if missing:
        known = {k: record.get(k) for k in ("script_name", "notice_url") if record.get(k)}
        stated = {**(overrides.get("given") or {}), **detection.given}    # kept for the answer turn
        ask_for(missing, upload, detection.family, known | ({"given": stated} if stated else {}), out)
        if detection.problems:
            out.text_parts.append("_Not used: " + "; ".join(detection.problems) + "._")
        return
    if detection.given:
        emit("notice", message="Using your values: " + ", ".join(f"{k} = {short_value(v)}"
                                                                 for k, v in detection.given.items()))
    if detection.assumptions:
        emit("notice", message="; ".join(detection.assumptions))
    try:
        view = extract_one(record, chat_id=chat_id, upload_id=upload.id, record_index=record_index, emit=emit)
    except InputError as exc:
        out.text_parts.append(f"I can't process this record yet: {exc}.")
        return
    out.result_ids.append(view["result_id"])
    out.clear_pending = True
    text = result_text(view)
    assumptions = [a for a in detection.assumptions if "script_name" not in overrides or "notice type" not in a]
    if assumptions:
        text += "\n\n_Assumed: " + "; ".join(assumptions) + ". Tell me if that's wrong and I'll redo it._"
    if detection.problems:
        text += "\n\n_Not used: " + "; ".join(detection.problems) + "._"
    out.text_parts.append(text)


def short_value(value) -> str:
    if isinstance(value, list):
        return f"{len(value)} attachment(s)"
    text = str(value)
    return text if len(text) <= 70 else text[:67] + "…"


def deterministic_turn(*, message: str, uploads: list[Upload], pending: dict, chat_id: str, emit,
                       resolve_upload) -> TurnResult:
    out = TurnResult()
    mode = get_config().ai_mode
    if uploads:
        for upload in uploads:
            extract_upload(upload, message, chat_id, emit, out)
    elif pending.get("upload_id"):
        upload = resolve_upload(pending["upload_id"])
        known = {"script_name": pending.get("script_name"), "notice_url": pending.get("notice_url"),
                 "given": pending.get("given")}
        if "script_name" in pending.get("missing", []):
            known["script_name"] = resolve_script_answer(message, pending.get("family")) or known["script_name"]
        if "notice_url" in pending.get("missing", []):
            known["notice_url"] = first_url(message) or known["notice_url"]
        if upload is None:
            out.text_parts.append("I can't find the earlier attachment any more — please upload it again.")
            out.clear_pending = True
        else:
            extract_upload(upload, message, chat_id, emit, out, overrides=known)
    else:
        given, problems = message_fields(message)
        if given:
            out.text_parts.append(
                "I have " + ", ".join(f"**{k}** = `{short_value(v)}`" for k, v in given.items())
                + ", but no notice to apply them to. Send the notice (paste it, or attach the `notice_text` file, "
                  "HTML, PDF or ZIP) in the same message as these values.")
        else:
            out.text_parts.append(HELP)
        if problems:
            out.text_parts.append("_Not used: " + "; ".join(problems) + "._")
    note = mode_note(mode) if (out.result_ids or out.batch_ids) else ""
    if note:
        out.text_parts.append(note)
    return out
