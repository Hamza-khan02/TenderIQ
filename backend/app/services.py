"""Extraction services used by the chat and the REST API: single records and batches."""
from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Callable

from tender_extractor.ingest.dedup import deduplicate

from .acquisition.fetcher import DGFetcher
from .acquisition.manual_queue import tasks_from_result

from .config import get_config
from .db import Batch, session, utcnow
from .engine import LoadedRecord, make_settings, seed_download_cache
from .extraction.pipeline import InputError, process, raw_from_inputs
from .llm.usage import Usage
from .storage import get_upload, load_upload_text, local_documents, save_result

Emit = Callable[..., None]
VIEW_TEXT_LIMIT = 3000          # notice_text shown in the chat is shortened; downloads are complete

_settings_lock = threading.Lock()
_settings = None


def engine_settings():
    global _settings
    with _settings_lock:
        if _settings is None:
            _settings = make_settings()
            seed_download_cache(_settings)
        return _settings


def view_payload(payload: dict, result_id: str) -> dict:
    """The payload for the chat UI: same data, long ``notice_text`` shortened (download has it all)."""
    record = dict(payload["record"])
    truncated = []
    text = record.get("notice_text")
    if isinstance(text, str) and len(text) > VIEW_TEXT_LIMIT:
        record["notice_text"] = text[:VIEW_TEXT_LIMIT] + f"… [{len(text) - VIEW_TEXT_LIMIT} more characters in the download]"
        truncated.append("notice_text")
    return {**payload, "record": record, "truncated_fields": truncated, "result_id": result_id}


def extract_one(inputs: dict, *, chat_id: str | None, upload_id: str | None, record_index: int = 0,
                emit: Emit | None = None, mode: str | None = None) -> dict:
    """Run the pipeline on one record, persist it, return the UI payload (with ``result_id``)."""
    emit = emit or (lambda *a, **k: None)
    raw = raw_from_inputs(inputs, source_file=upload_id or "chat", index=record_index)
    emit("stage", stage="detecting", label=f"Inputs ready: {raw.script_name}")
    outcome = process(raw, mode, settings=engine_settings(),
                      on_stage=lambda stage, label: emit("stage", stage=stage, label=label),
                      local_documents=local_documents(upload_id))
    payload = outcome.to_api()
    row = save_result(payload, outcome.output(), chat_id=chat_id, upload_id=upload_id, record_index=record_index)
    queued = tasks_from_result(payload, row.id, chat_id)
    if queued:
        emit("notice", message=f"{queued} item(s) added to the manual queue (blocked, archived or missing attachments)")
    view = view_payload(payload, row.id)
    emit("result", result=view)
    return view


# --------------------------------------------------------------------------------------- batches
def _batch_records(upload_id: str) -> list[LoadedRecord]:
    from .chat.input_parser import detect
    upload = get_upload(upload_id)
    if upload is None:
        raise InputError("upload not found")
    detection = detect(load_upload_text(upload), filename=upload.filename)
    if detection.kind not in ("batch", "record"):
        raise InputError("this upload is not a scraper JSON file")
    loaded = []
    for index, item in enumerate(detection.records):
        try:
            raw = raw_from_inputs(item, source_file=upload.filename, index=index)
        except InputError:
            continue
        loaded.append(LoadedRecord(raw=raw, gold={}))
    return loaded


def _update_batch(batch_id: str, **values) -> Batch:
    with session() as db:
        batch = db.get(Batch, batch_id)
        for key, value in values.items():
            setattr(batch, key, value)
        db.add(batch)
        db.commit()
        db.refresh(batch)
        return batch


def batch_view(batch: Batch) -> dict:
    return {
        "id": batch.id, "status": batch.status, "total": batch.total, "done": batch.done,
        "valid": batch.valid, "review": batch.review, "failed": batch.failed, "skipped": batch.skipped,
        "duplicates": batch.duplicates, "cost_usd": round(batch.cost_usd, 4), "error": batch.error,
        "download_ready": bool(batch.zip_path),
    }


def run_batch(upload_id: str, *, chat_id: str | None, emit: Emit | None = None, mode: str | None = None,
              batch_id: str | None = None) -> dict:
    cfg = get_config()
    emit = emit or (lambda *a, **k: None)
    records = _batch_records(upload_id)
    unique, duplicates = deduplicate(records)
    if batch_id is None:
        batch = Batch(chat_id=chat_id, upload_id=upload_id)
        with session() as db:
            db.add(batch)
            db.commit()
        batch_id = batch.id
    batch = _update_batch(batch_id, status="running", total=len(unique), duplicates=duplicates)
    emit("batch", batch=batch_view(batch))

    settings = engine_settings()
    fetcher = DGFetcher(settings)            # shared: one connection pool, per-host pacing, proxies
    usage_total = Usage()
    outputs: dict[tuple[str, str], list[dict]] = defaultdict(list)
    reasons: Counter = Counter()
    counts = Counter()
    stage_seconds: Counter = Counter()
    doc_status: Counter = Counter()
    lock = threading.Lock()
    stop = threading.Event()
    started = time.monotonic()

    def one(loaded: LoadedRecord):
        if stop.is_set():
            return None
        outcome = process(loaded.raw, mode, settings=settings, fetcher=fetcher)
        return loaded, outcome

    try:
        with ThreadPoolExecutor(max_workers=max(1, cfg.batch_workers)) as pool:
            futures = [pool.submit(one, item) for item in unique]
            for future in as_completed(futures):
                try:
                    got = future.result()
                except Exception as exc:  # one broken record never stops the batch
                    with lock:
                        counts["failed"] += 1
                    emit("batch_error", message=f"{type(exc).__name__}: {exc}"[:300])
                    got = None
                if got is None:
                    if stop.is_set():
                        with lock:
                            counts["skipped"] += 1
                else:
                    loaded, outcome = got
                    payload = outcome.to_api()
                    row = save_result(payload, outcome.output(), chat_id=chat_id, upload_id=upload_id,
                                      record_index=loaded.raw.index, batch_id=batch_id)
                    counts["queued"] += tasks_from_result(payload, row.id, chat_id)
                    with lock:
                        outputs[(outcome.status, loaded.raw.script_name)].append(outcome.output())
                        counts[outcome.status] += 1
                        usage_total.merge(outcome.usage)
                        stage_seconds.update(outcome.timings)
                        for doc in (outcome.documents or {}).get("documents", []):
                            doc_status[doc["status"]] += 1
                        for reason in outcome.result.review_reasons:
                            reasons[reason["reason"] if reason["reason"] != "schema_violation"
                                    else f"schema: {reason['field']}"] += 1
                        if usage_total.cost_usd >= cfg.max_cost_per_batch and not stop.is_set():
                            stop.set()
                            emit("batch_notice", message=f"Cost cap of ${cfg.max_cost_per_batch:.2f} reached; "
                                                         "remaining records were skipped.")
                done = counts["valid"] + counts["review"] + counts["failed"] + counts["skipped"]
                batch = _update_batch(batch_id, done=done, valid=counts["valid"], review=counts["review"],
                                      failed=counts["failed"], skipped=counts["skipped"],
                                      cost_usd=usage_total.cost_usd)
                emit("batch", batch=batch_view(batch))
    finally:
        fetcher.close()

    elapsed = time.monotonic() - started
    processed = counts["valid"] + counts["review"]
    performance = {
        "seconds": round(elapsed, 1),
        "records_per_minute": round(processed / elapsed * 60, 1) if elapsed > 0 else None,
        "workers": cfg.batch_workers,
        # summed over records (workers run in parallel, so this can exceed the wall-clock time)
        "stage_seconds": {k: round(v, 1) for k, v in stage_seconds.most_common()},
        "attachments": dict(doc_status),
    }
    zip_path = _write_zip(batch_id, outputs, {
        "batch_id": batch_id, "records": len(records), "unique": len(unique), "duplicates": duplicates,
        "valid": counts["valid"], "review": counts["review"], "failed": counts["failed"],
        "skipped": counts["skipped"], "usage": usage_total.as_dict(),
        "top_review_reasons": reasons.most_common(10), "performance": performance,
        "manual_queue_tasks": counts["queued"],
    })
    batch = _update_batch(batch_id, status="stopped" if stop.is_set() else "done", zip_path=str(zip_path),
                          finished_at=utcnow())
    view = batch_view(batch) | {"top_review_reasons": reasons.most_common(6), "usage": usage_total.as_dict(),
                                "performance": performance, "manual_queue_tasks": counts["queued"]}
    emit("batch", batch=view)
    return view


def _write_zip(batch_id: str, outputs: dict, summary: dict) -> Path:
    """Same layout and file naming as the engine CLI: ``valid|review/<script_name>_<stamp>.json``."""
    cfg = get_config()
    stamp = datetime.now().strftime("%Y-%m-%d-%H-%M-%S")
    folder = cfg.results_dir / batch_id
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"batch_{stamp}.zip"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for (status, script), items in sorted(outputs.items()):
            archive.writestr(f"{status}/{script}_{stamp}.json", json.dumps(items, ensure_ascii=False, indent=1))
        archive.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=1))
    target.write_bytes(buffer.getvalue())
    return target
