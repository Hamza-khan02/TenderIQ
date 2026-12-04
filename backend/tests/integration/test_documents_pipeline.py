"""Full pipeline with real attachment downloads (local HTTP server) and real OCR."""
import pytest

from app.acquisition.manual_queue import list_tasks, tasks_from_result
from app.engine import make_settings
from app.extraction.pipeline import process
from tests.docfixtures import CAPTCHA_PAGE, FRENCH_LINES, LocalServer, scanned_pdf

pytestmark = pytest.mark.gold


def test_scanned_attachment_fills_missing_fields_and_blocked_one_is_queued(gold_records):
    # a French tender notice whose page states no estimated value
    loaded = next(r for r in gold_records if r.raw.script_name == "fr_marcheson_spn" and not r.gold.get("est_amount"))
    routes = {
        "/rc.pdf": (200, "application/pdf", scanned_pdf(FRENCH_LINES), {}),
        "/cctp.pdf": (200, "application/pdf", CAPTCHA_PAGE, {}),
    }
    with LocalServer(routes) as srv:
        raw = loaded.raw
        raw.attachments = [
            {"external_url": srv.url("/rc.pdf"), "file_name": "RC.pdf", "file_description": "Règlement de la consultation"},
            {"external_url": srv.url("/cctp.pdf"), "file_name": "CCTP.pdf", "file_description": "CCTP technique"},
        ]
        settings = make_settings(offline=False, download_retries=1)
        outcome = process(raw, "rules", settings=settings)
    record = outcome.result.record
    docs = {d["name"]: d for d in outcome.documents["documents"]}
    assert docs["RC.pdf"]["status"] == "ok" and docs["RC.pdf"]["ocr_pages"] == 1
    assert docs["CCTP.pdf"]["status"] == "blocked" and docs["CCTP.pdf"]["block_kind"] == "captcha"
    assert record["est_amount"] == 1250000.0 and record["netbudgetlc"] == 1250000.0
    assert record["earnest_money_deposit"] == "25000"
    assert "est_amount" in outcome.document_fields
    assert "=== Attachment: RC.pdf" in record["notice_text"]          # client rule: attachment text in notice_text
    review = {r["reason"] for r in outcome.result.review_reasons}
    assert "attachment_blocked" in review and outcome.status == "review"
    assert "documents" in outcome.timings

    payload = outcome.to_api()
    assert tasks_from_result(payload, "result-1", None) == 1
    assert tasks_from_result(payload, "result-1", None) == 0          # not duplicated while open
    task = next(t for t in list_tasks("open") if t["url"].endswith("/cctp.pdf"))
    assert task["kind"] == "captcha" and "browser" in task["hint"]
