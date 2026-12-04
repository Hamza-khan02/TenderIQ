"""Coverage reports: run, store, export."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from sqlmodel import select

from ..chat.input_parser import detect
from ..config import get_config
from ..db import ExtractionRecord, new_id, session
from ..storage import get_upload, load_result, load_upload_text
from .reconcile import reconcile


def _dir() -> Path:
    folder = get_config().var_dir / "coverage"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def records_from_upload(upload_id: str) -> list[dict]:
    upload = get_upload(upload_id)
    if upload is None:
        raise ValueError("upload not found")
    detection = detect(load_upload_text(upload), filename=upload.filename)
    if detection.kind not in ("batch", "record"):
        raise ValueError("the upload is not a scraper JSON file")
    return detection.records


def records_from_batch(batch_id: str) -> list[dict]:
    with session() as db:
        ids = list(db.exec(select(ExtractionRecord.id).where(ExtractionRecord.batch_id == batch_id)))
    records = []
    for result_id in ids:
        loaded = load_result(result_id)
        if loaded:
            record = loaded[1].get("record") or {}
            records.append({"notice_url": record.get("notice_url"), "script_name": record.get("script_name")})
    return records


def run_report(family: str, day_from: date, day_to: date, *, upload_id: str | None = None,
               batch_id: str | None = None, kinds: set[str] | None = None) -> dict:
    records = None
    if upload_id:
        records = records_from_upload(upload_id)
    elif batch_id:
        records = records_from_batch(batch_id)
    report = reconcile(family, day_from, day_to, records, kinds)
    report["id"] = new_id()
    report["scraped_from"] = {"upload_id": upload_id, "batch_id": batch_id}
    (_dir() / f"{report['id']}.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return report


def load_report(report_id: str) -> dict | None:
    if not report_id.isalnum():
        return None
    path = _dir() / f"{report_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def summary(report: dict, sample: int = 100) -> dict:
    out = {k: v for k, v in report.items() if k != "missing"}
    out["missing_sample"] = report.get("missing", [])[:sample]
    return out
