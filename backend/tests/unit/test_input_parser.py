import json

import pytest

from app.chat.input_parser import (
    detect, first_url, parse_json_records, resolve_script_answer, script_from_filename, split_pasted,
)


def test_json_single_record():
    record = {"notice_text": "<p>x</p>", "notice_url": "https://x.org/1", "script_name": "in_ireps_spn",
              "attachments": [], "crawled_at": "2026-01-01T00:00:00+00:00"}
    d = detect(json.dumps(record))
    assert d.kind == "record" and d.missing == [] and d.records[0]["script_name"] == "in_ireps_spn"


def test_json_batch_and_records_wrapper():
    records = [{"notice_text": "a", "notice_url": "https://x/1", "script_name": "gb_findtenserv_ca"},
               {"notice_text": "b", "notice_url": "https://x/2", "script_name": "gb_findtenserv_ca"}]
    assert detect(json.dumps(records)).kind == "batch"
    assert len(parse_json_records(json.dumps({"records": records}))) == 2
    assert parse_json_records('{"foo": 1}') is None
    assert parse_json_records("not json") is None


def test_json_missing_fields_and_defaults():
    d = detect(json.dumps({"notice_text": "<div>x</div>"}))
    assert set(d.missing) == {"script_name", "notice_url"}
    assert d.records[0]["attachments"] == [] and d.records[0]["crawled_at"]


def test_filename_and_message_supply_script():
    assert script_from_filename("in_ireps_spn_2026-01-29-22-55-24.json") == "in_ireps_spn"
    d = detect(json.dumps({"notice_text": "<div>x</div>", "notice_url": "https://y/1"}), filename="gb_findtenserv_ca_2026.json")
    assert d.records[0]["script_name"] == "gb_findtenserv_ca"


def test_split_pasted():
    assert split_pasted("hello there") == ("hello there", None)
    instruction, payload = split_pasted("Extract this tender <html><body><div>x</div><p>y</p></body></html>")
    assert instruction == "Extract this tender" and payload.startswith("<html>")
    instruction, payload = split_pasted('please process [{"notice_text": "x", "script_name": "in_ireps_spn"}]')
    assert instruction == "please process" and payload.startswith("[")


def test_split_instruction_then_json_with_html_inside():
    """Regression: notice_text inside JSON contains tags; the payload must be the JSON, not cut at '<'."""
    record = {"notice_text": "<html><body><div>Tender</div><p>x</p></body></html>",
              "notice_url": "https://www.find-tender.service.gov.uk/Notice/1", "script_name": "gb_findtenserv_ca"}
    instruction, payload = split_pasted("Extract this tender. " + json.dumps(record))
    assert instruction == "Extract this tender."
    assert json.loads(payload)["notice_url"] == record["notice_url"]


def test_url_and_answers():
    assert first_url("see https://ted.europa.eu/en/notice/-/detail/1-2026.") == "https://ted.europa.eu/en/notice/-/detail/1-2026"
    assert resolve_script_answer("in_mahatenders_ca") == "in_mahatenders_ca"
    assert resolve_script_answer("it's from IREPS") is None          # IREPS has spn and amd: still ambiguous
    assert resolve_script_answer("IREPS tender notice") == "in_ireps_spn"
    assert resolve_script_answer("award", family="gb_findtenserv") == "gb_findtenserv_ca"
    assert resolve_script_answer("hello") is None


def test_html_with_url_from_message():
    html = "<html><body><div>Tender</div><table><tr><td>Tender No</td></tr></table></body></html>"
    d = detect(html, message="extract https://www.find-tender.service.gov.uk/Notice/006865-2026 award")
    assert d.kind == "notice" and d.script_name == "gb_findtenserv_ca" and d.missing == []


@pytest.mark.gold
def test_detection_accuracy_on_gold_pages(gold_records):
    """Pasted page + URL: the source and notice type must be right for at least 97% of the gold records."""
    ok = wrong = asked = 0
    for loaded in gold_records:
        d = detect(loaded.raw.notice_text, message=f"extract {loaded.raw.notice_url}")
        if not d.script_name:
            asked += 1
        elif d.script_name == loaded.raw.script_name:
            ok += 1
        else:
            wrong += 1
    total = len(gold_records)
    print(f"\ndetection: {ok}/{total} correct, {asked} asked, {wrong} wrong")
    assert ok / total >= 0.97
    assert wrong / total <= 0.02
