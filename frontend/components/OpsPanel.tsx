import { ArrowLeft, Check, Download, ExternalLink, Loader2, RefreshCw, ShieldAlert, X } from "lucide-react";
import { Link } from "@/lib/router";
import { useEffect, useState } from "react";

import { api, coverageCsvUrl } from "@/lib/api";
import type { CoverageReport, ManualTask, SourceHealth } from "@/lib/types";

const VERDICT_STYLE: Record<string, string> = {
  ok: "bg-valid/15 text-valid",
  captcha: "bg-danger/15 text-red-300",
  bot_challenge: "bg-danger/15 text-red-300",
  waf_blocked: "bg-danger/15 text-red-300",
  geo_blocked: "bg-review/15 text-review",
  rate_limited: "bg-review/15 text-review",
  timeout: "bg-review/15 text-review",
  unreachable: "bg-review/15 text-review",
  server_error: "bg-review/15 text-review",
};
const VERDICT_ADVICE: Record<string, string> = {
  captcha: "Use the official feed if there is one; otherwise collect manually (manual queue).",
  bot_challenge: "Automated page access is challenged: use the official feed or manual collection.",
  waf_blocked: "Refused by the portal's firewall: official feed, agreed access, or manual collection.",
  geo_blocked: "Route this host through your in-country proxy (DG_SOURCE_PROXIES).",
  timeout: "Slow or geo-restricted: retry later, lower BATCH_WORKERS, or use an in-country proxy.",
  rate_limited: "Too many requests: lower BATCH_WORKERS.",
};

function Card({ title, subtitle, action, children }: { title: string; subtitle?: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-line bg-surface/80 p-4 sm:p-5">
      <div className="mb-3 flex flex-wrap items-start gap-2">
        <div>
          <h2 className="text-base font-semibold">{title}</h2>
          {subtitle && <p className="mt-0.5 text-xs text-faint">{subtitle}</p>}
        </div>
        <div className="ml-auto">{action}</div>
      </div>
      {children}
    </section>
  );
}

function Stat({ label, value, tone }: { label: string; value: string | number; tone?: string }) {
  return (
    <div className="rounded-lg border border-line bg-surface-2/60 px-3 py-2">
      <div className="text-[11px] uppercase tracking-wide text-faint">{label}</div>
      <div className={`mt-0.5 text-lg font-semibold ${tone ?? ""}`}>{value}</div>
    </div>
  );
}

function SourceHealthCard() {
  const [rows, setRows] = useState<SourceHealth[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setRows(await api.sourcesHealth());
    } catch (err) {
      setError(err instanceof Error ? err.message : "check failed");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card
      title="Source health"
      subtitle="Can each portal and official feed be reached from this server, and is it blocking automated access? Diagnosis only - nothing is bypassed."
      action={
        <button type="button" onClick={run} disabled={busy} className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-sm hover:bg-surface-2 disabled:opacity-50">
          {busy ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Check sources
        </button>
      }
    >
      {error && <p className="text-sm text-red-300">{error}</p>}
      {!rows && !busy && <p className="text-sm text-faint">Run a check to see the current status.</p>}
      {rows && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm" data-testid="health-table">
            <thead className="text-xs text-faint">
              <tr>
                <th className="py-1.5 pr-3 font-medium">Source</th>
                <th className="py-1.5 pr-3 font-medium">HTTP</th>
                <th className="py-1.5 pr-3 font-medium">Verdict</th>
                <th className="py-1.5 pr-3 font-medium">Latency</th>
                <th className="py-1.5 font-medium">What to do</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.url} className="border-t border-line/60 align-top">
                  <td className="py-2 pr-3">
                    {r.name}
                    {r.via_proxy && <span className="ml-1 text-[11px] text-sky-300">via proxy</span>}
                    {r.captcha_per_client_sheet && <span className="ml-1 text-[11px] text-amber-300">CAPTCHA per client sheet</span>}
                  </td>
                  <td className="py-2 pr-3 text-muted">{r.status_code ?? "-"}</td>
                  <td className="py-2 pr-3">
                    <span className={`rounded px-1.5 py-0.5 text-xs font-semibold ${VERDICT_STYLE[r.verdict] ?? "bg-surface-3 text-muted"}`} title={r.detail}>
                      {r.verdict.replace(/_/g, " ")}
                    </span>
                  </td>
                  <td className="py-2 pr-3 text-muted">{r.latency_ms != null ? `${r.latency_ms} ms` : "-"}</td>
                  <td className="py-2 text-xs text-faint">{VERDICT_ADVICE[r.verdict] ?? r.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function yesterday(): string {
  const d = new Date();
  d.setDate(d.getDate() - 1);
  return d.toISOString().slice(0, 10);
}

function CoverageCard({ onQueued }: { onQueued: () => void }) {
  const [family, setFamily] = useState("gb_findtenserv");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [kinds, setKinds] = useState<string[]>(["spn", "ca", "amd"]);
  const [file, setFile] = useState<File | null>(null);
  const [queue, setQueue] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<CoverageReport | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    const day = yesterday();                 // empty dates mean "yesterday" (clock read at click time)
    const dateFrom = from || day;
    const dateTo = to || dateFrom;
    setFrom(dateFrom);
    setTo(dateTo);
    try {
      const upload = file ? await api.upload(file) : null;
      const result = await api.coverage({ family, date_from: dateFrom, date_to: dateTo, upload_id: upload?.id, kinds, queue_missing: queue });
      setReport(result);
      if (result.queued_tasks) onQueued();
    } catch (err) {
      setError(err instanceof Error ? err.message : "coverage check failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title="Coverage check"
      subtitle="Compare a scraper file with the official open-data feed to list exactly which tenders were missed, with their official URLs."
    >
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="text-xs text-faint">
          Source
          <select value={family} onChange={(e) => setFamily(e.target.value)} className="mt-1 w-full rounded-lg border border-line bg-surface-2 px-2 py-1.5 text-sm text-fg">
            <option value="gb_findtenserv">Find a Tender (UK) — OCDS API</option>
            <option value="eu_tedeuropa">TED (EU) — Search API</option>
          </select>
        </label>
        <label className="text-xs text-faint">
          Published from (empty = yesterday)
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} className="mt-1 w-full rounded-lg border border-line bg-surface-2 px-2 py-1.5 text-sm text-fg" />
        </label>
        <label className="text-xs text-faint">
          Published to
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} className="mt-1 w-full rounded-lg border border-line bg-surface-2 px-2 py-1.5 text-sm text-fg" />
        </label>
        <label className="text-xs text-faint">
          Scraper JSON (optional)
          <input type="file" accept=".json" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="mt-1 block w-full text-xs text-muted file:mr-2 file:rounded-md file:border-0 file:bg-surface-3 file:px-2 file:py-1 file:text-fg" />
        </label>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-4 text-sm">
        {["spn", "ca", "amd"].map((k) => (
          <label key={k} className="inline-flex items-center gap-1.5 text-muted">
            <input type="checkbox" checked={kinds.includes(k)} onChange={(e) => setKinds((list) => (e.target.checked ? [...list, k] : list.filter((x) => x !== k)))} />
            {k === "spn" ? "tender notices" : k === "ca" ? "awards" : "amendments"}
          </label>
        ))}
        <label className="inline-flex items-center gap-1.5 text-muted">
          <input type="checkbox" checked={queue} onChange={(e) => setQueue(e.target.checked)} /> add missing to manual queue
        </label>
        <button type="button" onClick={run} disabled={busy || !kinds.length} className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-fg px-3 py-1.5 text-sm font-medium text-bg hover:opacity-90 disabled:opacity-40">
          {busy && <Loader2 size={14} className="animate-spin" />} Run check
        </button>
      </div>
      {error && <p className="mt-3 text-sm text-red-300">{error}</p>}
      {report && (
        <div className="mt-4" data-testid="coverage-report">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
            <Stat label="Official" value={report.official_in_scope} />
            <Stat label="Scraped" value={report.scraped ?? "—"} />
            <Stat label="Matched" value={report.matched} />
            <Stat label="Missing" value={report.scraped == null ? "—" : report.missing_count} tone={report.missing_count ? "text-review" : "text-valid"} />
            <Stat label="Coverage" value={report.coverage == null ? "—" : `${(report.coverage * 100).toFixed(1)}%`} />
          </div>
          <p className="mt-2 text-xs text-faint">
            Official feed {report.date_from} → {report.date_to}: {report.official_total} notices (
            {Object.entries(report.official_by_kind).map(([k, n]) => `${k} ${n}`).join(", ")}).
            {report.queued_tasks > 0 && ` ${report.queued_tasks} added to the manual queue.`}
          </p>
          {report.scraped != null && report.missing_count > 0 && (
            <>
              <div className="mt-3 max-h-80 overflow-auto rounded-lg border border-line">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-surface-2 text-faint">
                    <tr>
                      <th className="px-2 py-1.5 font-medium">Notice</th>
                      <th className="px-2 py-1.5 font-medium">Type</th>
                      <th className="px-2 py-1.5 font-medium">Published</th>
                      <th className="px-2 py-1.5 font-medium">Title / buyer</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.missing_sample.map((n) => (
                      <tr key={n.id} className="border-t border-line/60 align-top">
                        <td className="px-2 py-1.5">
                          <a href={n.url} target="_blank" rel="noreferrer" className="font-mono text-[#9cdcfe] hover:underline">{n.id}</a>
                        </td>
                        <td className="px-2 py-1.5 text-muted">{n.kind} <span className="text-faint">({n.notice_type})</span></td>
                        <td className="px-2 py-1.5 text-muted">{n.published}</td>
                        <td className="px-2 py-1.5 text-muted">{n.title}<div className="text-faint">{n.buyer}</div></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <a href={coverageCsvUrl(report.id)} className="mt-2 inline-flex items-center gap-1.5 text-sm text-muted hover:text-fg" download>
                <Download size={14} /> Download all {report.missing_count} missing notices (CSV)
              </a>
            </>
          )}
        </div>
      )}
    </Card>
  );
}

const TASK_LABEL: Record<string, string> = {
  captcha: "CAPTCHA", bot_challenge: "Bot check", waf_blocked: "Firewall", geo_blocked: "Geo-blocked", rate_limited: "Rate limited",
  archived: "Archived file", missing_attachment: "Missing attachment", download_failed: "Download failed", missing_tender: "Missed tender",
};

function ManualQueueCard({ refreshKey }: { refreshKey: number }) {
  const [status, setStatus] = useState("open");
  const [tasks, setTasks] = useState<ManualTask[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let cancelled = false;
    api
      .manualQueue(status)
      .then((list) => {
        if (!cancelled) {
          setTasks(list);
          setError(null);
        }
      })
      .catch((err) => !cancelled && setError(err instanceof Error ? err.message : "could not load the queue"));
    return () => {
      cancelled = true;
    };
  }, [status, refreshKey, version]);
  const update = async (task: ManualTask, next: string) => {
    const note = next === "resolved" ? window.prompt("Note (optional)", "") ?? "" : "";
    await api.updateTask(task.id, next, note);
    setVersion((v) => v + 1);
  };
  return (
    <Card
      title="Manual queue"
      subtitle="Work that needs a person: blocked or archived attachments, missing documents, missed tenders. Open the URL in your browser, save the page or file, and paste/upload it in the chat."
      action={
        <div className="flex gap-1 text-xs">
          {["open", "resolved", "dismissed", "all"].map((s) => (
            <button key={s} type="button" onClick={() => setStatus(s)} className={`rounded-md px-2 py-1 ${status === s ? "bg-surface-3 text-fg" : "text-faint hover:text-muted"}`}>
              {s}
            </button>
          ))}
        </div>
      }
    >
      {error && <p className="text-sm text-red-300">{error}</p>}
      {tasks && !tasks.length && <p className="text-sm text-faint">Nothing here.</p>}
      <ul className="space-y-2" data-testid="manual-queue">
        {tasks?.map((t) => (
          <li key={t.id} className="rounded-lg border border-line bg-surface-2/50 px-3 py-2.5 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1 rounded bg-review/15 px-1.5 py-0.5 text-xs font-semibold text-review">
                <ShieldAlert size={12} /> {TASK_LABEL[t.kind] ?? t.kind}
              </span>
              <span className="font-mono text-xs text-faint">{t.source}</span>
              <span className="truncate font-medium">{t.title || t.url}</span>
              <span className="ml-auto text-xs text-faint">{new Date(t.created_at).toLocaleString()}</span>
            </div>
            {t.detail && <p className="mt-1 text-xs text-muted">{t.detail}</p>}
            {t.hint && <p className="mt-0.5 text-xs text-faint">→ {t.hint}</p>}
            <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
              {t.url && (
                <a href={t.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-[#9cdcfe] hover:underline">
                  <ExternalLink size={12} /> Open source
                </a>
              )}
              {t.status === "open" ? (
                <>
                  <button type="button" onClick={() => update(t, "resolved")} className="inline-flex items-center gap-1 text-valid hover:underline">
                    <Check size={12} /> Resolved
                  </button>
                  <button type="button" onClick={() => update(t, "dismissed")} className="inline-flex items-center gap-1 text-faint hover:text-muted">
                    <X size={12} /> Dismiss
                  </button>
                </>
              ) : (
                <span className="text-faint">{t.status}{t.note ? ` — ${t.note}` : ""}</span>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export default function OpsPanel() {
  const [queueVersion, setQueueVersion] = useState(0);
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-5xl space-y-4 px-4 py-6">
        <div className="flex items-center gap-3">
          <Link href="/" className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-sm text-muted hover:bg-surface hover:text-fg">
            <ArrowLeft size={16} /> Chat
          </Link>
          <div>
            <h1 className="text-xl font-semibold tracking-tight">Operations</h1>
            <p className="text-xs text-muted">Source health · coverage against official feeds · manual queue</p>
          </div>
        </div>
        <SourceHealthCard />
        <CoverageCard onQueued={() => setQueueVersion((v) => v + 1)} />
        <ManualQueueCard refreshKey={queueVersion} />
      </div>
    </div>
  );
}
