"""CPV classification for records whose source publishes no CPV code.

The engine writes a broad default CPV and raises a review flag for these records
(``cpv_needs_classification`` for IREPS, ``cpv_category_unmapped`` for Mahatenders). Here
Claude picks the codes. Every code must exist in the EU CPV 2008 master list
(``data/cpv_codes.csv``) or it is dropped, so an invented code can never reach the output.
"""
from __future__ import annotations

import csv
import json
import re
from functools import lru_cache

from tender_extractor.sources.base import INFO, REVIEW, Context, cpv_list, lot_cpv_list

from ..config import get_config

CPV_REVIEW_FLAGS = {"cpv_needs_classification", "cpv_category_unmapped"}
MAX_CODES = 5
SHORTLIST = 80

_WORD = re.compile(r"[a-zA-Z]{4,}")
_STOP = {
    "with", "from", "that", "this", "were", "will", "have", "tender", "tenders", "work", "works", "supply",
    "services", "service", "india", "railway", "railways", "division", "office", "department", "notice",
    "name", "item", "items", "details", "description", "quantity", "rate", "number", "date", "dated",
    "complete", "including", "other", "various", "etc", "required", "sale", "general", "public",
}


@lru_cache(maxsize=1)
def cpv_table() -> dict[str, str]:
    """``{code: english title}`` from the master list (empty dict if the file is missing)."""
    path = get_config().data_dir / "cpv_codes.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as fh:
        return {row["code"]: row["title"] for row in csv.DictReader(fh) if len(row.get("code", "")) == 8}


def _stem(word: str) -> str:
    word = word.lower()
    for suffix in ("ings", "ing", "ies", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def keywords(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text or "") if w.lower() not in _STOP}


def shortlist(text: str, limit: int = SHORTLIST) -> list[tuple[str, str]]:
    """Codes whose title shares the most keywords with the notice text (a hint list for the model)."""
    table = cpv_table()
    wanted = keywords(text)
    if not wanted or not table:
        return []
    scored = []
    for code, title in table.items():
        overlap = len(wanted & keywords(title))
        if overlap:
            # prefer specific codes slightly when the overlap is equal
            specificity = len(code.rstrip("0"))
            scored.append((overlap, specificity, code, title))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [(code, title) for _, _, code, title in scored[:limit]]


def needs_classification(record: dict, ctx: Context) -> bool:
    if not record.get("cpvs"):
        return True
    return any(f.reason in CPV_REVIEW_FLAGS for f in ctx.flags)


def _notice_summary(record: dict, ctx: Context, limit: int = 6000) -> str:
    parts = [
        f"Title: {record.get('local_title') or ''}",
        f"Contract type at source: {record.get('contract_type_actual') or ''}",
        f"Category at source: {record.get('category') or ''}",
        f"Description: {record.get('local_description') or ''}",
    ]
    lots = [lot.get("lot_title") for lot in record.get("lot_details") or [] if lot.get("lot_title")]
    if lots:
        parts.append("Lots: " + " | ".join(lots[:20]))
    text = "\n".join(parts)
    if len(text) < 400:
        text += "\n" + ctx.doc.text[:3000]
    return text[:limit]


SYSTEM = """You classify public tenders with codes from the EU Common Procurement Vocabulary (CPV 2008).
Choose the 1 to 5 most specific CPV codes that describe what is being procured. Codes are 8 digits without the check digit (e.g. 45233120).
Prefer codes from the candidate list when one fits; you may use another valid CPV 2008 code if none fits. Codes that are not in the CPV 2008 vocabulary are discarded automatically."""

SCHEMA = {
    "type": "object",
    "properties": {
        "cpv_codes": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
    "required": ["cpv_codes", "reason"],
    "additionalProperties": False,
}


def classify(record: dict, ctx: Context, llm) -> list[str]:
    """Ask the model for CPV codes; returns only codes that exist in the master list."""
    table = cpv_table()
    summary = _notice_summary(record, ctx)
    candidates = shortlist(summary)
    user = (
        f"Source: {ctx.raw.script_name}\n\nNotice:\n{summary}\n\n"
        "Candidate CPV codes (keyword matches, may be incomplete):\n"
        + "\n".join(f"{code} {title}" for code, title in candidates)
    )
    answer = llm.complete_json(SYSTEM, user, SCHEMA)
    codes = []
    for raw in answer.get("cpv_codes") or []:
        code = re.sub(r"\D", "", str(raw))[:8]
        if len(code) == 8 and (not table or code in table) and code not in codes:
            codes.append(code)
    reason = str(answer.get("reason") or "")[:300]
    ctx.flag("cpvs", "cpv_ai_answer", INFO, json.dumps({"codes": codes, "reason": reason}, ensure_ascii=False))
    return codes[:MAX_CODES]


def apply_cpv(record: dict, ctx: Context, llm) -> bool:
    """Replace the default CPV with classified codes. Returns True when codes were written."""
    if not needs_classification(record, ctx):
        return False
    codes = classify(record, ctx, llm)
    if not codes:
        ctx.flag("cpvs", "cpv_ai_no_valid_code", REVIEW, "the model returned no code from the CPV 2008 list")
        return False
    previous = [c.get("cpv_code") for c in record.get("cpvs") or []]
    record["cpvs"] = cpv_list(codes)
    for lot in record.get("lot_details") or []:
        lot_codes = [c.get("lot_cpv_code") for c in lot.get("lot_cpvs") or []]
        if not lot_codes or lot_codes == previous:
            lot["lot_cpvs"] = lot_cpv_list(codes)
    # the reason for review was "no CPV at source"; it is now resolved by classification
    ctx.flags[:] = [f for f in ctx.flags if f.reason not in CPV_REVIEW_FLAGS]
    ctx.flag("cpvs", "cpv_by_ai", INFO, ",".join(codes))
    return True
