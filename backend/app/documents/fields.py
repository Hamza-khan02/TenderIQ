"""Critical tender fields from attachment text: estimated value, bid security (EMD), document fee,
submission deadline, pre-bid meeting date, eligibility criteria.

Two passes, both only filling fields the page left empty:

* rules (all modes, deterministic): multilingual keyword anchors + the engine's own date and
  amount parsers; the matched snippet is kept as evidence;
* AI (Claude / LiteLLM modes): the model reads the most relevant excerpts; every value must
  pass the engine's evidence check against the attachment text, like any other AI value.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from tender_extractor.extractors.dates import parse_datetime, to_date_str, to_datetime_str
from tender_extractor.extractors.money import parse_amount
from tender_extractor.postprocess.defaults import is_empty
from tender_extractor.sources.base import INFO, REVIEW, Context
from tender_extractor.validate.evidence import is_supported

from ..engine import load_schema
from ..llm.schema_tools import field_answer_schema

ANCHORS: dict[str, re.Pattern] = {
    "est_amount": re.compile(
        r"estimated (?:contract |tender |project )?(?:value|cost|amount)|advertised value|value of (?:the )?(?:work|contract|tender)|"
        r"tender value|approximate (?:value|cost)|montant (?:estimé|estimatif|prévisionnel)|valeur (?:estimée|totale estimée)|"
        r"estimation (?:du|de la) (?:valeur|montant)|geschätzter (?:gesamt)?wert|auftragswert|valor estimado|importe estimado|"
        r"presupuesto base de licitación|wartość szacunkowa|předpokládaná hodnota|procijenjena vrijednost|valoarea estimată", re.I),
    "earnest_money_deposit": re.compile(
        r"earnest money(?: deposit)?|\bE\.?M\.?D\b|bid security|tender security|bid bond|bid guarantee|garantie de soumission|"
        r"cautionnement provisoire|garantie à première demande|bietersicherheit|angebotssicherheit|garantía provisional|"
        r"\bwadium\b|jistota|jamstvo za ozbiljnost ponude|garanți[ae] de participare", re.I),
    "document_cost": re.compile(
        r"tender (?:document )?(?:fee|cost)|cost of (?:the )?(?:tender|bid)(?: document)?s?|document (?:fee|cost|price)|"
        r"tender form fee|prix du dossier|frais de dossier", re.I),
    "notice_deadline": re.compile(
        r"(?:bid|tender|offer|proposal)s? (?:submission )?(?:end |closing |due )?(?:date|deadline)|last date(?: and time)? (?:of|for) "
        r"(?:submission|receipt)|closing date|deadline for (?:receipt|submission)|due date for submission|date limite (?:de )?"
        r"(?:réception|remise|dépôt)|angebotsfrist|schlusstermin|fecha límite de presentación|plazo de presentación|"
        r"termin składania ofert|lhůta pro podání nabídek|rok za dostavu ponuda|termen(?:ul)? limită", re.I),
    "pre_bid_meeting_date": re.compile(r"pre[- ]?bid (?:meeting|conference)|réunion préalable|visite (?:obligatoire )?des lieux", re.I),
}
ELIGIBILITY = re.compile(
    r"(?:^|\n)\s*(?:\d+[.)]\s*)?(eligibility criteria|qualification criteria|pre-?qualification(?: criteria)?|"
    r"qualifying requirements|conditions de participation|critères de sélection|eignungskriterien|"
    r"criterios de solvencia|warunki udziału)\b[^\n]*", re.I)
NEXT_HEADING = re.compile(r"\n\s*(?:\d+(?:\.\d+)*[.)]\s+[A-Z][^\n]{3,80}|[A-Z][A-Z \-/]{6,80})\s*\n")
AMOUNT = re.compile(
    r"(?P<cur>Rs\.?|INR|₹|EUR|€|GBP|£|USD|\$|CHF|PLN|CZK|RON|HUF)?\s*(?P<num>\d[\d\s.,'’ ]*\d|\d)\s*"
    r"(?P<unit>lakhs?|lacs?|crores?|cr\b|million|mn\b|mio\b)?\s*(?P<cur2>Rs\.?|INR|₹|EUR|€|GBP|£|USD|\$|CHF|PLN|CZK|RON|HUF)?",
    re.I)
UNITS = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7,
         "million": 1e6, "mn": 1e6, "mio": 1e6}
WINDOW = 160
TARGET_FIELDS = ("est_amount", "earnest_money_deposit", "document_cost", "notice_deadline", "pre_bid_meeting_date",
                 "eligibility", "contract_duration", "document_opening_time")


@dataclass
class Found:
    field: str
    value: object
    evidence: str
    document: str


# rule tables ("EMD: above Rs. 5 lakh ...", "value of EMD up to ...") describe thresholds, not this tender
THRESHOLD = re.compile(r"\b(above|upto|up to|below|exceed\w*|more than|[lr]ess than|not exceeding|between|range|slab|"
                       r"of (?:the )?emd|percentage|per ?cent|au-delà|jusqu'à|supérieur|inférieur|über|bis zu)\b", re.I)


def _amount_after(text: str, decimal_comma: bool) -> tuple[float, str] | None:
    window = text[:WINDOW]
    for match in AMOUNT.finditer(window):
        if THRESHOLD.search(window[:match.start()]):
            return None
        num = match.group("num")
        tail = window[match.end():match.end() + 3]
        if "%" in tail or re.match(r"\s*[/.\-]\s*\d", window[match.end():]):      # percentage / date
            continue
        digits = re.sub(r"\D", "", num)
        has_currency = bool(match.group("cur") or match.group("cur2"))
        unit = (match.group("unit") or "").lower()
        if re.fullmatch(r"(19|20)\d\d", digits) and not has_currency:              # a year
            continue
        value = parse_amount(num, decimal_comma=decimal_comma)
        if value is None:
            continue
        value *= UNITS.get(unit, 1)
        if value < 100 and not unit:
            continue
        return round(value, 2), match.group(0).strip()
    return None


def _date_after(text: str) -> tuple[object, str] | None:
    window = text[:WINDOW]
    dt = parse_datetime(window)
    if dt is None or not (2000 <= dt.year <= 2100):
        return None
    return dt, window.split("\n")[0][:WINDOW].strip()


def rule_fields(documents: list[tuple[str, str, str]], decimal_comma: bool) -> dict[str, Found]:
    """``documents`` = [(name, kind, text)], most authoritative first. First value found wins."""
    found: dict[str, Found] = {}
    for name, kind, text in documents:
        if not text:
            continue
        flat = text.replace("\xa0", " ")
        for field, anchor in ANCHORS.items():
            if field in found:
                continue
            for match in anchor.finditer(flat):
                after = flat[match.end():]
                snippet_start = max(0, match.start() - 10)
                if field in ("est_amount", "earnest_money_deposit", "document_cost"):
                    got = _amount_after(after, decimal_comma)
                    if got:
                        value, token = got
                        evidence = " ".join(flat[snippet_start:match.end() + after.find(token) + len(token)].split())
                        if field == "earnest_money_deposit":
                            value = str(int(value)) if float(value).is_integer() else str(value)
                        found[field] = Found(field, value, evidence[:300], name)
                        break
                else:
                    got = _date_after(after)
                    if got:
                        dt, line = got
                        value = to_datetime_str(dt) if field == "notice_deadline" else to_date_str(dt)
                        evidence = " ".join((flat[snippet_start:match.end()] + " " + line).split())
                        found[field] = Found(field, value, evidence[:300], name)
                        break
        if "eligibility" not in found:
            head = ELIGIBILITY.search(flat)
            if head:
                body = flat[head.end():head.end() + 2500]
                stop = NEXT_HEADING.search(body)
                section = " ".join(body[:stop.start() if stop else 1500].split())
                if len(section) >= 40:
                    found["eligibility"] = Found("eligibility", section[:1500], head.group(0).strip()[:120], name)
    return found


def _set_budget(record: dict, value: float) -> None:
    """Keep the budget fields consistent, as the engine's sources do."""
    record["est_amount"] = float(value)
    if is_empty(record.get("netbudgetlc")):
        record["netbudgetlc"] = float(value)
    if (record.get("currency") or "").upper() == "EUR" and is_empty(record.get("netbudgeteuro")):
        record["netbudgeteuro"] = float(value)


def apply_rule_fields(record: dict, ctx: Context, found: dict[str, Found]) -> list[str]:
    filled = []
    for field, item in found.items():
        if not is_empty(record.get(field)):
            continue
        if field == "est_amount":
            _set_budget(record, item.value)
        else:
            record[field] = item.value
        ctx.flag(field, "filled_from_document", INFO, f"{item.document}: {item.evidence}")
        filled.append(field)
    return filled


def corrigendum_check(record: dict, ctx: Context, documents: list[tuple[str, str, str]]) -> None:
    """A corrigendum with a different deadline is surfaced for review (the value is not changed silently)."""
    for name, kind, text in documents:
        if kind != "corrigendum" or not text:
            continue
        found = rule_fields([(name, kind, text)], decimal_comma=False).get("notice_deadline")
        current = record.get("notice_deadline")
        if found and current and found.value != current:
            ctx.flag("notice_deadline", "deadline_changed_by_corrigendum", REVIEW,
                     f"notice: {current}; corrigendum {name}: {found.value} ({found.evidence[:120]})")


# --------------------------------------------------------------------------- AI pass
SYSTEM = """You extract tender facts from the attachments of a public procurement notice for the DGMarket database.
Use only the attachment excerpts in the user message. When a field is not stated there, answer null.
"evidence" must be a short snippet copied character for character from the excerpts; values that cannot be found in the attachments are discarded.
Formats: dates with time YYYY/MM/DD HH:MM:SS, dates without time YYYY-MM-DD, amounts as plain numbers (convert lakh/crore to the full number only if the excerpt states the unit).
earnest_money_deposit is the bid security / EMD amount as digits. eligibility is a faithful summary of the bidder eligibility / qualification requirements in the original language."""


def relevant_excerpts(documents: list[tuple[str, str, str]], limit: int = 14000) -> str:
    spans: list[tuple[str, int, int, str]] = []
    for name, _kind, text in documents:
        for pattern in [*ANCHORS.values(), ELIGIBILITY]:
            for match in pattern.finditer(text):
                spans.append((name, max(0, match.start() - 300), min(len(text), match.end() + 700), text))
    spans.sort(key=lambda s: (s[0], s[1]))
    merged: list[list] = []
    for name, start, end, text in spans:
        if merged and merged[-1][0] == name and start <= merged[-1][2]:
            merged[-1][2] = max(merged[-1][2], end)
        else:
            merged.append([name, start, end, text])
    out, used = [], 0
    for name, start, end, text in merged:
        chunk = f"[{name}]\n{text[start:end].strip()}\n"
        if used + len(chunk) > limit:
            break
        out.append(chunk)
        used += len(chunk)
    return "\n".join(out)


def ai_document_fields(record: dict, ctx: Context, llm, documents: list[tuple[str, str, str]]) -> list[str]:
    wanted = tuple(f for f in TARGET_FIELDS if is_empty(record.get(f)))
    excerpts = relevant_excerpts(documents)
    if not wanted or not excerpts:
        return []
    props = load_schema()["$defs"]["tender"]["properties"]
    schema = field_answer_schema({name: props.get(name, {}) for name in wanted})
    user = (f"Source: {ctx.raw.script_name}\nFields to fill: {', '.join(wanted)}\n\nAttachment excerpts:\n{excerpts}")
    answer = llm.complete_json(SYSTEM, user, schema)
    source_text = "\n".join(text for _n, _k, text in documents)
    filled = []
    for name, item in (answer.get("fields") or {}).items():
        if name not in wanted or not isinstance(item, dict):
            continue
        value, evidence = item.get("value"), item.get("evidence")
        if value in (None, "", []):
            continue
        if not is_supported(name, value, evidence, source_text):
            ctx.flag(name, "ai_value_without_evidence", REVIEW, f"rejected value from attachments {value!r}")
            continue
        if name == "est_amount" and isinstance(value, (int, float)):
            _set_budget(record, value)
        else:
            record[name] = value
        ctx.flag(name, "filled_by_ai", INFO, "from attachments: " + json.dumps(evidence, ensure_ascii=False)[:200])
        filled.append(name)
    return filled
