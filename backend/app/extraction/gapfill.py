"""Second AI pass for sources where the rules miss many fields (France, TED, unknown portals).

The field lists come from the engine's latest accuracy report (fields most often missing
for these sources). Top-level fields reuse the engine's own prompt builder and its
evidence-checked merge (``_merge``); buyer (``customer_details[0]``) fields get the same
evidence check through ``is_supported``. Only empty fields are ever filled - rule values
are never overwritten.
"""
from __future__ import annotations

from tender_extractor.ai.llm_client import _merge, build_prompt
from tender_extractor.postprocess.defaults import is_empty
from tender_extractor.sources.base import INFO, REVIEW, Context
from tender_extractor.validate.evidence import is_supported

from ..engine import load_schema
from ..llm.claude_client import PROMPT_DIR
from ..llm.schema_tools import field_answer_schema

TOP_FIELDS: dict[str, tuple[str, ...]] = {
    "fr_marcheson": ("related_tender_id", "dispatch_date", "class_title_at_source", "est_amount", "contract_duration"),
    "eu_tedeuropa": ("dispatch_date", "contract_duration", "related_tender_id"),
    "generic": ("notice_no", "local_title", "local_description", "publish_date", "notice_deadline",
                "est_amount", "currency", "related_tender_id", "contract_type_actual", "document_type_description"),
}
CUSTOMER_FIELDS: dict[str, tuple[str, ...]] = {
    "fr_marcheson": ("org_email", "org_phone", "org_fax", "postal_code", "org_city", "org_website", "contact_person"),
    "eu_tedeuropa": ("org_email", "org_phone", "postal_code", "org_city", "org_website", "contact_person"),
    "generic": ("org_name", "org_address", "org_email", "org_phone", "postal_code", "org_city", "org_website",
                "contact_person"),
}
BUYER_NOTE = ("\n\nThe fields org_*, postal_code and contact_person describe the contracting authority (buyer) "
              "named in the notice, not a bidder or supplier.")


def _family(ctx: Context) -> str:
    return ctx.profile.get("family") or "generic"


def _source_text(ctx: Context) -> str:
    return ctx.doc.text + "\n" + ctx.attach.text


def gapfill_top(record: dict, ctx: Context, llm) -> list[str]:
    fields = tuple(f for f in TOP_FIELDS.get(_family(ctx), ()) if is_empty(record.get(f)))
    if not fields:
        return []
    props = load_schema()["$defs"]["tender"]["properties"]
    schema = field_answer_schema({name: props.get(name, {}) for name in fields})
    answer = llm.complete_json(_system(), build_prompt(record, ctx, fields), schema)
    before = {f: record.get(f) for f in fields}
    _merge(record, ctx, answer, fields)           # engine evidence check + filled_by_ai flags
    return [f for f in fields if record.get(f) != before[f]]


def gapfill_customer(record: dict, ctx: Context, llm) -> list[str]:
    customers = record.get("customer_details") or []
    if not customers:
        return []
    buyer = customers[0]
    fields = tuple(f for f in CUSTOMER_FIELDS.get(_family(ctx), ()) if is_empty(buyer.get(f)))
    if not fields:
        return []
    specs = load_schema()["$defs"]["customer_details"]["properties"]
    schema = field_answer_schema({name: specs.get(name, {}) for name in fields})
    prompt = build_prompt(record, ctx, fields) + BUYER_NOTE
    answer = llm.complete_json(_system(), prompt, schema)
    source = _source_text(ctx)
    filled = []
    for name, item in (answer.get("fields") or {}).items():
        if name not in fields or not isinstance(item, dict):
            continue
        value, evidence = item.get("value"), item.get("evidence")
        if value in (None, "", []):
            continue
        if not is_supported(name, value, evidence, source):
            ctx.flag(f"customer_details.{name}", "ai_value_without_evidence", REVIEW, f"rejected value {value!r}")
            continue
        buyer[name] = value
        ctx.flag(f"customer_details.{name}", "filled_by_ai", INFO)
        filled.append(f"customer_details.{name}")
    return filled


def _system() -> str:
    return (PROMPT_DIR / "extract_system.md").read_text(encoding="utf-8")


def run_gapfill(record: dict, ctx: Context, llm) -> list[str]:
    family = _family(ctx)
    if family not in TOP_FIELDS:
        return []
    return gapfill_top(record, ctx, llm) + gapfill_customer(record, ctx, llm)
