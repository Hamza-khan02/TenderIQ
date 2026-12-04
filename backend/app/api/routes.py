"""REST + SSE endpoints."""
from __future__ import annotations

import json
import threading
from datetime import date as date_type
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import col, delete, func, select

from ..chat.turn import handle_turn
from ..config import get_config
from ..db import Batch, Chat, ChatUsage, ExtractionRecord, Message, Upload, messages_for, session, utcnow
from ..engine import known_script_names, schema_fields
from ..events import EventStream, run_in_thread
from ..extraction.pipeline import InputError
from ..services import batch_view, extract_one, run_batch, view_payload
from ..storage import UploadError, get_upload, load_result, save_upload
from .deps import require_token

router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])
public = APIRouter(prefix="/api")

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


# --------------------------------------------------------------------------- models
class ChatCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class ChatPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class MessageIn(BaseModel):
    text: str = Field(default="", max_length=30_000_000)
    upload_ids: list[str] = Field(default_factory=list, max_length=20)


class ExtractIn(BaseModel):
    notice_text: str = Field(min_length=1)
    notice_url: str = ""
    attachments: list[dict] = Field(default_factory=list)
    script_name: str = Field(min_length=3, max_length=80)
    crawled_at: str | None = None


class BatchIn(BaseModel):
    upload_id: str
    chat_id: str | None = None


# --------------------------------------------------------------------------- health
@public.get("/health")
def health() -> dict:
    cfg = get_config()
    return {"status": "ok", **cfg.public(), "schema_fields": len(schema_fields()),
            "script_names": known_script_names(), "auth_required": bool(cfg.access_token)}


# --------------------------------------------------------------------------- chats
def chat_view(chat: Chat) -> dict:
    return {"id": chat.id, "title": chat.title, "created_at": chat.created_at, "updated_at": chat.updated_at}


def message_view(message: Message) -> dict:
    data = message.data
    view = {"id": message.id, "role": message.role, "content": message.content,
            "created_at": message.created_at, "attachments": data.get("attachments", []),
            "question": data.get("question"), "mode": data.get("mode"), "results": [], "batches": []}
    for rid in data.get("result_ids", []):
        loaded = load_result(rid)
        if loaded:
            view["results"].append(view_payload(loaded[1], rid))
    with session() as db:
        for bid in data.get("batch_ids", []):
            batch = db.get(Batch, bid)
            if batch:
                view["batches"].append(batch_view(batch))
    return view


@router.get("/chats")
def list_chats() -> list[dict]:
    with session() as db:
        chats = db.exec(select(Chat).order_by(col(Chat.updated_at).desc()).limit(200)).all()
    return [chat_view(c) for c in chats]


@router.post("/chats", status_code=201)
def create_chat(body: ChatCreate | None = None) -> dict:
    chat = Chat(title=(body.title if body and body.title else "New chat"))
    with session() as db:
        db.add(chat)
        db.commit()
    return chat_view(chat)


def _chat(chat_id: str) -> Chat:
    with session() as db:
        chat = db.get(Chat, chat_id)
    if chat is None:
        raise HTTPException(404, "chat not found")
    return chat


@router.get("/chats/{chat_id}")
def get_chat(chat_id: str) -> dict:
    chat = _chat(chat_id)
    with session() as db:
        messages = messages_for(db, chat_id)
    lock = _chat_locks.get(chat_id)
    # busy: a message is still being processed (e.g. the page was reloaded or another chat was opened meanwhile)
    return chat_view(chat) | {"messages": [message_view(m) for m in messages], "busy": bool(lock and lock.locked())}


@router.patch("/chats/{chat_id}")
def rename_chat(chat_id: str, body: ChatPatch) -> dict:
    _chat(chat_id)
    with session() as db:
        chat = db.get(Chat, chat_id)
        chat.title = body.title.strip()
        chat.title_locked = True
        chat.updated_at = utcnow()
        db.add(chat)
        db.commit()
    return chat_view(chat)


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: str) -> Response:
    _chat(chat_id)
    with session() as db:
        db.exec(delete(Message).where(Message.chat_id == chat_id))
        db.exec(delete(ChatUsage).where(ChatUsage.chat_id == chat_id))
        chat = db.get(Chat, chat_id)
        db.delete(chat)
        db.commit()
    return Response(status_code=204)


_chat_locks: dict[str, threading.Lock] = {}


@router.post("/chats/{chat_id}/messages")
def send_message(chat_id: str, body: MessageIn) -> StreamingResponse:
    _chat(chat_id)
    if not body.text.strip() and not body.upload_ids:
        raise HTTPException(422, "send some text or an attachment")
    lock = _chat_locks.setdefault(chat_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "this chat is still answering the previous message")
    stream = EventStream()

    def work(s: EventStream) -> None:
        try:
            handle_turn(s, chat_id=chat_id, text=body.text, upload_ids=body.upload_ids)
        finally:
            lock.release()

    run_in_thread(stream, work)
    return StreamingResponse(stream.iter_sse(), media_type="text/event-stream", headers=SSE_HEADERS)


# --------------------------------------------------------------------------- uploads
@router.post("/uploads", status_code=201)
async def upload_file(file: UploadFile = File(...), chat_id: str | None = Form(default=None)) -> dict:
    cfg = get_config()
    limit = int(cfg.max_upload_mb * 1024 * 1024)
    data = await file.read(limit + 1)
    if chat_id:
        _chat(chat_id)
    try:
        upload, detection = save_upload(data, file.filename or "upload", chat_id=chat_id)
    except UploadError as exc:
        raise HTTPException(413 if "larger" in str(exc) else 415, str(exc)) from exc
    return {"id": upload.id, "filename": upload.filename, "size": upload.size, "kind": upload.kind,
            "summary": detection.summary()}


# --------------------------------------------------------------------------- results
@router.get("/results/{result_id}")
def get_result(result_id: str) -> dict:
    loaded = load_result(result_id)
    if loaded is None:
        raise HTTPException(404, "result not found")
    return view_payload(loaded[1], result_id)


@router.get("/results/{result_id}/download")
def download_result(result_id: str) -> Response:
    loaded = load_result(result_id)
    if loaded is None:
        raise HTTPException(404, "result not found")
    row, _payload, output = loaded
    name = f"{row.script_name or 'tender'}_{row.status}_{result_id[:8]}.json"
    return Response(json.dumps(output, ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/extract")
def extract_direct(body: ExtractIn) -> dict:
    """Programmatic use: the five inputs in, the validated record (and status) out."""
    try:
        view = extract_one(body.model_dump(), chat_id=None, upload_id=None)
    except InputError as exc:
        raise HTTPException(422, str(exc)) from exc
    loaded = load_result(view["result_id"])
    return view | {"output": loaded[2] if loaded else None}


# --------------------------------------------------------------------------- batches
@router.post("/batches", status_code=202)
def start_batch(body: BatchIn) -> dict:
    if get_upload(body.upload_id) is None:
        raise HTTPException(404, "upload not found")
    batch = Batch(chat_id=body.chat_id, upload_id=body.upload_id)
    with session() as db:
        db.add(batch)
        db.commit()

    def work() -> None:
        try:
            run_batch(body.upload_id, chat_id=body.chat_id, batch_id=batch.id)
        except Exception as exc:  # recorded on the batch row
            with session() as db:
                row = db.get(Batch, batch.id)
                row.status, row.error = "failed", f"{type(exc).__name__}: {exc}"[:500]
                db.add(row)
                db.commit()

    threading.Thread(target=work, daemon=True).start()
    return batch_view(batch)


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str) -> dict:
    with session() as db:
        batch = db.get(Batch, batch_id)
    if batch is None:
        raise HTTPException(404, "batch not found")
    return batch_view(batch)


@router.get("/batches/{batch_id}/download")
def download_batch(batch_id: str) -> FileResponse:
    with session() as db:
        batch = db.get(Batch, batch_id)
    if batch is None or not batch.zip_path or not Path(batch.zip_path).is_file():
        raise HTTPException(404, "batch output not ready")
    return FileResponse(batch.zip_path, media_type="application/zip", filename=Path(batch.zip_path).name)


# --------------------------------------------------------------------------- operations
class CoverageIn(BaseModel):
    family: str = Field(pattern=r"^(eu_tedeuropa|gb_findtenserv)$")
    date_from: date_type
    date_to: date_type
    upload_id: str | None = None
    batch_id: str | None = None
    kinds: list[str] | None = None
    queue_missing: bool = False


class TaskPatch(BaseModel):
    status: str = Field(pattern=r"^(open|resolved|dismissed)$")
    note: str = Field(default="", max_length=1000)


@router.get("/sources/health")
def sources_health() -> list[dict]:
    """Reachability of each portal and official feed from this server (direct or via DG_SOURCE_PROXIES)."""
    from ..acquisition.health import check_all
    return check_all()


@router.post("/coverage")
def coverage(body: CoverageIn) -> dict:
    """Which notices did the scraper miss? Official feed vs. a scraper upload or a processed batch."""
    from ..acquisition.manual_queue import tasks_from_coverage
    from ..coverage.official import FeedError
    from ..coverage.service import run_report, summary
    if (body.date_to - body.date_from).days > 7 or body.date_to < body.date_from:
        raise HTTPException(422, "choose a date range of at most 8 days")
    try:
        report = run_report(body.family, body.date_from, body.date_to, upload_id=body.upload_id,
                            batch_id=body.batch_id, kinds=set(body.kinds) if body.kinds else None)
    except FeedError as exc:
        raise HTTPException(502, f"official feed unavailable: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    queued = tasks_from_coverage(report) if body.queue_missing else 0
    return summary(report) | {"queued_tasks": queued}


@router.get("/coverage/{report_id}/missing.csv")
def coverage_csv(report_id: str) -> Response:
    from ..coverage.reconcile import missing_csv
    from ..coverage.service import load_report
    report = load_report(report_id)
    if report is None:
        raise HTTPException(404, "coverage report not found")
    name = f"missing_{report['family']}_{report['date_from']}_{report['date_to']}.csv"
    return Response(missing_csv(report), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/manual-queue")
def manual_queue(status: str | None = "open") -> list[dict]:
    from ..acquisition.manual_queue import list_tasks
    return list_tasks(None if status == "all" else status)


@router.patch("/manual-queue/{task_id}")
def manual_queue_update(task_id: str, body: TaskPatch) -> dict:
    from ..acquisition.manual_queue import update_task
    task = update_task(task_id, body.status, body.note)
    if task is None:
        raise HTTPException(404, "task not found")
    return task


# --------------------------------------------------------------------------- usage
@router.get("/usage")
def usage(chat_id: str | None = None) -> dict:
    with session() as db:
        ext = select(func.count(), func.coalesce(func.sum(ExtractionRecord.cost_usd), 0.0),
                     func.coalesce(func.sum(ExtractionRecord.input_tokens), 0),
                     func.coalesce(func.sum(ExtractionRecord.output_tokens), 0))
        chat = select(func.count(), func.coalesce(func.sum(ChatUsage.cost_usd), 0.0),
                      func.coalesce(func.sum(ChatUsage.input_tokens), 0),
                      func.coalesce(func.sum(ChatUsage.output_tokens), 0))
        if chat_id:
            ext = ext.where(ExtractionRecord.chat_id == chat_id)
            chat = chat.where(ChatUsage.chat_id == chat_id)
        e_count, e_cost, e_in, e_out = db.exec(ext).one()
        c_count, c_cost, c_in, c_out = db.exec(chat).one()
    return {
        "extractions": {"records": e_count, "cost_usd": round(e_cost, 6), "input_tokens": e_in, "output_tokens": e_out},
        "chat": {"calls": c_count, "cost_usd": round(c_cost, 6), "input_tokens": c_in, "output_tokens": c_out},
        "total_cost_usd": round(e_cost + c_cost, 6),
    }
