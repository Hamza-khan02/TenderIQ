"""English translations of lot titles and descriptions for non-English notices.

``lot_title_english`` / ``lot_description_english`` are translation fields, which the
engine's evidence check exempts (a translation cannot appear verbatim in the notice).
They are marked ``filled_by_ai`` so people can spot-check them.
"""
from __future__ import annotations

import json

from tender_extractor.sources.base import INFO, Context

MAX_LOTS_PER_CALL = 30
MAX_DESCRIPTION_CHARS = 2500

SYSTEM = """You translate the lots of a public tender notice into English for the DGMarket database.
Translate faithfully and completely - do not summarise. Keep names, reference numbers, amounts, dates, codes and units exactly as written, and use standard procurement terms (lot, works, supply, services, contracting authority, bid security, tender submission deadline).
Translations are checked automatically: they must be English and keep every number of 3+ digits.
Return null for a field whose source text is empty."""

SCHEMA = {
    "type": "object",
    "properties": {"lots": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "index": {"type": "integer"},
            "lot_title_english": {"type": ["string", "null"]},
            "lot_description_english": {"type": ["string", "null"]},
        },
        "required": ["index", "lot_title_english", "lot_description_english"],
        "additionalProperties": False,
    }}},
    "required": ["lots"],
    "additionalProperties": False,
}


def _todo(record: dict) -> list[tuple[int, dict]]:
    todo = []
    for index, lot in enumerate(record.get("lot_details") or []):
        title_missing = lot.get("lot_title") and not lot.get("lot_title_english")
        description_missing = lot.get("lot_description") and not lot.get("lot_description_english")
        if title_missing or description_missing:
            todo.append((index, lot))
    return todo


def translate_lots(record: dict, ctx: Context, llm) -> list[str]:
    if (record.get("main_language") or "EN").upper() == "EN":
        return []
    todo = _todo(record)
    filled: list[str] = []
    for start in range(0, len(todo), MAX_LOTS_PER_CALL):
        chunk = todo[start:start + MAX_LOTS_PER_CALL]
        payload = [{"index": i, "lot_title": lot.get("lot_title"),
                    "lot_description": (lot.get("lot_description") or "")[:MAX_DESCRIPTION_CHARS] or None}
                   for i, lot in chunk]
        user = (f"Source language: {record.get('main_language')}\nLots (JSON):\n"
                + json.dumps(payload, ensure_ascii=False))
        answer = llm.complete_json(SYSTEM, user, SCHEMA)
        by_index = {i: lot for i, lot in chunk}
        for item in answer.get("lots") or []:
            lot = by_index.get(item.get("index"))
            if lot is None:
                continue
            for field in ("lot_title_english", "lot_description_english"):
                source_field = field.replace("_english", "")
                value = item.get(field)
                if value and lot.get(source_field) and not lot.get(field):
                    lot[field] = str(value).strip()
                    name = f"lot_details[{item['index']}].{field}"
                    ctx.flag(name, "filled_by_ai", INFO)
                    filled.append(name)
    return filled
