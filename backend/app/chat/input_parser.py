"""Work out the five scraper inputs from whatever the user pasted or uploaded.

Deterministic, no AI: the user should never have to fill a form.

* scraper JSON (one object, an array, or ``{"records": [...]}``) -> the five fields as given
* raw HTML -> ``notice_text``; ``notice_url`` from the message, ``<link rel=canonical>``,
  ``og:url`` or ``<base href>``; ``script_name`` from the URL's domain plus page/message cues
* ``crawled_at`` defaults to now (UTC); ``attachments`` to ``[]``

Anything essential that cannot be determined is reported in ``missing`` so the assistant
can ask one short question.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from ..engine import known_script_names

SCRIPT_NAMES = known_script_names()
FAMILIES = sorted({name.rsplit("_", 1)[0] for name in SCRIPT_NAMES})
KINDS_BY_FAMILY = {fam: sorted(n.rsplit("_", 1)[1] for n in SCRIPT_NAMES if n.rsplit("_", 1)[0] == fam)
                   for fam in FAMILIES}

DOMAIN_FAMILY = (
    ("ted.europa.eu", "eu_tedeuropa"),
    ("find-tender.service.gov.uk", "gb_findtenserv"),
    ("ireps.gov.in", "in_ireps"),
    ("mahatenders", "in_mahatenders"),
    ("marchesonline", "fr_marcheson"),
)
TEXT_FAMILY = (
    (re.compile(r"\bted\b|tenders electronic daily|ted\.europa", re.I), "eu_tedeuropa"),
    (re.compile(r"find[- ]a[- ]tender|find-tender|findtenserv", re.I), "gb_findtenserv"),
    (re.compile(r"\bireps\b", re.I), "in_ireps"),
    (re.compile(r"maha ?tenders?", re.I), "in_mahatenders"),
    (re.compile(r"march[ée]s ?online|marcheson", re.I), "fr_marcheson"),
)
KIND_WORDS = (
    (re.compile(r"\b(amendment|corrigendum|change notice|amd)\b", re.I), "amd"),
    (re.compile(r"\b(contract award|award notice|awarded|award|attribution|\bca\b)\b", re.I), "ca"),
    (re.compile(r"\b(tender notice|contract notice|call for tender|spn|invitation)\b", re.I), "spn"),
)
SCRIPT_RE = re.compile(r"\b(" + "|".join(map(re.escape, SCRIPT_NAMES)) + r")\b", re.I)
URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)
HTML_RE = re.compile(r"<\s*(html|body|div|table|tbody|tr|td|p|span|section|article|head|meta|h[1-6])\b", re.I)
CANONICAL_RES = (
    re.compile(r"<link[^>]+rel=[\"']canonical[\"'][^>]*href=[\"']([^\"']+)", re.I),
    re.compile(r"<link[^>]+href=[\"']([^\"']+)[\"'][^>]*rel=[\"']canonical", re.I),
    re.compile(r"<meta[^>]+property=[\"']og:url[\"'][^>]*content=[\"']([^\"']+)", re.I),
    re.compile(r"<base[^>]+href=[\"']([^\"']+)", re.I),
)

# Page cues, derived from the gold pages (see tests/unit/test_input_parser.py for measured accuracy).
# Applied to the first part of the tag-stripped page text.
PAGE_FAMILY_CUES = (
    (re.compile(r"TED v2 - Viewer|\bTED \d{8}-\d{4}\b"), "eu_tedeuropa"),
    (re.compile(r"Procurement Act 2023|Notice identifier: \d{4}/S|find-tender", re.I), "gb_findtenserv"),
    (re.compile(r"Dept/Rly|ireps", re.I), "in_ireps"),
    (re.compile(r"Organisation Chain|Tender Reference Number|Tender Ref No|mahatenders", re.I), "in_mahatenders"),
    (re.compile(r"marchesonline|Appels d.offres Nouvelle recherche|Avis n°A[OM]-", re.I), "fr_marcheson"),
)
PAGE_KIND_CUES = {
    "eu_tedeuropa": (("amd", re.compile(r"\d{8}-\d{4} - (Contract modification|Change|Corrigendum)", re.I)),
                     ("ca", re.compile(r"\d{8}-\d{4} - Result", re.I)),
                     ("spn", re.compile(r"\d{8}-\d{4} - (Competition|Planning|Contract notice)", re.I))),
    "gb_findtenserv": (("ca", re.compile(r"\bUK(5|6|7|8|9|10|11|12|13|14|15|16|17)\b|Contract award notice|Award notice",
                                         re.I)),
                       ("spn", re.compile(r"\bUK[1-4]\b|Tender notice|Contract notice", re.I))),
    "in_mahatenders": (("ca", re.compile(r"\bAOC\b|Bids List|Award of Contract|Tender Status", re.I)),
                       ("spn", re.compile(r"Basic Details|Tender Reference Number", re.I))),
    "fr_marcheson": (("ca", re.compile(r"/attribution/|Avis n°AM-|avis d.attribution|attributaire", re.I)),
                     ("spn", re.compile(r"Avis n°AO-|/appels-offres/avis/|Limite de r[ée]ponse", re.I))),
    "in_ireps": (("spn", re.compile(r"Tender No", re.I)),),
}

INPUT_FIELDS = ("notice_text", "notice_url", "attachments", "script_name", "crawled_at")
# Inputs that cannot be defaulted: notice_url must be a valid URI under the client schema,
# script_name selects the source rules. crawled_at and attachments have safe defaults.
ESSENTIAL = ("notice_text", "script_name", "notice_url")


def first_url(text: str | None) -> str | None:
    for candidate in URL_RE.findall(text or ""):
        return candidate.rstrip(".,);]")
    return None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Detection:
    kind: str                       # record | batch | html | text | none
    records: list[dict] = field(default_factory=list)   # five-field dicts
    missing: list[str] = field(default_factory=list)    # for single records
    assumptions: list[str] = field(default_factory=list)
    family: str | None = None
    script_name: str | None = None
    given: dict = field(default_factory=dict)            # inputs the user stated (message labels / field files)
    problems: list[str] = field(default_factory=list)    # stated inputs that could not be used

    def summary(self) -> dict:
        first = self.records[0] if self.records else {}
        out = {
            "kind": self.kind,
            "records": len(self.records),
            "script_name": self.script_name or first.get("script_name"),
            "notice_url": first.get("notice_url") or None,
            "html_chars": len(first.get("notice_text") or ""),
            "attachments": len(first.get("attachments") or []),
            "missing": self.missing,
            "assumptions": self.assumptions,
        }
        if self.given:
            out["given"] = self.given
        if self.problems:
            out["problems"] = self.problems
        return out


def looks_like_html(text: str) -> bool:
    return bool(text) and len(HTML_RE.findall(text[:200_000])) >= 2


LONG_TEXT = 3000          # pasted plain text this long is treated as a notice page


TENDER_WORDS = re.compile(
    r"\b(tender|bid|bidder|procurement|contracting authority|closing date|submission|deadline|earnest money|emd|"
    r"estimated (?:value|cost)|notice inviting|nit|boq|lot|appel d.offres|marché|ausschreibung|licitación|przetarg)\b", re.I)


def looks_like_notice(text: str) -> bool:
    """HTML, plain page text from a known portal, long text, or shorter text full of tender vocabulary."""
    if not text:
        return False
    if looks_like_html(text):
        return True
    stripped = text.strip()
    if len(stripped) >= LONG_TEXT or (len(stripped) >= 800 and page_family(stripped) is not None):
        return True
    # a pasted notice extract: several lines with tender vocabulary (a chat question is short and has few)
    return len(stripped) >= 120 and stripped.count("\n") >= 2 and len(set(m.lower() for m in TENDER_WORDS.findall(stripped))) >= 3


# Field-name aliases seen in scraper exports (compared case-insensitively, ignoring _ - and spaces)
KEY_ALIASES = {
    "notice_text": ("noticetext", "noticehtml", "html", "pagehtml", "rawhtml", "content", "body", "text", "pagetext",
                    "description_html"),
    "notice_url": ("noticeurl", "url", "link", "sourceurl", "pageurl", "detailurl", "tenderurl"),
    "script_name": ("scriptname", "script", "source", "sourcename", "spider"),
    "crawled_at": ("crawledat", "crawled", "scrapedat", "scraped", "fetchedat", "timestamp"),
    "attachments": ("attachments", "documents", "files", "attachment"),
}
WRAPPER_KEYS = ("records", "data", "items", "results", "notices", "tenders", "rows")


def _norm_key(key: str) -> str:
    return re.sub(r"[\s_\-]", "", str(key)).lower()


def canonical_record(item: dict) -> dict | None:
    """Map alias keys (Notice_Text, noticeText, html, url...) to the five input names; None if no notice text."""
    by_norm = {_norm_key(k): v for k, v in item.items()}
    out = dict(item)
    for field, aliases in KEY_ALIASES.items():
        if out.get(field):
            continue
        for alias in (_norm_key(field), *aliases):
            value = by_norm.get(alias)
            if value not in (None, "", []):
                out[field] = value
                break
    text = out.get("notice_text")
    return out if isinstance(text, str) and text.strip() else None


def _json_values(stripped: str):
    try:
        return [json.loads(stripped)]
    except (json.JSONDecodeError, ValueError):
        pass
    values = []                                   # JSON Lines: one object per line
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            values.append(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            return []
    return values


def parse_json_records(text: str) -> list[dict] | None:
    """Scraper JSON (object, array, wrapper object or JSON Lines) -> list of records, else ``None``."""
    stripped = (text or "").lstrip("\ufeff \t\r\n")
    if not stripped or stripped[0] not in "[{":
        return None
    items: list = []
    for data in _json_values(stripped):
        if isinstance(data, dict):
            wrapped = next((data[k] for k in WRAPPER_KEYS if isinstance(data.get(k), list)), None)
            items.extend(wrapped if wrapped is not None else [data])
        elif isinstance(data, list):
            items.extend(data)
    records = [r for r in (canonical_record(i) for i in items if isinstance(i, dict)) if r]
    return records or None


def url_family(url: str | None) -> str | None:
    if not url:
        return None
    host = urlsplit(url).netloc.lower()
    for needle, family in DOMAIN_FAMILY:
        if needle in host:
            return family
    return None


def text_family(text: str | None) -> str | None:
    for pattern, family in TEXT_FAMILY:
        if text and pattern.search(text):
            return family
    return None


def explicit_script_name(text: str | None) -> str | None:
    match = SCRIPT_RE.search(text or "")
    return match.group(1).lower() if match else None


def explicit_kind(text: str | None) -> str | None:
    for pattern, kind in KIND_WORDS:
        if text and pattern.search(text):
            return kind
    return None


def page_text(html: str, limit: int = 4000) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html[:200_000], flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())[:limit]


def page_family(html: str) -> str | None:
    head = page_text(html)
    for pattern, family in PAGE_FAMILY_CUES:
        if pattern.search(head):
            return family
    return None


def page_kind(family: str, html: str, url: str | None = None) -> str | None:
    head = (url or "") + " " + page_text(html)
    for kind, pattern in PAGE_KIND_CUES.get(family, ()):
        if pattern.search(head):
            return kind
    return None


def html_url(html: str) -> str | None:
    for pattern in CANONICAL_RES:
        match = pattern.search(html[:100_000])
        if match and match.group(1).startswith("http"):
            return match.group(1)
    return None


def infer_script_name(*, html: str, url: str | None, message: str) -> tuple[str | None, str | None, list[str]]:
    """Returns ``(script_name, family, assumptions)``."""
    assumptions: list[str] = []
    explicit = explicit_script_name(message)
    if explicit:
        return explicit, explicit.rsplit("_", 1)[0], assumptions
    family = url_family(url) or text_family(message) or url_family(html_url(html))
    if not family:
        family = page_family(html)
        if family:
            assumptions.append(f"source {family} recognised from the page layout")
    if not family:
        return None, None, assumptions
    kinds = KINDS_BY_FAMILY.get(family, ["spn"])
    kind = explicit_kind(message)
    if kind not in kinds:
        kind = page_kind(family, html, url)
        if kind in kinds:
            assumptions.append(f"notice type '{kind}' inferred from the page wording")
    if kind not in kinds:
        if len(kinds) == 1:
            kind = kinds[0]
        else:
            return None, family, assumptions
    return f"{family}_{kind}", family, assumptions


def normalise_record(item: dict, fallback_script: str | None = None, defaults: dict | None = None) -> dict:
    """The five inputs of a scraper record; ``defaults`` (values the user stated) fill what the record lacks."""
    defaults = defaults or {}
    attachments = item.get("attachments") or []
    if not isinstance(attachments, list):
        attachments = []
    attachments = [dict(a) for a in attachments if isinstance(a, dict)]     # scraper values are kept as they are
    return {
        "notice_text": item.get("notice_text") or "",
        "notice_url": item.get("notice_url") or "",
        "attachments": attachments or defaults.get("attachments") or [],
        "script_name": item.get("script_name") or fallback_script or "",
        "crawled_at": item.get("crawled_at") or defaults.get("crawled_at") or now_iso(),
    }


# ------------------------------------------------------------------ inputs stated by the user
# "script_name: in_ireps_spn", "crawled_at: 2026-01-30 10:30", "notice_url: https://...",
# "attachments: [...]" in the message, or files named after the field (``script_name.txt``).
LABEL_WORDS = {
    "notice_url": r"notice[ _-]?url|url|link",
    "script_name": r"script[ _-]?name|script|source",
    "crawled_at": r"crawled[ _-]?at|crawled|scraped[ _-]?at|crawl[ _-]?(?:date|time)",
    "attachments": r"attachments?",
}
# unambiguous labels only: used to pull label lines out of a pasted notice (a page may say "Link:")
STRICT_WORDS = r"notice[ _-]?url|script[ _-]?name|crawled[ _-]?at|scraped[ _-]?at"
LABEL_RE = re.compile(r"(?<![\w/.-])(" + "|".join(f"(?P<{f}>{w})" for f, w in LABEL_WORDS.items()) + r")\s*[:=]\s*", re.I)
STRICT_LINE_RE = re.compile(r"^\s*(?:" + STRICT_WORDS + r")\s*[:=]\s*\S", re.I)
NOTICE_LABEL_RE = re.compile(r"(?<![\w/.-])notice[ _-]?(?:text|html)\s*[:=][ \t]*", re.I)
FIELD_FILE_NAMES = {"noticeurl": "notice_url", "url": "notice_url", "scriptname": "script_name",
                    "crawledat": "crawled_at", "scrapedat": "crawled_at", "attachments": "attachments"}
DATE_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
                "%d-%m-%Y", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
                "%Y/%m/%d", "%d %b %Y %H:%M", "%d %b %Y", "%d %B %Y %H:%M", "%d %B %Y")


def parse_crawled_at(value) -> str | None:
    """A date/time in a common form -> ISO 8601 with a time zone (UTC when none is given), as the scrapers write it.

    Day-first for slashed dates (30/01/2026), as on the supported portals. Epoch seconds/milliseconds work too.
    """
    text = str(value or "").strip().strip("\"'").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{10}(?:\.\d+)?|\d{13}", text):
        stamp = datetime.fromtimestamp(float(text) / (1000 if len(text) == 13 else 1), timezone.utc)
        return stamp.isoformat()
    tokens = text.split()
    for candidate in dict.fromkeys([text, " ".join(tokens[:2]), tokens[0]]):     # tolerate trailing words
        stamp = None
        try:
            stamp = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", candidate))
        except ValueError:
            for fmt in DATE_FORMATS:
                try:
                    stamp = datetime.strptime(candidate, fmt)
                    break
                except ValueError:
                    continue
        if stamp is not None:
            if not 1990 <= stamp.year <= 2100:
                return None
            return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).isoformat()
    return None


def _attachment(item) -> dict | None:
    if isinstance(item, str) and URL_RE.match(item.strip()):
        url = item.strip().rstrip(".,;)]")
        name = urlsplit(url).path.rsplit("/", 1)[-1] or "attachment"
        return {"external_url": url, "file_description": name, "file_name": name, "file_size": 0.0, "file_type": None}
    if isinstance(item, dict):
        out = dict(item)
        if not out.get("external_url"):
            url = next((out[k] for k in ("url", "link", "href", "file_url", "download_url") if isinstance(out.get(k), str)), None)
            if not url:
                return None
            out["external_url"] = url
        return out
    return None


def normalise_attachments(value) -> list[dict]:
    """Scraper attachment objects, or plain URLs (a list, or text with one URL per line/comma)."""
    if isinstance(value, str):
        stripped = value.strip()
        try:
            value = json.loads(stripped) if stripped[:1] in "[{" else URL_RE.findall(stripped)
        except (json.JSONDecodeError, ValueError):
            value = URL_RE.findall(stripped)
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    return [a for a in (_attachment(i) for i in value) if a]


def field_value(name: str, raw) -> tuple[object | None, str | None]:
    """Check one stated input. Returns ``(value, None)`` or ``(None, problem)``."""
    text = raw.strip() if isinstance(raw, str) else raw
    if text in (None, "", []):
        return None, f"{name} was empty"
    if name == "notice_url":
        url = first_url(str(text))
        return (url, None) if url else (None, f"notice_url {str(text)[:60]!r} is not a web address (http/https)")
    if name == "script_name":
        word = str(text).split()[0].strip(",;.'\"").lower()
        if word in SCRIPT_NAMES:
            return word, None
        resolved = resolve_script_answer(str(text))
        if resolved:
            return resolved, None
        return None, f"script_name {word!r} is not a known source (known: {', '.join(SCRIPT_NAMES)})"
    if name == "crawled_at":
        stamp = parse_crawled_at(text)
        return (stamp, None) if stamp else (None, f"crawled_at {str(text)[:40]!r} is not a date/time I can read "
                                                  "(use e.g. 2026-01-30T10:30:00Z or 30/01/2026 10:30)")
    if name == "attachments":
        items = normalise_attachments(text)
        return (items, None) if items else (None, "attachments must be a JSON list of attachment objects or URLs")
    return None, f"unknown input {name}"


def message_fields(message: str | None) -> tuple[dict, list[str]]:
    """Inputs stated in a message as ``label: value`` (several may share one line)."""
    text = message or ""
    matches = list(LABEL_RE.finditer(text))
    given, problems = {}, []
    for index, match in enumerate(matches):
        name = next(f for f in LABEL_WORDS if match.group(f))
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        line_end = text.find("\n", match.end())
        raw = text[match.end(): end if line_end == -1 else min(end, line_end)]
        if name == "attachments" and raw.strip()[:1] == "[":            # a JSON list may span lines
            raw = text[match.end(): end]
        value, problem = field_value(name, raw)
        if value is not None:
            given[name] = value
        elif re.fullmatch(STRICT_WORDS + r"|attachments?", match.group(1), re.I):
            # a loose word ("source: IREPS", "link: below") that is not a value is just prose: report clear labels only
            problems.append(problem)
    return given, problems


def field_file(filename: str | None, text: str) -> str | None:
    """The input a small uploaded file holds when it is named after it (``script_name``, ``crawled_at.txt``...)."""
    if not filename:
        return None
    stem = re.sub(r"\.(txt|json)$", "", filename.rsplit("/", 1)[-1], flags=re.I)
    name = FIELD_FILE_NAMES.get(_norm_key(stem))
    if name is None or parse_json_records(text) is not None:
        return None
    return name


def _pull_label_lines(payload: str) -> tuple[str, str]:
    """Move leading/trailing ``script_name: ...`` style lines out of a pasted notice into the instruction."""
    lines = payload.split("\n")
    head, tail = [], []
    while lines and (STRICT_LINE_RE.match(lines[0]) or (head and not lines[0].strip())):
        head.append(lines.pop(0))
    while lines and (STRICT_LINE_RE.match(lines[-1]) or not lines[-1].strip()):
        tail.insert(0, lines.pop())
    moved = "\n".join(x for x in head + tail if x.strip())
    return "\n".join(lines), moved


def script_from_filename(filename: str | None) -> str | None:
    """Engine convention: ``<script_name>_<YYYY-MM-DD...>.json``."""
    if not filename:
        return None
    name = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    candidate = name.split("_2")[0]
    return candidate if candidate in SCRIPT_NAMES else explicit_script_name(name)


MIN_EXPLICIT_CHARS = 40     # an uploaded file / pasted payload this long is taken as the notice text


def detect(content: str, *, message: str = "", filename: str | None = None, explicit: bool | None = None) -> Detection:
    """Detect the five inputs in ``content`` (an upload or pasted text).

    ``explicit``: the content was deliberately given as a notice (an uploaded file, or a payload
    pasted into the chat), so any non-empty text counts as ``notice_text`` - not only HTML or long
    pages. Uploads (``filename`` set) are explicit by default.
    """
    if explicit is None:
        explicit = filename is not None
    given, problems = message_fields(message)
    records = parse_json_records(content)
    if records is not None:
        fallback = given.get("script_name") or explicit_script_name(message) or script_from_filename(filename)
        if len(records) > 1:
            # one stated value cannot belong to every record, except the crawl time and the source
            normalised = [normalise_record(r, fallback, {k: v for k, v in given.items() if k == "crawled_at"})
                          for r in records]
            missing_script = sum(1 for r in normalised if not r["script_name"])
            assumptions = [f"{missing_script} records have no script_name"] if missing_script else []
            unused = [k for k in given if k in ("notice_url", "attachments")]
            if unused:
                assumptions.append(f"{', '.join(unused)} from your message not applied: each record has its own")
            return Detection("batch", normalised, ["script_name"] if missing_script else [], assumptions,
                             given=given, problems=problems)
        record = normalise_record(records[0], fallback)
        record.update(given)                       # a value the user states wins over the scraped one
        if not record["notice_url"]:
            url = message_url(message, given)
            if url:
                record["notice_url"] = url
        missing = [f for f in ESSENTIAL if not record[f]]
        return Detection("record", [record], missing, script_name=record["script_name"] or None,
                         given=given, problems=problems)

    if looks_like_notice(content) or (explicit and len((content or "").strip()) >= MIN_EXPLICIT_CHARS):
        url = given.get("notice_url") or message_url(message, given)
        assumptions = []
        if not url:
            url = html_url(content)
            if url:
                assumptions.append("notice_url taken from the page's canonical link")
        if given.get("script_name"):
            script, family, more = given["script_name"], given["script_name"].rsplit("_", 1)[0], []
        else:
            script, family, more = infer_script_name(html=content, url=url, message=message)
        assumptions += more
        record = {"notice_text": content, "notice_url": url or "", "attachments": given.get("attachments") or [],
                  "script_name": script or "", "crawled_at": given.get("crawled_at") or now_iso()}
        missing = [f for f in ESSENTIAL if not record[f]]
        return Detection("notice", [record], missing, assumptions, family=family, script_name=script,
                         given=given, problems=problems)

    return Detection("text" if (content or "").strip() else "none", given=given, problems=problems)


def message_url(message: str | None, given: dict) -> str | None:
    """The first URL in the message that is not one of the attachments the user listed."""
    skip = {a.get("external_url") for a in given.get("attachments") or []}
    for candidate in URL_RE.findall(message or ""):
        url = candidate.rstrip(".,);]")
        if url not in skip:
            return url
    return None


INSTRUCTION_MAX = 4000          # room for stated inputs such as an attachments list


def split_pasted(message: str) -> tuple[str, str | None]:
    """Split a chat message into (instruction text, pasted payload or None).

    A payload is scraper JSON or HTML. Text before the payload (``"extract this: <html>..."``)
    is kept as the instruction.
    """
    text = message or ""
    stripped = text.strip()
    if parse_json_records(stripped) is not None:
        return "", stripped
    # instruction followed by scraper JSON (checked before HTML: notice_text inside JSON holds tags)
    brace = re.search(r"[\[{]\s*[\"{]", text)
    if brace and brace.start() <= INSTRUCTION_MAX and parse_json_records(text[brace.start():]) is not None:
        return text[: brace.start()].strip()[:INSTRUCTION_MAX], text[brace.start():]
    # "notice_text: ..." - everything after the label is the notice, whatever its length or format
    label = NOTICE_LABEL_RE.search(text)
    if label and text[label.end():].strip():
        payload, moved = _pull_label_lines(text[label.end():])
        return _join(text[: label.start()], moved), payload.strip("\r\n")
    if looks_like_html(text):
        first = re.search(r"<", text)
        lead = text[: first.start()].strip() if first else ""
        payload, moved = _pull_label_lines(text[first.start():] if first else text)
        return _join(lead, moved), payload
    if looks_like_notice(text):
        payload, moved = _pull_label_lines(text)
        # plain page text: a short first line that reads like a request is the instruction
        first_line, _, rest = payload.strip().partition("\n")
        if len(first_line) <= 200 and INSTRUCTION_RE.search(first_line) and rest.strip():
            return _join(first_line, moved), rest
        return _join("", moved), payload
    return text, None


def _join(*parts: str) -> str:
    return "\n".join(p.strip() for p in parts if p and p.strip())[:INSTRUCTION_MAX]


INSTRUCTION_RE = re.compile(r"\b(extract|process|generate|convert|json|fields?|parse|fill)\b", re.I)


def resolve_script_answer(message: str, family: str | None = None) -> str | None:
    """Interpret a short reply such as ``in_ireps_spn``, ``ireps`` or ``award`` to a pending question."""
    explicit = explicit_script_name(message)
    if explicit:
        return explicit
    fam = text_family(message) or family
    if not fam:
        return None
    kinds = KINDS_BY_FAMILY.get(fam, [])
    kind = explicit_kind(message)
    if kind in kinds:
        return f"{fam}_{kind}"
    if len(kinds) == 1:
        return f"{fam}_{kinds[0]}"
    return None
