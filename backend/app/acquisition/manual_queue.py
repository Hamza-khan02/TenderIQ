"""Human-in-the-loop queue for what automation must not or cannot do.

Tasks are created from extraction results (blocked / archived / missing critical attachments)
and from coverage reports (missed tenders). The operator opens the official URL in a normal
browser - completing any CAPTCHA themselves - saves the page or file and pastes/uploads it in
the chat, then marks the task resolved.
"""
from __future__ import annotations

from sqlmodel import col, select

from ..db import ManualTask, session, utcnow
from .blocking import MANUAL_HINT

HINTS = {
    **MANUAL_HINT,
    "archived": "restore the file from archive storage in the document store, then re-run the record",
    "missing_attachment": "check the notice page for the document, download it and upload it in the chat",
    "download_failed": "retry later; if it keeps failing download it manually and upload it in the chat",
    "missing_tender": "the official feed lists this notice but the scraper did not capture it; re-scrape it or open the "
                      "URL, save the page and paste it in the chat",
}


def _exists(db, kind: str, url: str) -> bool:
    return db.exec(select(ManualTask.id).where(ManualTask.kind == kind, ManualTask.url == url,
                                               ManualTask.status == "open")).first() is not None


def add_task(kind: str, url: str, *, source: str = "", title: str = "", detail: str = "", result_id: str | None = None,
             chat_id: str | None = None) -> bool:
    """Create an open task unless the same (kind, url) is already open. Returns True when created."""
    with session() as db:
        if url and _exists(db, kind, url):
            return False
        db.add(ManualTask(kind=kind, url=url, source=source, title=title[:300], detail=detail[:1000],
                          hint=HINTS.get(kind, ""), result_id=result_id, chat_id=chat_id))
        db.commit()
    return True


def tasks_from_result(payload: dict, result_id: str, chat_id: str | None) -> int:
    """Queue the critical attachment problems of one extraction result."""
    created = 0
    documents = (payload.get("documents") or {}).get("documents") or []
    record = payload.get("record") or {}
    title = record.get("notice_title") or record.get("local_title") or ""
    for doc in documents:
        if not doc.get("critical"):
            continue
        kind = None
        if doc.get("status") == "blocked":
            kind = doc.get("block_kind") or "waf_blocked"
        elif doc.get("status") == "archived":
            kind = "archived"
        elif doc.get("status") == "failed":
            kind = "download_failed"
        if kind:
            created += add_task(kind, doc.get("url", ""), source=payload.get("script_name", ""), title=title,
                                detail=f"{doc.get('name')}: {doc.get('detail')}", result_id=result_id, chat_id=chat_id)
    for kind_missing in (payload.get("documents") or {}).get("expected_missing") or []:
        created += add_task("missing_attachment", payload.get("notice_url", ""), source=payload.get("script_name", ""),
                            title=title, detail=f"expected a {kind_missing.upper()} document; the scraper attached none",
                            result_id=result_id, chat_id=chat_id)
    return created


def tasks_from_coverage(report: dict, limit: int = 500) -> int:
    created = 0
    for notice in report.get("missing", [])[:limit]:
        created += add_task("missing_tender", notice["url"], source=f"{report['family']}_{notice['kind']}",
                            title=notice.get("title", ""), detail=f"published {notice.get('published')}, "
                                                                   f"{notice.get('notice_type')}; buyer {notice.get('buyer')}")
    return created


def list_tasks(status: str | None = "open", limit: int = 500) -> list[dict]:
    with session() as db:
        query = select(ManualTask).order_by(col(ManualTask.created_at).desc()).limit(limit)
        if status:
            query = query.where(ManualTask.status == status)
        return [t.model_dump() for t in db.exec(query).all()]


def update_task(task_id: str, status: str, note: str = "") -> dict | None:
    with session() as db:
        task = db.get(ManualTask, task_id)
        if task is None:
            return None
        task.status, task.note = status, note[:1000]
        task.resolved_at = utcnow() if status != "open" else None
        db.add(task)
        db.commit()
        db.refresh(task)
        return task.model_dump()
