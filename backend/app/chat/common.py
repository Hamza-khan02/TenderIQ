"""Helpers shared by the AI chat loops (Anthropic SDK, LiteLLM) and the deterministic router."""
from __future__ import annotations


class ChatUnavailable(RuntimeError):
    """The AI chat loop could not be used for this turn; the caller falls back to the built-in assistant."""

from ..engine import known_script_names
from .input_parser import KINDS_BY_FAMILY

KIND_LABEL = {"spn": "tender notice", "ca": "contract award", "amd": "amendment"}
SOURCE_LABEL = {
    "eu_tedeuropa": "TED (EU)", "fr_marcheson": "Marchés Online (FR)", "gb_findtenserv": "Find a Tender (UK)",
    "in_ireps": "IREPS (India)", "in_mahatenders": "Mahatenders (India)",
}


def script_options(family: str | None = None) -> list[dict]:
    names = known_script_names()
    if family and family in KINDS_BY_FAMILY:
        names = [f"{family}_{k}" for k in KINDS_BY_FAMILY[family]]
    return [{"value": n, "label": f"{SOURCE_LABEL.get(n.rsplit('_', 1)[0], n)} · {KIND_LABEL.get(n.rsplit('_', 1)[1], '')}"}
            for n in names]


def key_fields(record: dict) -> dict:
    """A compact view of the record for chat summaries (never the whole 72-field JSON)."""
    buyer = (record.get("customer_details") or [{}])[0] or {}
    return {
        "notice_title": record.get("notice_title"),
        "local_title": (record.get("local_title") or "")[:200] or None,
        "notice_no": record.get("notice_no"),
        "buyer": buyer.get("org_name"),
        "country": [c.get("performance_country") for c in record.get("performance_country") or []],
        "publish_date": record.get("publish_date"),
        "notice_deadline": record.get("notice_deadline"),
        "est_amount": record.get("est_amount"),
        "currency": record.get("currency"),
        "notice_type": record.get("notice_type"),
        "cpvs": [c.get("cpv_code") for c in record.get("cpvs") or []],
        "lots": len(record.get("lot_details") or []),
    }


def result_summary(view: dict) -> dict:
    return {
        "result_id": view.get("result_id"),
        "status": view.get("status"),
        "schema_valid": view.get("schema_valid"),
        "fields_generated": f"{view.get('field_count')}/{view.get('schema_field_count')}",
        "mode": view.get("mode"),
        "script_name": view.get("script_name"),
        "key_fields": key_fields(view.get("record") or {}),
        "review_reasons": [
            {k: r.get(k) for k in ("field", "reason", "detail") if r.get(k)} for r in view.get("review_reasons") or []
        ][:12],
        "ai_filled_fields": (view.get("ai_fields") or [])[:40],
        "attachment": view.get("attachment"),
        "cost_usd": (view.get("usage") or {}).get("cost_usd"),
    }


REASON_TEXT = {
    "needs_translation": "the English title/summary need the AI translation step",
    "cpv_needs_classification": "the source publishes no CPV code (a broad default was written)",
    "cpv_category_unmapped": "the source category has no CPV mapping (a broad default was written)",
    "schema_violation": "a value does not pass the DGMarket JSON schema",
    "llm_unavailable": "the AI step could not run",
    "ai_value_without_evidence": "an AI value was rejected because the notice does not support it",
    "demo_mode_no_real_ai": "demo mode - no real AI ran",
    "unknown_source": "there is no rule set for this source",
    "extractor_error": "the rules engine hit an error on this page",
    "nit_pdf_unavailable": "the NIT PDF attachment could not be read",
    "attachment_blocked": "a critical attachment is behind a CAPTCHA / bot check / firewall (added to the manual queue)",
    "attachment_archived": "a critical attachment is in archive storage and must be restored first",
    "attachment_download_failed": "a critical attachment could not be downloaded",
    "attachment_missing": "this source normally provides a document the scraper did not attach",
    "ocr_low_confidence": "a scanned attachment was read with low OCR confidence",
    "deadline_changed_by_corrigendum": "a corrigendum states a different submission deadline",
    "translation_not_english": "the translation is not in English",
    "translation_numbers_changed": "the translation lost or changed numbers from the original",
    "translation_incomplete": "the translation is much shorter than the original",
    "translation_missing": "the English field is a copy of the original text",
}


def describe_reason(reason: dict) -> str:
    code = reason.get("reason", "")
    text = REASON_TEXT.get(code, code.replace("_", " "))
    if code == "schema_violation" and reason.get("detail"):
        text = f"fails the DGMarket schema ({reason['detail'][:140]})"
    field = reason.get("path") or reason.get("field")
    return f"`{field}`: {text}" if field and field != "*" else text
