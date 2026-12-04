"""Engine-first extraction orchestrator.

This follows ``tender_extractor.pipeline.process_record`` step for step, calling the
engine's own functions, but keeps the ``Context`` so the extra AI passes can run before
``finalise()``:

    rules (engine) -> apply_llm (engine, Claude) -> gap-fill -> CPV -> lot translations
    -> finalise (engine) -> validate_record (engine) -> one repair pass -> validate again

In rules-only mode the output is identical to ``process_record`` (checked by the parity
test over all gold records). Status and review reasons use the engine's ``Result``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from tender_extractor import pipeline as engine_pipeline
from tender_extractor.ai.llm_client import NullLLM, apply_llm, repair_with_llm
from tender_extractor.attachments.enrich import enrich
from tender_extractor.ingest.html_clean import clean_html
from tender_extractor.pipeline import Result
from tender_extractor.postprocess.defaults import empty_record
from tender_extractor.postprocess.rules import finalise
from tender_extractor.settings import load_profile
from tender_extractor.sources.base import INFO, REGISTRY, REVIEW, Context

from ..config import get_config
from ..engine import RawRecord, make_settings, schema_fields, validate_record
from ..llm.claude_client import ClaudeLLM, DemoLLM, LLMError
from ..llm.usage import Usage
from ..acquisition.fetcher import DGFetcher
from ..documents import run as doc_run
from ..documents.fields import ai_document_fields
from .cpv import apply_cpv
from .gapfill import run_gapfill
from .lots import translate_lots
from .translation_qa import check_translations

StageCallback = Callable[[str, str], None]
AI_FLAG_REASONS = {"filled_by_ai", "cpv_by_ai"}


class InputError(ValueError):
    """The five inputs are missing or malformed."""


def raw_from_inputs(inputs: dict, source_file: str = "chat", index: int = 0) -> RawRecord:
    """Build the engine's ``RawRecord`` from the five scraper inputs (with checks)."""
    notice_text = inputs.get("notice_text")
    if not isinstance(notice_text, str) or not notice_text.strip():
        raise InputError("notice_text (the notice page HTML) is required")
    script_name = inputs.get("script_name")
    if not isinstance(script_name, str) or not script_name.strip():
        raise InputError("script_name is required (e.g. in_ireps_spn)")
    notice_url = inputs.get("notice_url") or ""
    if not isinstance(notice_url, str):
        raise InputError("notice_url must be a string")
    attachments = inputs.get("attachments") or []
    if not isinstance(attachments, list) or not all(isinstance(a, dict) for a in attachments):
        raise InputError("attachments must be a list of objects")
    crawled_at = inputs.get("crawled_at") or datetime.now(timezone.utc).isoformat()
    if not isinstance(crawled_at, str):
        raise InputError("crawled_at must be an ISO timestamp string")
    return RawRecord(notice_text=notice_text, notice_url=notice_url.strip(),
                     attachments=[dict(a) for a in attachments], script_name=script_name.strip(),
                     crawled_at=crawled_at, source_file=source_file, index=index)


class UnavailableLLM:
    """AI mode is on but no model can be used: every call fails, so the engine and the AI
    passes record ``llm_unavailable`` on the record (status review) instead of crashing."""
    name = "unavailable"
    enabled = True

    def __init__(self, reason: str, usage: Usage):
        self.reason, self.usage = reason, usage

    def extract(self, prompt: str, schema: dict) -> dict:
        raise LLMError(self.reason)

    def complete_json(self, *args, **kwargs) -> dict:
        raise LLMError(self.reason)


def make_llm(mode: str, usage: Usage):
    if mode == "claude":
        return ClaudeLLM(usage=usage)
    if mode == "litellm":
        from ..llm.litellm_client import LiteLLMClient      # imported only when LiteLLM is in use
        try:
            return LiteLLMClient(usage=usage)
        except LLMError as exc:
            return UnavailableLLM(str(exc), usage)
    if mode == "mock":
        return DemoLLM(usage=usage)
    return NullLLM()


def _ai_label(mode: str, llm) -> str:
    if mode == "claude":
        return "Filling gaps and translating with Claude"
    if mode == "litellm":
        return f"Filling gaps and translating with {getattr(llm, 'model', 'LiteLLM')}"
    return "Running AI steps (demo)"


@dataclass
class ExtractionOutcome:
    result: Result
    mode: str
    ai_fields: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    elapsed_s: float = 0.0
    documents: dict | None = None                       # attachment report (documents step)
    document_fields: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def status(self) -> str:
        return self.result.status

    def output(self) -> dict:
        """The record exactly as the engine writes it (review records carry ``_review``)."""
        return self.result.output()

    def to_api(self) -> dict:
        record = self.result.record
        fields = schema_fields()
        return {
            "status": self.result.status,
            "schema_valid": not self.result.schema_errors,
            "schema_errors": [e.as_dict() for e in self.result.schema_errors],
            "field_count": sum(1 for name in fields if name in record),
            "schema_field_count": len(fields),
            "record": record,
            "review_reasons": self.result.review_reasons,
            "notes": [f.as_dict() for f in self.result.flags if f.severity == INFO],
            "ai_fields": self.ai_fields,
            "attachment": {"status": self.result.attachment.status, "detail": self.result.attachment.detail},
            "usage": self.usage.as_dict(),
            "mode": self.mode,
            "script_name": self.result.raw.script_name,
            "notice_url": self.result.raw.notice_url,
            "elapsed_s": round(self.elapsed_s, 2),
            "documents": self.documents,
            "document_fields": self.document_fields,
            "timings": {k: round(v, 2) for k, v in self.timings.items()},
        }


def _llm_broken(ctx: Context) -> bool:
    return any(f.reason == "llm_unavailable" for f in ctx.flags)


def _ai_step(name: str, ctx: Context, func, *args) -> list[str]:
    """Run one AI pass; a failure is recorded on the record and never stops it."""
    if _llm_broken(ctx):
        return []
    try:
        return func(*args) or []
    except LLMError as exc:
        ctx.flag("*", "llm_unavailable", REVIEW, f"{name}: {exc}")
    except Exception as exc:  # defensive: a bug in one pass must not lose the record
        ctx.flag("*", "ai_step_error", REVIEW, f"{name}: {type(exc).__name__}: {exc}")
    return []


def process(raw: RawRecord, mode: str | None = None, *, settings=None, fetcher=None, llm=None,
            on_stage: StageCallback | None = None, documents: bool | None = None,
            local_documents: list[dict] | None = None) -> ExtractionOutcome:
    """``documents=False`` runs the engine path only (used by the engine-parity test)."""
    started = time.monotonic()
    mode = mode or get_config().ai_mode
    settings = settings or make_settings()
    usage = getattr(llm, "usage", None) or Usage()
    llm = llm or make_llm(mode, usage)
    timings: dict[str, float] = {}
    marks = {"current": None, "t": time.monotonic()}
    external_stage = on_stage or (lambda _name, _label: None)

    def stage(name: str, label: str) -> None:            # also records how long each stage took
        now = time.monotonic()
        if marks["current"]:
            timings[marks["current"]] = timings.get(marks["current"], 0.0) + now - marks["t"]
        marks["current"], marks["t"] = name, now
        external_stage(name, label)

    use_documents = doc_run.enabled() if documents is None else documents
    if use_documents and fetcher is None:
        fetcher = DGFetcher(settings)                     # per-host pacing, proxies, block detection
        own_fetcher = True
    else:
        own_fetcher = False

    # --- engine rules (identical to process_record) --------------------------------
    stage("rules", "Running the DGMarket rules engine")
    engine_pipeline._load_sources()
    profile = load_profile(raw.script_name, settings)
    ctx = Context(raw=raw, doc=clean_html(raw.notice_text), profile=profile, settings=settings)
    if raw.attachments or profile.get("family") in ("in_ireps", "in_mahatenders"):
        stage("attachments", "Reading attachments")
    ctx.attach = enrich(ctx, fetcher)

    record = empty_record()
    record.update(engine_pipeline._static_fields(ctx))
    extractor = REGISTRY.get(profile["family"])
    if extractor is None:
        ctx.flag("*", "unknown_source", REVIEW, f"no rule extractor for {raw.script_name}")
    else:
        try:
            record.update(extractor(ctx))
        except Exception as exc:  # one bad page must not stop the batch
            ctx.flag("*", "extractor_error", REVIEW, f"{type(exc).__name__}: {exc}")
    if ctx.attach.text:
        record["notice_text"] = raw.notice_text + "\n" + ctx.attach.text

    # --- attachments: download, read (OCR when scanned), critical fields ----------------
    report = None
    if use_documents:
        try:
            report = doc_run.process_documents(record, ctx, fetcher, stage, local_documents)
        except Exception as exc:  # a document problem must never lose the record
            ctx.flag("attachments", "documents_step_error", REVIEW, f"{type(exc).__name__}: {exc}")
        finally:
            if own_fetcher:
                fetcher.close()

    # --- AI passes --------------------------------------------------------------------
    if llm.enabled:
        stage("ai", _ai_label(mode, llm))
    apply_llm(record, ctx, llm)               # engine: AI_FIELDS + translations (flags when disabled)
    if llm.enabled:
        _ai_step("gap-fill", ctx, run_gapfill, record, ctx, llm)
        if report is not None and report.texts:
            stage("documents_ai", "Reading attachments for value, bid security, deadline, eligibility")
            _ai_step("documents", ctx, ai_document_fields, record, ctx, llm, report.texts)
        stage("cpv", "Classifying CPV codes")
        _ai_step("cpv", ctx, apply_cpv, record, ctx, llm)
        stage("lots", "Translating lots")
        _ai_step("lots", ctx, translate_lots, record, ctx, llm)
        if mode == "mock":
            ctx.flag("*", "demo_mode_no_real_ai", REVIEW,
                     "demo/mock mode: no real AI ran, AI fields were left empty")

    # --- validation (engine) ------------------------------------------------------------
    stage("validating", "Validating against the DGMarket JSON schema")
    finalise(record, ctx)
    if use_documents:
        check_translations(record, ctx, ai_ran=llm.enabled and mode != "mock" and not _llm_broken(ctx))
    errors = validate_record(record)
    if errors and repair_with_llm(record, ctx, llm, errors):
        finalise(record, ctx)
        errors = validate_record(record)
    stage("done", "")

    result = Result(raw=raw, record=record, flags=ctx.flags, schema_errors=errors, attachment=ctx.attach)
    ai_fields = list(dict.fromkeys(f.field for f in ctx.flags if f.reason in AI_FLAG_REASONS))
    document_fields = list(dict.fromkeys(
        f.field for f in ctx.flags
        if f.reason == "filled_from_document" or (f.reason == "filled_by_ai" and f.detail.startswith("from attachments"))))
    return ExtractionOutcome(result=result, mode=mode, ai_fields=ai_fields, usage=usage,
                             elapsed_s=time.monotonic() - started,
                             documents=report.as_dict() if report is not None else None,
                             document_fields=document_fields, timings=timings)
