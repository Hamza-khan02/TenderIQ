"""The AI passes of the orchestrator, driven by a fake Anthropic client and real gold notices."""
import anthropic
import httpx2
import pytest

from app.engine import schema_fields
from app.extraction.cpv import cpv_table
from app.extraction.gapfill import CUSTOMER_FIELDS
from app.extraction.pipeline import process
from app.llm.cache import ResponseCache
from app.llm.claude_client import ClaudeLLM
from app.llm.usage import Usage
from tests.fakes import FakeExtractionClient

pytestmark = pytest.mark.gold


def claude(client, tmp_path):
    return ClaudeLLM(client=client, usage=Usage(), cache=ResponseCache(tmp_path, enabled=False))


def first(gold_records, script):
    return next(r for r in gold_records if r.raw.script_name == script)


def reasons(outcome, severity=None):
    return {f.reason for f in outcome.result.flags if severity is None or f.severity == severity}


def test_cpv_classification_replaces_default(gold_records, offline_settings, tmp_path):
    raw = first(gold_records, "in_ireps_spn").raw
    rules = process(raw, "rules", settings=offline_settings)
    assert "cpv_needs_classification" in reasons(rules, "review")

    client = FakeExtractionClient(cpv_codes=["42122000", "99999999", "42122000-0"])   # one invalid, one duplicate
    outcome = process(raw, "claude", settings=offline_settings, llm=claude(client, tmp_path))
    codes = [c["cpv_code"] for c in outcome.result.record["cpvs"]]
    assert codes == ["42122000"]
    assert all(code in cpv_table() for code in codes)
    assert "cpv_needs_classification" not in reasons(outcome)
    assert "cpv_by_ai" in reasons(outcome, "info")
    assert "cpvs" in outcome.ai_fields
    for lot in outcome.result.record.get("lot_details") or []:
        assert [c["lot_cpv_code"] for c in lot["lot_cpvs"]] == ["42122000"]
    assert outcome.usage.calls >= 1 and outcome.usage.cost_usd > 0


def test_cpv_all_invalid_keeps_review(gold_records, offline_settings, tmp_path):
    raw = first(gold_records, "in_ireps_spn").raw
    outcome = process(raw, "claude", settings=offline_settings,
                      llm=claude(FakeExtractionClient(cpv_codes=["12345678"]), tmp_path))
    assert "cpv_ai_no_valid_code" in reasons(outcome, "review")
    assert outcome.status == "review"


def test_translation_removes_needs_translation(gold_records, offline_settings, tmp_path):
    loaded = next(r for r in gold_records if r.raw.script_name == "eu_tedeuropa_ca"
                  and (r.gold.get("main_language") or "EN") != "EN")
    rules = process(loaded.raw, "rules", settings=offline_settings)
    assert "needs_translation" in reasons(rules, "review")

    client = FakeExtractionClient({"notice_title": ("Miscellaneous Food Products", None),
                                   "notice_summary_english": ("Supply of miscellaneous food products.", None)})
    outcome = process(loaded.raw, "claude", settings=offline_settings, llm=claude(client, tmp_path))
    record = outcome.result.record
    assert record["notice_title"] == "Miscellaneous Food Products"
    assert "needs_translation" not in reasons(outcome)
    assert "notice_title" in outcome.ai_fields
    lots = record.get("lot_details") or []
    if any(lot.get("lot_title") for lot in lots):
        assert any((lot.get("lot_title_english") or "").startswith("EN: ") for lot in lots)


def test_evidence_check_rejects_unsupported_buyer_values(gold_records, offline_settings, tmp_path):
    raw = first(gold_records, "fr_marcheson_spn").raw
    rules = process(raw, "rules", settings=offline_settings).result.record
    buyer = rules["customer_details"][0]
    empty = [f for f in CUSTOMER_FIELDS["fr_marcheson"] if not buyer.get(f)]
    assert len(empty) >= 2, "need two empty buyer fields for this test"
    good_field, bad_field = empty[0], empty[1]
    supported = buyer.get("org_name") or rules["local_title"]          # text that is on the page
    client = FakeExtractionClient({good_field: (supported, supported),
                                   bad_field: ("invented-value-not-on-page@example.org", "not on the page")})
    outcome = process(raw, "claude", settings=offline_settings, llm=claude(client, tmp_path))
    buyer = outcome.result.record["customer_details"][0]
    assert buyer[good_field] == supported
    assert not buyer.get(bad_field)
    flagged = {(f.field, f.reason) for f in outcome.result.flags}
    assert (f"customer_details.{bad_field}", "ai_value_without_evidence") in flagged
    assert f"customer_details.{good_field}" in outcome.ai_fields


def test_llm_failure_is_recorded_not_raised(gold_records, offline_settings, tmp_path):
    raw = first(gold_records, "in_ireps_spn").raw
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    outcome = process(raw, "claude", settings=offline_settings, llm=claude(FakeExtractionClient(error=error), tmp_path))
    assert "llm_unavailable" in reasons(outcome, "review")
    assert outcome.status == "review"
    assert all(name in outcome.result.record for name in schema_fields())


def test_mock_mode_never_claims_valid(gold_records, offline_settings):
    raw = first(gold_records, "gb_findtenserv_ca").raw
    outcome = process(raw, "mock", settings=offline_settings)
    assert "demo_mode_no_real_ai" in reasons(outcome, "review")
    assert outcome.status == "review"
    assert outcome.mode == "mock"


def test_to_api_payload(gold_records, offline_settings):
    raw = first(gold_records, "in_mahatenders_spn").raw
    payload = process(raw, "rules", settings=offline_settings).to_api()
    assert payload["field_count"] == payload["schema_field_count"] == 72
    assert payload["status"] in ("valid", "review")
    assert payload["schema_valid"] == (not payload["schema_errors"])
    assert payload["mode"] == "rules" and payload["usage"]["calls"] == 0
