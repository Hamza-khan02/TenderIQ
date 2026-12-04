import { AlertCircle, Bot, FileArchive, FileCode2, FileImage, FileJson, FileSpreadsheet, FileText, Info, Loader2, Paperclip } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { formatBytes } from "@/lib/format";
import type { ChatMessage, Question } from "@/lib/types";
import BatchCard from "./BatchCard";
import ResultCard from "./ResultCard";

export function AttachmentChip({ name, size, kind }: { name: string; size?: number; kind?: string }) {
  const lower = name.toLowerCase();
  const Icon = /\.jsonl?$/.test(lower) || kind === "batch" || kind === "record" ? FileJson
    : /\.html?$/.test(lower) ? FileCode2
    : /\.zip$/.test(lower) ? FileArchive
    : /\.(pdf|docx?|txt)$/.test(lower) ? FileText
    : /\.(xlsx?|csv)$/.test(lower) ? FileSpreadsheet
    : /\.(png|jpe?g|tiff?)$/.test(lower) ? FileImage
    : Paperclip;
  return (
    <span className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-line bg-surface-3/70 px-2 py-1 text-xs text-muted">
      <Icon size={13} className="shrink-0" />
      <span className="truncate">{name}</span>
      {size !== undefined && <span className="shrink-0 text-faint">{formatBytes(size)}</span>}
    </span>
  );
}

function StageIndicator({ label }: { label: string }) {
  return (
    <div className="mt-2 inline-flex items-center gap-2 text-sm text-muted" data-testid="stage-indicator">
      <Loader2 size={14} className="animate-spin" />
      {label}
    </div>
  );
}

function QuestionChips({ question, onAnswer, disabled }: { question: Question; onAnswer: (v: string) => void; disabled: boolean }) {
  const fields = question.fields ?? (question.field ? [question.field] : []);
  return (
    <div className="mt-3" data-testid="question">
      {question.options.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {question.options.map((option) => (
            <button
              key={option.value}
              type="button"
              disabled={disabled}
              onClick={() => onAnswer(option.value)}
              className="rounded-full border border-line bg-surface-3/60 px-3 py-1 text-xs text-fg transition hover:border-faint hover:bg-surface-3 disabled:opacity-50"
              title={option.value}
            >
              {option.label}
            </button>
          ))}
        </div>
      )}
      {fields.includes("notice_url") && (
        <p className="mt-2 text-xs text-faint">Paste the notice URL in the message box{question.options.length ? " (you can add the source in the same message)" : ""}.</p>
      )}
    </div>
  );
}

interface Props {
  message: ChatMessage;
  isLast: boolean;
  busy: boolean;
  onAnswer: (value: string) => void;
}

export default function Message({ message, isLast, busy, onAnswer }: Props) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end" data-testid="user-message">
        <div className="max-w-[85%] rounded-2xl rounded-br-md bg-surface-3 px-4 py-3">
          {message.content && <div className="whitespace-pre-wrap break-words text-[15px]">{message.content}</div>}
          {message.attachments.length > 0 && (
            <div className={`flex flex-wrap gap-1.5 ${message.content ? "mt-2" : ""}`}>
              {message.attachments.map((a) => (
                <AttachmentChip key={a.id} name={a.filename} size={a.size} kind={a.kind} />
              ))}
            </div>
          )}
          <div className="mt-1 text-right text-[11px] text-faint">User</div>
        </div>
      </div>
    );
  }

  const stage = message.stages?.[message.stages.length - 1];
  const waiting = message.streaming && !message.content && !message.results.length;
  return (
    <div className="rounded-2xl border border-line/70 bg-surface/80 px-4 py-3.5 sm:px-5" data-testid="assistant-message">
      <div className="mb-1.5 flex items-center gap-2 text-sm font-semibold">
        <Bot size={17} className="text-muted" /> DGMarket AI
      </div>
      {message.notices?.map((notice, i) => (
        <div key={i} className="mb-2 flex items-start gap-1.5 text-xs text-faint">
          <Info size={13} className="mt-px shrink-0" /> {notice}
        </div>
      ))}
      {message.content && (
        <div className={`md text-[15px] ${message.streaming ? "caret" : ""}`}>
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{message.content}</ReactMarkdown>
        </div>
      )}
      {waiting && <StageIndicator label={stage?.label ?? "Thinking…"} />}
      {message.streaming && message.content && stage && !message.results.length && <StageIndicator label={stage.label} />}
      {message.results.map((result) => (
        <ResultCard key={result.result_id} result={result} />
      ))}
      {message.batches.map((batch) => (
        <BatchCard key={batch.id} batch={batch} />
      ))}
      {message.question && isLast && <QuestionChips question={message.question} onAnswer={onAnswer} disabled={busy} />}
      {message.error && (
        <div className="mt-2 flex items-start gap-1.5 rounded-lg bg-danger/10 px-3 py-2 text-sm text-red-300">
          <AlertCircle size={15} className="mt-0.5 shrink-0" /> {message.error}
        </div>
      )}
      {message.stopped && <div className="mt-2 text-xs text-faint">Stopped. Processing may still finish in the background — reopen the chat to see it.</div>}
    </div>
  );
}
