"""One chat turn, end to end (runs in a worker thread; talks to the browser through events)."""
from __future__ import annotations

import json

from ..config import get_config
from ..db import Chat, Message, Upload, dumps, session, utcnow
from ..events import EventStream
from ..storage import UploadError, field_upload_values, get_upload, load_result, save_upload
from .input_parser import split_pasted
from .router import TurnResult, deterministic_turn, mode_note


def _title_from(text: str) -> str:
    line = " ".join((text or "").split())
    return (line[:60] + "…") if len(line) > 60 else line


def handle_turn(stream: EventStream, *, chat_id: str, text: str, upload_ids: list[str]) -> None:
    cfg = get_config()
    emit = stream.emit
    instruction, payload = split_pasted(text or "")

    with session() as db:
        chat = db.get(Chat, chat_id)
        if chat is None:
            emit("error", message="chat not found")
            return
        pending = chat.pending

    uploads: list[Upload] = []
    for upload_id in upload_ids:
        upload = get_upload(upload_id)
        if upload is None or (upload.chat_id and upload.chat_id != chat_id):
            emit("error", message="an attachment could not be found; please upload it again")
            return
        uploads.append(upload)
    if payload is not None:
        is_json = payload.lstrip()[:1] in ("[", "{")
        try:
            upload, _ = save_upload(payload.encode("utf-8"), "pasted.json" if is_json else "pasted.html",
                                    chat_id=chat_id, message=instruction, pasted=True)
        except UploadError as exc:
            emit("error", message=str(exc))
            return
        uploads.append(upload)

    # attach uploads to this chat and store the user message
    shown_text = instruction if payload is not None else (text or "")
    with session() as db:
        for upload in uploads:
            if upload.chat_id is None:
                row = db.get(Upload, upload.id)
                row.chat_id = chat_id
                db.add(row)
        user_msg = Message(chat_id=chat_id, role="user", content=shown_text,
                           data_json=dumps({"upload_ids": [u.id for u in uploads],
                                            "attachments": [{"id": u.id, "filename": u.filename, "size": u.size,
                                                             "kind": u.kind, "summary": u.summary} for u in uploads],
                                            "pasted": payload is not None}))
        db.add(user_msg)
        chat = db.get(Chat, chat_id)
        if chat.title == "New chat" and not uploads and shown_text.strip():
            chat.title = _title_from(shown_text)       # with content, the tender title is used once extracted
        chat.updated_at = utcnow()
        db.add(chat)
        db.commit()
    emit("user_message", id=user_msg.id, attachments=[u.id for u in uploads])

    allowed = _chat_upload_ids(chat_id)
    # files named after an input (script_name, crawled_at.txt, notice_url, attachments.json) are not
    # notices: their values are applied as if typed in the message ("script_name: in_ireps_spn")
    stated = field_upload_values(uploads)
    uploads = [u for u in uploads if u.kind != "field"]
    work_text = "\n".join([shown_text, *(f"{k}: {json.dumps(v) if isinstance(v, list) else v}"
                                         for k, v in stated.items())]).strip()
    shown_text = work_text
    out: TurnResult
    used_mode = cfg.ai_mode
    if cfg.ai_mode in ("claude", "litellm"):
        from .common import ChatUnavailable
        if cfg.ai_mode == "claude":
            from .claude_chat import claude_turn as ai_turn
            label = "Claude chat"
        else:
            from .litellm_chat import litellm_turn as ai_turn      # imported only when LiteLLM is in use
            label = "LiteLLM chat"
        try:
            out = ai_turn(chat_id=chat_id, user_message_id=user_msg.id, user_text=shown_text,
                          uploads=uploads, allowed_uploads=allowed, emit=emit)
        except ChatUnavailable as exc:
            emit("notice", message=f"{label} unavailable ({exc}); handled this message with the built-in assistant"
                                   + (" - extraction still uses the AI provider." if cfg.ai_mode == "litellm" else "."))
            used_mode = "fallback"
            out = deterministic_turn(message=shown_text, uploads=uploads, pending=pending, chat_id=chat_id,
                                     emit=emit, resolve_upload=get_upload)
            _stream_text(emit, out.text)
    else:
        out = deterministic_turn(message=shown_text, uploads=uploads, pending=pending, chat_id=chat_id,
                                 emit=emit, resolve_upload=get_upload)
        _stream_text(emit, out.text)

    if out.question:
        emit("question", question=out.question)

    with session() as db:
        reply = Message(chat_id=chat_id, role="assistant", content=out.text,
                        data_json=dumps({"result_ids": out.result_ids, "batch_ids": out.batch_ids,
                                         "question": out.question, "mode": used_mode}))
        db.add(reply)
        chat = db.get(Chat, chat_id)
        if out.pending is not None:
            chat.pending_json = dumps(out.pending)
        elif out.clear_pending:
            chat.pending_json = "{}"
        if not chat.title_locked and not chat.auto_titled and out.result_ids:
            loaded = load_result(out.result_ids[0])
            record = (loaded[1].get("record") or {}) if loaded else {}
            tender_title = _title_from(record.get("notice_title") or record.get("local_title") or "")
            if tender_title:
                chat.title, chat.auto_titled = tender_title, True
        elif chat.title == "New chat" and uploads:
            chat.title = _title_from(uploads[0].filename if not uploads[0].filename.startswith("pasted")
                                     else (shown_text or "Pasted tender"))
        chat.updated_at = utcnow()
        db.add(chat)
        db.commit()
    emit("assistant_message", id=reply.id, title=chat.title)


def _stream_text(emit, text: str, chunk: int = 48) -> None:
    for start in range(0, len(text), chunk):
        emit("token", text=text[start:start + chunk])


def _chat_upload_ids(chat_id: str) -> set[str]:
    from sqlmodel import select
    with session() as db:
        return set(db.exec(select(Upload.id).where(Upload.chat_id == chat_id)))


__all__ = ["handle_turn", "mode_note"]
