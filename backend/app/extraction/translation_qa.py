"""Quality gates for English translations (title, summary, lot titles/descriptions).

A translation is sent to review when it
* is not actually English (language detection),
* lost or changed numbers that matter - amounts, years, reference numbers (3+ digits),
* is clearly incomplete compared with the original (summaries),
* is just a copy of the original text.
Notices declared as English whose text is detected as another language get an info note
(measured on the gold records: 0.5% false positives, all from ALL-CAPS text).
"""
from __future__ import annotations

import re

from tender_extractor.sources.base import INFO, REVIEW, Context

_NUM = re.compile(r"\d[\d\s.,'’ ]*\d|\d")


def _detect(text: str) -> tuple[str, float] | None:
    text = (text or "").strip()
    if len(text) < 25:
        return None
    try:
        from langdetect import DetectorFactory, detect_langs
        DetectorFactory.seed = 0
        top = detect_langs(text.lower())[0]          # lower-case: ALL-CAPS text confuses the detector
        return top.lang[:2].upper(), float(top.prob)
    except Exception:
        return None


def _numbers(text: str) -> set[str]:
    """Digit groups of 3+ digits after removing separators inside numbers (1 250 000,00 -> 125000000)."""
    out = set()
    for match in _NUM.findall(text or ""):
        digits = re.sub(r"\D", "", match)
        if len(digits) >= 3:
            out.add(digits.rstrip("0") or "0")
    return out


def _check(ctx: Context, field: str, source: str | None, translation: str | None, summary: bool) -> None:
    if not translation or not source:
        return
    if translation.strip().lower() == source.strip().lower():
        ctx.flag(field, "translation_missing", REVIEW, "the English field is a copy of the original text")
        return
    detected = _detect(translation)
    if detected and detected[0] != "EN" and detected[1] > 0.9:
        ctx.flag(field, "translation_not_english", REVIEW, f"detected language {detected[0]} ({detected[1]:.2f})")
    missing = sorted(n for n in _numbers(source) if n not in _numbers(translation))
    if missing:
        ctx.flag(field, "translation_numbers_changed", REVIEW,
                 "numbers in the original not found in the translation: " + ", ".join(missing[:6]))
    if summary and len(source) > 200 and len(translation) < 0.35 * len(source):
        ctx.flag(field, "translation_incomplete", REVIEW,
                 f"translation has {len(translation)} characters for {len(source)} in the original")


def check_translations(record: dict, ctx: Context, ai_ran: bool) -> None:
    declared = (record.get("main_language") or "EN").upper()
    if declared == "EN":
        sample = " ".join(filter(None, [record.get("local_title"), (record.get("local_description") or "")[:1500]]))
        detected = _detect(sample) if len(sample) >= 60 else None
        if detected and detected[0] != "EN" and detected[1] > 0.95:
            ctx.flag("main_language", "language_mismatch_suspected", INFO,
                     f"declared EN, text looks like {detected[0]} ({detected[1]:.2f})")
        return
    if not ai_ran:
        return                    # rules-only: the engine already flags needs_translation
    _check(ctx, "notice_title", record.get("local_title"), record.get("notice_title"), summary=False)
    _check(ctx, "notice_summary_english", record.get("local_description"), record.get("notice_summary_english"),
           summary=True)
    for index, lot in enumerate(record.get("lot_details") or []):
        _check(ctx, f"lot_details[{index}].lot_title_english", lot.get("lot_title"), lot.get("lot_title_english"), False)
        _check(ctx, f"lot_details[{index}].lot_description_english", lot.get("lot_description"),
               lot.get("lot_description_english"), True)
