"""Inputs the user states: ``label: value`` in the message, or files named after the input."""
import json

import pytest

from app.chat.input_parser import detect, message_fields, parse_crawled_at, split_pasted
from app.storage import UploadError, save_upload
from tests.docfixtures import zip_bytes

NOTICE = ("Tender No: 95265052\nDept/Rly: TPJ DIV/SOUTHERN RLY\nTender Title: DOTMATRIX PRINTER RIBBON\n"
          "Closing Date/Time: 30/01/2026 10:30\nEstimated value Rs 2,50,000")
URL = "https://ireps.gov.in/epsn/nit/1"


@pytest.mark.parametrize("text,expected", [
    ("2026-01-30T10:30:00Z", "2026-01-30T10:30:00+00:00"),
    ("2026-01-30T10:30:00.123456+05:30", "2026-01-30T10:30:00.123456+05:30"),
    ("2026-01-30 10:30", "2026-01-30T10:30:00+00:00"),
    ("2026-01-30", "2026-01-30T00:00:00+00:00"),
    ("30/01/2026 10:30", "2026-01-30T10:30:00+00:00"),          # day first, as on the portals
    ("30-01-2026", "2026-01-30T00:00:00+00:00"),
    ("30 Jan 2026", "2026-01-30T00:00:00+00:00"),
    ("1769769000", "2026-01-30T10:30:00+00:00"),                 # epoch seconds
    ("yesterday", None), ("31/02/2026", None), ("", None),
])
def test_parse_crawled_at(text, expected):
    assert parse_crawled_at(text) == expected


def test_message_fields_on_lines_and_on_one_line():
    given, problems = message_fields(f"extract this\nscript_name: in_ireps_spn\ncrawled_at: 30/01/2026 10:30\nnotice_url: {URL}")
    assert given == {"script_name": "in_ireps_spn", "crawled_at": "2026-01-30T10:30:00+00:00", "notice_url": URL}
    assert problems == []
    given, _ = message_fields(f"extract script_name=gb_findtenserv_ca crawled_at: 2026-01-27 04:25 url: {URL}")
    assert given == {"script_name": "gb_findtenserv_ca", "crawled_at": "2026-01-27T04:25:00+00:00", "notice_url": URL}
    given, _ = message_fields("source: ireps")                   # family + only one kind left? ireps has two
    assert "script_name" not in given
    given, _ = message_fields("source: mahatenders award")
    assert given["script_name"] == "in_mahatenders_ca"


def test_message_fields_report_bad_values_and_ignore_prose():
    given, problems = message_fields("crawled_at: last week\nscript_name: nowhere_spn")
    assert given == {} and len(problems) == 2 and "crawled_at" in problems[0] and "nowhere_spn" in problems[1]
    assert message_fields("the link: see below, source: our team") == ({}, [])     # loose words, no complaint


def test_attachments_as_urls_or_objects():
    given, _ = message_fields("attachments: https://x.gov/a.pdf, https://x.gov/b.pdf")
    assert [a["external_url"] for a in given["attachments"]] == ["https://x.gov/a.pdf", "https://x.gov/b.pdf"]
    assert given["attachments"][0]["file_name"] == "a.pdf"
    given, _ = message_fields('attachments: [{"url": "https://x.gov/c.pdf", "file_name": "NIT"}]')
    assert given["attachments"][0]["external_url"] == "https://x.gov/c.pdf"
    # attachment URLs are never taken as the notice URL
    detection = detect(NOTICE, message="attachments: https://x.gov/a.pdf", filename="n.txt")
    assert detection.records[0]["notice_url"] == "" and detection.missing == ["notice_url"]


def test_notice_text_label_takes_everything_after_it():
    instruction, payload = split_pasted(f"script_name: in_ireps_spn\nnotice_url: {URL}\nnotice_text: Tender No 1, closing 30/01/2026")
    assert payload == "Tender No 1, closing 30/01/2026"
    assert "script_name: in_ireps_spn" in instruction and URL in instruction
    # labels after the notice are moved back to the instruction
    instruction, payload = split_pasted(f"notice_text: {NOTICE}\ncrawled_at: 2026-01-30T10:30:00Z\nscript_name: in_ireps_spn")
    assert payload.strip().endswith("2,50,000") and "crawled_at" not in payload
    assert "crawled_at: 2026-01-30T10:30:00Z" in instruction
    # HTML with labels around it
    instruction, payload = split_pasted(f"crawled_at: 2026-01-30\n<div>{NOTICE}</div><p>x</p>\nscript_name: in_ireps_spn")
    assert payload.startswith("<div>") and payload.rstrip().endswith("</p>")
    assert "crawled_at" in instruction and "script_name" in instruction


def test_stated_values_win_in_detection():
    message = f"script_name: in_ireps_spn\ncrawled_at: 2026-01-30 10:30\nnotice_url: {URL}"
    detection = detect(NOTICE, message=message, filename="notice_text")
    record = detection.records[0]
    assert (record["script_name"], record["crawled_at"], record["notice_url"]) == (
        "in_ireps_spn", "2026-01-30T10:30:00+00:00", URL)
    assert detection.missing == [] and set(detection.given) == {"script_name", "crawled_at", "notice_url"}
    # a single scraper record: the stated value replaces the scraped one
    scraped = json.dumps({"notice_text": "<p>x</p><p>y</p>", "notice_url": URL, "script_name": "in_ireps_spn",
                          "crawled_at": "2026-01-01T00:00:00+00:00"})
    assert detect(scraped, message="crawled_at: 2026-01-30", filename="r.json").records[0]["crawled_at"] == \
        "2026-01-30T00:00:00+00:00"
    # a batch: only records without a crawl time get it; per-record values are not overwritten
    batch = json.dumps([{"notice_text": "<p>a</p>", "script_name": "in_ireps_spn", "crawled_at": "2026-01-01T00:00:00+00:00"},
                        {"notice_text": "<p>b</p>", "script_name": "in_ireps_spn"}])
    records = detect(batch, message=f"crawled_at: 2026-01-30\nnotice_url: {URL}", filename="b.json").records
    assert [r["crawled_at"] for r in records] == ["2026-01-01T00:00:00+00:00", "2026-01-30T00:00:00+00:00"]
    assert all(r["notice_url"] == "" for r in records)


def test_field_files_upload_and_rejection():
    upload, detection = save_upload(b"in_ireps_spn\n", "script_name")
    assert upload.kind == "field" and detection.given == {"script_name": "in_ireps_spn"}
    upload, _ = save_upload(b"30/01/2026 10:30", "crawled_at.txt")
    assert upload.summary["value"] == "2026-01-30T10:30:00+00:00"
    upload, _ = save_upload(json.dumps(["https://x.gov/a.pdf"]).encode(), "attachments.json")
    assert upload.summary["field"] == "attachments" and upload.summary["value"][0]["external_url"] == "https://x.gov/a.pdf"
    with pytest.raises(UploadError, match="crawled_at"):
        save_upload(b"not a date", "crawled_at")
    with pytest.raises(UploadError, match="not a known source"):
        save_upload(b"some_portal", "script_name.txt")


def test_zip_of_the_five_input_files_is_one_record():
    archive = zip_bytes({"notice_text": NOTICE.encode(), "notice_url.txt": URL.encode(),
                         "script_name": b"in_ireps_spn", "crawled_at": b"2026-01-30T10:30:00Z",
                         "attachments.json": json.dumps([{"external_url": "https://x.gov/nit.pdf"}]).encode()})
    _upload, detection = save_upload(archive, "inputs.zip")
    assert detection.kind == "record" and detection.missing == []
    record = detection.records[0]
    assert record["notice_text"].startswith("Tender No: 95265052") and record["notice_url"] == URL
    assert record["script_name"] == "in_ireps_spn" and record["crawled_at"] == "2026-01-30T10:30:00+00:00"
    assert record["attachments"][0]["external_url"] == "https://x.gov/nit.pdf"
