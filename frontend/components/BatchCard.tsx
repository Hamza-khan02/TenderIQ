import { Download, Layers } from "lucide-react";

import { batchDownloadUrl } from "@/lib/api";
import { formatCost } from "@/lib/format";
import type { BatchView } from "@/lib/types";

export default function BatchCard({ batch }: { batch: BatchView }) {
  const percent = batch.total ? Math.round((batch.done / batch.total) * 100) : 0;
  const running = batch.status === "running" || batch.status === "queued";
  return (
    <div className="mt-3 rounded-xl border border-line bg-surface-2/60 p-4" data-testid="batch-card">
      <div className="flex items-center gap-2 text-sm">
        <Layers size={16} className="text-muted" />
        <span className="font-medium">Batch</span>
        <span className="text-muted">
          {batch.done}/{batch.total} records
          {batch.duplicates ? ` · ${batch.duplicates} duplicates removed` : ""}
        </span>
        <span
          className={`ml-auto rounded-md px-2 py-0.5 text-xs font-semibold ${
            running ? "bg-sky-500/15 text-sky-300" : batch.status === "done" ? "bg-valid/15 text-valid" : "bg-review/15 text-review"
          }`}
        >
          {batch.status}
        </span>
      </div>
      <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-surface-3">
        <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${percent}%` }} />
      </div>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <span>
          <b className="text-valid">{batch.valid}</b> valid
        </span>
        <span>
          <b className="text-review">{batch.review}</b> review
        </span>
        {batch.failed > 0 && (
          <span>
            <b className="text-danger">{batch.failed}</b> failed
          </span>
        )}
        {batch.skipped > 0 && <span>{batch.skipped} skipped (cost cap)</span>}
        <span>cost {formatCost(batch.cost_usd)}</span>
      </div>
      {batch.performance && (
        <div className="mt-2 text-xs text-faint" data-testid="batch-performance">
          {batch.performance.seconds}s · {batch.performance.records_per_minute ?? "-"} records/min · {batch.performance.workers} workers
          {Object.keys(batch.performance.attachments).length > 0 &&
            ` · attachments: ${Object.entries(batch.performance.attachments).map(([s, n]) => `${n} ${s}`).join(", ")}`}
        </div>
      )}
      {!!batch.manual_queue_tasks && (
        <div className="mt-1 text-xs text-amber-200">
          {batch.manual_queue_tasks} item(s) added to the manual queue — see Operations.
        </div>
      )}
      {batch.top_review_reasons && batch.top_review_reasons.length > 0 && (
        <div className="mt-2 text-xs text-faint">
          Top review reasons: {batch.top_review_reasons.map(([reason, n]) => `${reason} ×${n}`).join(", ")}
        </div>
      )}
      {batch.error && <div className="mt-2 text-xs text-danger">{batch.error}</div>}
      {batch.download_ready && (
        <a
          href={batchDownloadUrl(batch.id)}
          download
          className="mt-3 inline-flex items-center gap-1.5 text-sm text-muted hover:text-fg"
        >
          <Download size={15} /> Download valid/review JSON (zip)
        </a>
      )}
    </div>
  );
}
