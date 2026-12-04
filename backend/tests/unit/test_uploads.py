"""Upload formats: notice_text in any shape, PDF / DOCX / image notices, ZIP archives (real files, real OCR)."""
import json

import pytest

from app.chat.input_parser import parse_json_records, split_pasted
from app.storage import UploadError, local_documents, save_upload
from tests.docfixtures import FRENCH_LINES, docx_bytes, scanned_pdf, zip_bytes

SHORT_NOTICE = ("Tender No: 95265052\nDept/Rly: TPJ DIV/SOUTHERN RLY\nTender Title: DOTMATRIX PRINTER RIBBON\n"
                "Closing Date/Time: 30/01/2026 10:30\nEstimated value Rs 2,50,000")


@pytest.mark.parametrize("data,name", [
    (SHORT_NOTICE.encode(), "notice_text.txt"),          # short plain text: was ignored before
    (SHORT_NOTICE.encode(), "notice_text"),              # no extension: was rejected before
    (b"<p>" + SHORT_NOTICE.encode() + b"</p>", "notice.html"),
])
def test_uploaded_notice_text_is_always_the_notice(data, name):
    _upload, detection = save_upload(data, name)
    assert detection.kind == "notice"
    assert detection.records[0]["notice_text"].strip().endswith("2,50,000") or "2,50,000" in detection.records[0]["notice_text"]
    assert detection.records[0]["script_name"] == "in_ireps_spn"           # source recognised from the text
    assert detection.missing == ["notice_url"]


def test_json_key_aliases_wrappers_and_json_lines():
    assert parse_json_records(json.dumps({"Notice_Text": "<p>x</p>", "URL": "https://a/1"}))[0]["notice_url"] == "https://a/1"
    assert parse_json_records(json.dumps({"data": [{"noticeText": "x", "link": "https://a/2"}]}))[0]["notice_text"] == "x"
    lines = "\n".join(json.dumps({"html": f"<p>{i}</p>"}) for i in range(3))
    assert len(parse_json_records(lines)) == 3
    assert parse_json_records(json.dumps({"title": "no notice text here"})) is None
    _u, detection = save_upload(lines.encode(), "export.jsonl")
    assert detection.kind == "batch" and len(detection.records) == 3


def test_short_pasted_notice_but_not_questions():
    assert split_pasted(SHORT_NOTICE)[1] is not None
    assert split_pasted("hi, what can you do?")[1] is None
    assert split_pasted("Can you extract the tender deadline and bid value from my last upload?")[1] is None


def test_scanned_pdf_upload_becomes_notice_text_with_ocr():
    upload, detection = save_upload(scanned_pdf(FRENCH_LINES), "avis.pdf")
    assert detection.kind == "notice"
    assert "1 250 000,00" in detection.records[0]["notice_text"]
    assert any("with OCR" in a for a in detection.assumptions)
    docs = local_documents(upload.id)
    assert [d["name"] for d in docs] == ["avis.pdf"] and docs[0]["primary"]


def test_docx_upload():
    _u, detection = save_upload(docx_bytes(["NOTICE INVITING TENDER", "Estimated Cost: Rs 12,00,000"]), "nit.docx")
    assert detection.kind == "notice" and "Estimated Cost" in detection.records[0]["notice_text"]


def test_zip_with_notice_and_documents():
    archive = zip_bytes({"notice.html": b"<html><body><div>Tender No: 1</div><p>Closing Date: 01/02/2026</p></body></html>",
                         "spec.pdf": scanned_pdf(FRENCH_LINES), "__MACOSX/._spec.pdf": b"junk"})
    upload, detection = save_upload(archive, "tender.zip")
    assert detection.kind == "notice" and "Tender No: 1" in detection.records[0]["notice_text"]
    docs = local_documents(upload.id)
    assert [d["name"] for d in docs] == ["spec.pdf"] and not docs[0]["primary"]


def test_zip_with_scraper_json_and_zip_of_pdfs():
    record = {"notice_text": "<div>x</div><p>y</p>", "notice_url": "https://x/1", "script_name": "in_ireps_spn"}
    _u, detection = save_upload(zip_bytes({"in_ireps_spn_2026.json": json.dumps([record, record]).encode()}), "e.zip")
    assert detection.kind == "batch" and len(detection.records) == 2
    upload, detection = save_upload(zip_bytes({"annex.pdf": scanned_pdf(["Annex"]), "NIT.pdf": scanned_pdf(FRENCH_LINES)}),
                                    "docs.zip")
    primary = [d["name"] for d in local_documents(upload.id) if d["primary"]]
    assert primary == ["NIT.pdf"]                                          # notice-like name wins over size


def test_rejections():
    with pytest.raises(UploadError, match="unsupported file type"):
        save_upload(b"MZ\x90\x00" + b"\x00" * 200, "setup.exe")
    with pytest.raises(UploadError, match="no notice page"):
        save_upload(zip_bytes({"logo.bin": b"\x00\x01\x02" * 50}), "empty.zip")
