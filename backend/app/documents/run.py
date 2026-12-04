"""Per-record document step: collect -> download (parallel, block-aware) -> read (OCR when needed)
-> append text for the engine/AI -> rule-based critical fields -> missing/blocked attachment report."""
from __future__ import annotations

import os
from pathlib import Path
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field

from tender_extractor.attachments.enrich import _nit_url, _zip_url
from tender_extractor.sources.base import INFO, REVIEW, Context

from ..acquisition.blocking import MANUAL_HINT
from ..acquisition.fetcher import DGFetcher
from . import ocr
from .collect import CRITICAL_KINDS, EXPECTED, DocRef, classify, collect, priority, refine_kind
from .fields import apply_rule_fields, corrigendum_check, rule_fields
from .text import LOW_CONFIDENCE, MAX_PAGES, UnsupportedDocument, extract_file

MAX_FILES = int(os.environ.get("DG_DOC_MAX_FILES", "8"))
MINOR_PAGES = int(os.environ.get("DG_DOC_MINOR_PAGES", "12"))
MINOR_OCR_PAGES = int(os.environ.get("DG_OCR_MINOR_PAGES", "2"))     # OCR budget for non-critical documents
# generic rulebooks (e.g. IREPS general conditions) contain thresholds and examples, not this
# tender's facts: their text is kept in notice_text but they never feed field extraction
FIELD_SOURCE_EXCLUDED = {"conditions", "financial", "notice_copy"}
RULE_KINDS = {"nit", "specification", "boq", "corrigendum", "notice_document"}
WORKERS = int(os.environ.get("DG_DOC_WORKERS", "4"))
MAX_TEXT = int(os.environ.get("DG_DOC_MAX_CHARS", "200000"))


def enabled() -> bool:
    return os.environ.get("DG_DOCUMENTS", "1").strip().lower() not in ("0", "false", "off", "no")


@dataclass
class DocResult:
    url: str
    name: str
    kind: str
    origin: str
    critical: bool
    status: str = "pending"        # ok | skipped | failed | blocked | unsupported | engine
    detail: str = ""
    block_kind: str = ""
    pages: int = 0
    ocr_pages: int = 0
    chars: int = 0
    method: str = ""
    ocr_confidence: float | None = None
    seconds: float = 0.0


@dataclass
class DocumentReport:
    documents: list[DocResult] = field(default_factory=list)
    text_chars: int = 0
    fields_from_documents: list[str] = field(default_factory=list)
    expected_missing: list[str] = field(default_factory=list)
    seconds: float = 0.0
    texts: list[tuple[str, str, str]] = field(default_factory=list, repr=False)   # (name, kind, text) for AI

    def as_dict(self) -> dict:
        data = asdict(self)
        data.pop("texts", None)
        data["seconds"] = round(self.seconds, 2)
        for doc in data["documents"]:
            doc["seconds"] = round(doc["seconds"], 2)
        return data


def _engine_owned(ctx: Context) -> set[str]:
    """URLs the engine's own attachment step handles (IREPS NIT, Mahatenders ZIP), unless it could
    not read them because they are scanned - those are re-read here with OCR."""
    owned = set()
    family = ctx.profile.get("family")
    scanned = ctx.attach.status == "failed" and "scanned" in (ctx.attach.detail or "")
    if family == "in_ireps":
        url = _nit_url(ctx)
        if url and not scanned:
            owned.add(url)
    if family == "in_mahatenders" and ctx.raw.kind != "ca":
        url = _zip_url(ctx)
        if url:
            owned.add(url)
    return owned


def _download_and_read(ref: DocRef, result: DocResult, fetcher, script: str) -> str:
    started = time.monotonic()
    try:
        if ref.local_path:                              # came with the upload: nothing to download
            path = Path(ref.local_path)
        else:
            if isinstance(fetcher, DGFetcher):
                got, verdict = fetcher.fetch_checked(ref.url)
            else:
                got, verdict = fetcher.fetch(ref.url), None
            if verdict is not None and verdict.blocked:
                result.status, result.block_kind, result.detail = "blocked", verdict.kind, verdict.detail
                return ""
            if verdict is not None and verdict.kind == "archived":
                result.status, result.detail = "archived", verdict.detail
                return ""
            if not got.ok:
                result.status = "skipped" if got.status == "skipped" else "failed"
                result.detail = got.detail
                return ""
            path = got.path
        try:
            # critical documents are read in full (up to DG_DOC_MAX_PAGES); background documents briefly
            critical = ref.critical or ref.primary or ref.origin == "upload"
            doc = extract_file(path, ref.name, script, max_pages=MAX_PAGES if critical else MINOR_PAGES,
                               max_ocr_pages=None if critical else MINOR_OCR_PAGES)
        except UnsupportedDocument as exc:
            result.status, result.detail = "unsupported", str(exc)
            return ""
        except ocr.OCRUnavailable as exc:
            result.status, result.detail = "failed", str(exc)
            return ""
        except Exception as exc:  # corrupt / encrypted file
            result.status, result.detail = "failed", f"unreadable ({type(exc).__name__}: {str(exc)[:120]})"
            return ""
        result.status = "ok"
        result.pages, result.ocr_pages, result.method = doc.pages, doc.ocr_pages, doc.method
        result.ocr_confidence = doc.ocr_confidence
        result.chars = len(doc.text)
        result.detail = "; ".join(doc.warnings)[:300]
        return doc.text
    finally:
        result.seconds = time.monotonic() - started


def _upload_refs(local_documents: list[dict] | None) -> list[DocRef]:
    refs = []
    for item in local_documents or []:
        name = item["name"]
        kind = classify("", name, "")
        if item.get("primary") and kind == "other":
            kind = "notice_document"
        refs.append(DocRef(f"upload://{name}", name, "uploaded with the notice", Path(name).suffix.lstrip(".").lower(),
                           "upload", kind, local_path=item["path"], primary=bool(item.get("primary"))))
    return refs


def process_documents(record: dict, ctx: Context, fetcher, stage=None,
                      local_documents: list[dict] | None = None) -> DocumentReport:
    """``local_documents``: files that came with the upload (a PDF notice, the documents of a ZIP)."""
    started = time.monotonic()
    report = DocumentReport()
    refs = _upload_refs(local_documents) + collect(ctx.raw)
    if not refs and not EXPECTED.get((ctx.profile.get("family"), ctx.raw.kind)):
        return report
    if stage:
        stage("documents", f"Reading {len(refs)} attachment(s)" if refs else "Checking attachments")
    owned = _engine_owned(ctx)
    script = ocr.script_for_language(record.get("main_language"))
    todo: list[tuple[DocRef, DocResult]] = []
    for ref in sorted(refs, key=lambda r: (not r.primary, r.origin != "upload", priority(r))):
        result = DocResult(ref.url, ref.name, ref.kind, ref.origin, ref.critical)
        report.documents.append(result)
        if ref.url in owned:
            result.status, result.detail = "engine", f"read by the engine's {ref.kind.upper()} parser ({ctx.attach.status})"
        elif ref.kind == "notice_copy":
            result.status, result.detail = "skipped", "PDF copy of the notice page (already read)"
        elif len(todo) >= MAX_FILES:
            result.status, result.detail = "skipped", f"limit of {MAX_FILES} attachments per notice"
        else:
            todo.append((ref, result))

    texts: dict[str, str] = {}
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, min(WORKERS, len(todo)))) as pool:
            futures = {pool.submit(_download_and_read, ref, result, fetcher, script): ref for ref, result in todo}
            for future, ref in futures.items():
                texts[ref.url] = future.result()

    # text for the engine / AI and for notice_text (client rule: attachment text belongs in notice_text)
    parts, used = [], 0
    for ref, result in todo:
        text = texts.get(ref.url) or ""
        if not text.strip():
            continue
        kind = refine_kind(ref.kind, text)
        if kind != ref.kind:
            result.kind = kind
            result.critical = kind in CRITICAL_KINDS
        report.texts.append((ref.name, kind, text))
        if ref.primary:
            continue                   # the uploaded notice document already is notice_text
        chunk = f"\n=== Attachment: {ref.name} ({kind}) ===\n{text}"
        if used + len(chunk) > MAX_TEXT:
            chunk = chunk[: max(0, MAX_TEXT - used)]
        parts.append(chunk)
        used += len(chunk)
    combined = "".join(parts)
    report.text_chars = len(combined)
    if combined:
        ctx.attach.text = (ctx.attach.text or "") + combined
        record["notice_text"] = (record.get("notice_text") or "") + combined

    # critical fields from documents (rules; the AI pass runs later in AI modes)
    decimal_comma = (record.get("main_language") or "EN").upper() != "EN" or (record.get("currency") or "") == "EUR"
    sources = [t for t in report.texts if t[1] not in FIELD_SOURCE_EXCLUDED]
    # deterministic rules read only documents that carry this tender's own facts
    rule_sources = [t for t in sources if t[1] in RULE_KINDS]
    ordered = [t for t in rule_sources if t[1] != "corrigendum"] + [t for t in rule_sources if t[1] == "corrigendum"]
    report.fields_from_documents = apply_rule_fields(record, ctx, rule_fields(ordered, decimal_comma))
    corrigendum_check(record, ctx, sources)
    report.texts = sources                     # the AI pass reads tender-specific documents only

    # flags: blocked / failed / missing attachments (critical ones need review)
    for result in report.documents:
        severity = REVIEW if result.critical else INFO
        if result.status == "blocked":
            hint = MANUAL_HINT.get(result.block_kind, "")
            ctx.flag("attachments", "attachment_blocked", severity, f"{result.name}: {result.detail}. {hint}")
        elif result.status == "failed":
            ctx.flag("attachments", "attachment_download_failed", severity, f"{result.name}: {result.detail}")
        elif result.status == "archived":
            ctx.flag("attachments", "attachment_archived", severity,
                     f"{result.name}: {result.detail} (restore it in the document store, then re-run)")
        elif result.status == "skipped" and "offline" in result.detail:
            ctx.flag("attachments", "attachment_not_downloaded", INFO, f"{result.name}: {result.detail}")
        elif result.status == "unsupported":
            ctx.flag("attachments", "attachment_unsupported", INFO, f"{result.name}: {result.detail}")
        elif result.status == "ok" and result.ocr_pages:
            ctx.flag("attachments", "attachment_ocr", INFO,
                     f"{result.name}: {result.ocr_pages} page(s) read with OCR (confidence {result.ocr_confidence})")
            if result.critical and (result.ocr_confidence or 0) < LOW_CONFIDENCE:
                ctx.flag("attachments", "ocr_low_confidence", REVIEW,
                         f"{result.name}: OCR confidence {result.ocr_confidence} - check the extracted values")
        if result.kind == "corrigendum" and result.status in ("ok", "engine"):
            ctx.flag("attachments", "corrigendum_attached", INFO, result.name)
    kinds_present = {r.kind for r in report.documents}
    for kind in EXPECTED.get((ctx.profile.get("family"), ctx.raw.kind), []):
        if kind not in kinds_present:
            report.expected_missing.append(kind)
            ctx.flag("attachments", "attachment_missing", REVIEW,
                     f"this source normally provides a {kind.upper()} document; none was attached by the scraper")
    report.seconds = time.monotonic() - started
    return report
