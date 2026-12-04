import { AlertTriangle, Check, Copy, Download, FileJson, Info, ListTree, Paperclip, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";

import { api, resultDownloadUrl } from "@/lib/api";
import { MODE_LABEL, aiPathSet, usageSummary } from "@/lib/format";
import type { ResultView, ReviewReason } from "@/lib/types";
import JsonViewer from "./JsonViewer";

type Tab = "json" | "fields" | "review" | "documents";

const DOC_STATUS: Record<string, { label: string; className: string }> = {
  ok: { label: "read", className: "bg-valid/15 text-valid" },
  engine: { label: "engine", className: "bg-sky-500/15 text-sky-300" },
  blocked: { label: "blocked", className: "bg-danger/15 text-red-300" },
  archived: { label: "archived", className: "bg-review/15 text-review" },
  failed: { label: "failed", className: "bg-danger/15 text-red-300" },
  unsupported: { label: "unsupported", className: "bg-surface-3 text-muted" },
  skipped: { label: "skipped", className: "bg-surface-3 text-muted" },
};

function DocumentsTable({ report }: { report: NonNullable<ResultView["documents"]> }) {
  return (
    <div className="space-y-2 text-xs" data-testid="documents-tab">
      {report.expected_missing.length > 0 && (
        <div className="rounded-md bg-review/10 px-2 py-1.5 text-amber-200">
          Expected but not attached: {report.expected_missing.map((k) => k.toUpperCase()).join(", ")}
        </div>
      )}
      <table className="w-full text-left">
        <thead className="text-faint">
          <tr>
            <th className="py-1 pr-2 font-medium">Attachment</th>
            <th className="py-1 pr-2 font-medium">Kind</th>
            <th className="py-1 pr-2 font-medium">Status</th>
            <th className="py-1 pr-2 font-medium">Pages</th>
            <th className="py-1 font-medium">Detail</th>
          </tr>
        </thead>
        <tbody>
          {report.documents.map((doc) => {
            const status = DOC_STATUS[doc.status] ?? DOC_STATUS.skipped;
            return (
              <tr key={doc.url} className="border-t border-line/60 align-top">
                <td className="max-w-[14rem] py-1.5 pr-2">
                  <a href={doc.url} target="_blank" rel="noreferrer" className="break-all text-[#9cdcfe] hover:underline">
                    {doc.name}
                  </a>
                  {doc.critical && <span className="ml-1 text-[10px] text-amber-300">critical</span>}
                </td>
                <td className="py-1.5 pr-2 text-muted">{doc.kind}</td>
                <td className="py-1.5 pr-2">
                  <span className={`rounded px-1.5 py-0.5 font-semibold ${status.className}`}>
                    {doc.status === "blocked" ? doc.block_kind.replace(/_/g, " ") : status.label}
                  </span>
                </td>
                <td className="whitespace-nowrap py-1.5 pr-2 text-muted">
                  {doc.pages || "-"}
                  {doc.ocr_pages > 0 && ` (${doc.ocr_pages} OCR${doc.ocr_confidence != null ? `, ${Math.round(doc.ocr_confidence * 100)}%` : ""})`}
                </td>
                <td className="py-1.5 text-faint">{doc.detail}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {report.fields_from_documents.length > 0 && (
        <div className="text-faint">Filled from attachments: {report.fields_from_documents.join(", ")}</div>
      )}
    </div>
  );
}

const REASON_TEXT: Record<string, string> = {
  needs_translation: "English title/summary need the AI translation step",
  cpv_needs_classification: "No CPV at source - a broad default was written",
  cpv_category_unmapped: "Source category has no CPV mapping - a broad default was written",
  schema_violation: "Fails the DGMarket JSON schema",
  llm_unavailable: "The AI step could not run (all configured models failed or none is available)",
  ai_value_without_evidence: "AI value rejected: not supported by the notice text",
  demo_mode_no_real_ai: "Demo mode - no real AI ran",
  unknown_source: "No rule set for this source",
  extractor_error: "The rules engine hit an error on this page",
  nit_pdf_unavailable: "The NIT PDF attachment could not be read",
  attachment_blocked: "A critical attachment is behind a CAPTCHA / bot check / firewall - see the manual queue",
  attachment_archived: "A critical attachment is in archive storage - restore it, then re-run",
  attachment_download_failed: "A critical attachment could not be downloaded",
  attachment_missing: "This source normally provides a document that the scraper did not attach",
  ocr_low_confidence: "A scanned attachment was read with low OCR confidence - check the values",
  deadline_changed_by_corrigendum: "A corrigendum states a different submission deadline",
  translation_not_english: "The translation is not in English",
  translation_numbers_changed: "The translation lost or changed numbers from the original",
  translation_incomplete: "The translation is much shorter than the original",
  translation_missing: "The English field is a copy of the original text",
  documents_step_error: "The attachment step failed",
};

export function StatusBadge({ status }: { status: "valid" | "review" }) {
  return status === "valid" ? (
    <span className="inline-flex items-center gap-1 rounded-md bg-valid/15 px-2 py-0.5 text-xs font-semibold text-valid">
      <Check size={12} strokeWidth={3} /> Valid
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 rounded-md bg-review/15 px-2 py-0.5 text-xs font-semibold text-review">
      <AlertTriangle size={12} strokeWidth={2.5} /> Needs review
    </span>
  );
}

function dedupe(reasons: ReviewReason[]): ReviewReason[] {
  const seen = new Set<string>();
  return reasons.filter((r) => {
    const key = `${r.path || r.field}|${r.reason}|${r.reason === "schema_violation" ? r.detail : ""}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function preview(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "string") return value.length > 140 ? `${value.slice(0, 140)}…` : value;
  const text = JSON.stringify(value);
  return text.length > 140 ? `${text.slice(0, 140)}…` : text;
}

export default function ResultCard({ result }: { result: ResultView }) {
  const reasons = useMemo(() => dedupe(result.review_reasons), [result.review_reasons]);
  const aiPaths = useMemo(() => aiPathSet(result.ai_fields), [result.ai_fields]);
  const topLevelAi = useMemo(() => new Set([...aiPaths].map((p) => p.split(".")[0])), [aiPaths]);
  const docPaths = useMemo(() => new Set(result.document_fields ?? []), [result.document_fields]);
  const documents = result.documents?.documents ?? [];
  const [tab, setTab] = useState<Tab>("json");
  const [copied, setCopied] = useState<"idle" | "done" | "error">("idle");
  const [treeVersion, setTreeVersion] = useState(0);
  const [expandAll, setExpandAll] = useState(false);
  const usage = result.usage;
  const record = result.record;

  async function copy() {
    try {
      const text = await api.downloadText(result.result_id);   // complete record (view may be shortened)
      await navigator.clipboard.writeText(text);
      setCopied("done");
    } catch {
      setCopied("error");
    }
    setTimeout(() => setCopied("idle"), 1800);
  }

  const tabs: { id: Tab; label: string; icon: React.ReactNode; hidden?: boolean }[] = [
    { id: "json", label: "JSON", icon: <FileJson size={13} /> },
    { id: "fields", label: "Fields", icon: <ListTree size={13} /> },
    { id: "review", label: `Review (${reasons.length})`, icon: <AlertTriangle size={13} />, hidden: !reasons.length },
    { id: "documents", label: `Documents (${documents.length})`, icon: <Paperclip size={13} />, hidden: !documents.length },
  ];

  return (
    <div className="mt-3 overflow-hidden rounded-xl border border-line bg-surface-2/60" data-testid="result-card">
      <div className="flex flex-wrap items-center gap-2 px-4 pt-3">
        <StatusBadge status={result.status} />
        <span className="text-sm text-muted">
          {result.field_count} fields generated
          {result.schema_valid ? " · schema-valid" : " · schema errors"}
        </span>
        <span className="ml-auto flex items-center gap-1.5 text-xs text-faint">
          <span className="rounded bg-surface-3 px-1.5 py-0.5 font-mono">{result.script_name}</span>
          <span className="rounded bg-surface-3 px-1.5 py-0.5">{MODE_LABEL[result.mode] ?? result.mode}</span>
          {result.ai_fields.length > 0 && (
            <span className="inline-flex items-center gap-1 rounded bg-violet-500/15 px-1.5 py-0.5 text-violet-300">
              <Sparkles size={11} /> {result.ai_fields.length} AI-filled
            </span>
          )}
        </span>
      </div>

      <div className="mt-2 flex items-center gap-1 border-b border-line px-3">
        {tabs
          .filter((t) => !t.hidden)
          .map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id)}
              className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-2.5 py-2 text-xs font-medium transition ${
                tab === t.id ? "border-fg text-fg" : "border-transparent text-faint hover:text-muted"
              }`}
            >
              {t.icon}
              {t.label}
            </button>
          ))}
        {tab === "json" && (
          <button
            type="button"
            className="ml-auto text-xs text-faint hover:text-muted"
            onClick={() => {
              setExpandAll((v) => !v);
              setTreeVersion((v) => v + 1);
            }}
          >
            {expandAll ? "Collapse all" : "Expand all"}
          </button>
        )}
      </div>

      <div className="max-h-[26rem] overflow-auto bg-code px-4 py-3">
        {tab === "json" && (
          <JsonViewer value={record} aiPaths={aiPaths} docPaths={docPaths} expandDepth={expandAll ? 99 : 1} version={treeVersion} />
        )}
        {tab === "fields" && (
          <table className="w-full text-left text-xs">
            <thead className="text-faint">
              <tr>
                <th className="py-1 pr-3 font-medium">Field</th>
                <th className="py-1 font-medium">Value</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(record).map(([key, value]) => (
                <tr key={key} className="border-t border-line/60 align-top">
                  <td className="whitespace-nowrap py-1.5 pr-3 font-mono text-[#9cdcfe]">
                    {key}
                    {docPaths.has(key) && (
                      <span className="ml-1.5 rounded bg-emerald-500/20 px-1 font-sans text-[10px] font-semibold text-emerald-300">
                        DOC
                      </span>
                    )}
                    {topLevelAi.has(key) && (
                      <span className="ml-1.5 rounded bg-violet-500/20 px-1 font-sans text-[10px] font-semibold text-violet-300">
                        AI
                      </span>
                    )}
                  </td>
                  <td className="break-all py-1.5 font-mono text-muted">{preview(value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {tab === "documents" && result.documents && <DocumentsTable report={result.documents} />}
        {tab === "review" && (
          <ul className="space-y-2 text-sm">
            {reasons.map((r, i) => (
              <li key={i} className="flex gap-2">
                <AlertTriangle size={14} className="mt-0.5 shrink-0 text-review" />
                <div>
                  <span className="font-mono text-xs text-[#9cdcfe]">{r.path || r.field}</span>
                  <div className="text-muted">{REASON_TEXT[r.reason] ?? r.reason.replace(/_/g, " ")}</div>
                  {r.detail && <div className="mt-0.5 text-xs text-faint">{r.detail}</div>}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>

      {result.truncated_fields.length > 0 && tab === "json" && (
        <div className="flex items-center gap-1.5 border-t border-line px-4 py-1.5 text-[11px] text-faint">
          <Info size={12} /> {result.truncated_fields.join(", ")} shortened here — Copy and Download include the full value.
        </div>
      )}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-line px-4 py-2.5 text-sm">
        <button type="button" onClick={copy} className="inline-flex items-center gap-1.5 text-muted hover:text-fg">
          {copied === "done" ? <Check size={15} /> : <Copy size={15} />}
          {copied === "done" ? "Copied" : copied === "error" ? "Copy failed" : "Copy JSON"}
        </button>
        <a
          href={resultDownloadUrl(result.result_id)}
          className="inline-flex items-center gap-1.5 text-muted hover:text-fg"
          download
        >
          <Download size={15} /> Download JSON
        </a>
        <span className="ml-auto text-xs text-faint" data-testid="usage-footer">
          {usageSummary(usage, result.mode)}
          {` · ${result.elapsed_s.toFixed(1)}s`}
          {result.attachment.status !== "not_required" && ` · attachment: ${result.attachment.status}`}
        </span>
      </div>
    </div>
  );
}
