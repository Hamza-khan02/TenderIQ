import { ArrowUp, Paperclip, Square, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { UPLOAD_EXTENSIONS, acceptFile, describePaste, formatBytes } from "@/lib/format";
import { AttachmentChip } from "./Message";

const ACCEPT = UPLOAD_EXTENSIONS.join(",");


interface Props {
  busy: boolean;
  maxUploadMb: number;
  onSend: (text: string, files: File[]) => void;
  onStop: () => void;
  autoFocus?: boolean;
}

export default function Composer({ busy, maxUploadMb, onSend, onStop, autoFocus }: Props) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const paste = describePaste(text);

  useEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [text]);

  function addFiles(list: FileList | File[]) {
    const accepted: File[] = [];
    for (const file of Array.from(list)) {
      const problem = acceptFile(file, maxUploadMb);
      if (problem) setError(problem);
      else accepted.push(file);
    }
    if (accepted.length) {
      setFiles((current) => [...current, ...accepted].slice(0, 10));
      setError(null);
    }
  }

  function submit() {
    if (busy || (!text.trim() && !files.length)) return;
    onSend(text, files);
    setText("");
    setFiles([]);
    setError(null);
  }

  return (
    <div
      className={`rounded-2xl border bg-surface px-3 pb-2 pt-2.5 shadow-lg shadow-black/20 transition ${
        dragging ? "border-accent" : "border-line focus-within:border-faint"
      }`}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
      }}
      data-testid="composer"
    >
      {(files.length > 0 || paste.pasted) && (
        <div className="mb-2 flex flex-wrap gap-1.5">
          {files.map((file, i) => (
            <span key={`${file.name}-${i}`} className="inline-flex items-center gap-1">
              <AttachmentChip name={file.name} size={file.size} />
              <button
                type="button"
                aria-label={`Remove ${file.name}`}
                onClick={() => setFiles((f) => f.filter((_, j) => j !== i))}
                className="text-faint hover:text-fg"
              >
                <X size={13} />
              </button>
            </span>
          ))}
          {paste.pasted && (
            <span className="text-xs text-faint" data-testid="paste-hint">
              Pasted {paste.kind} detected ({formatBytes(paste.pasted.length)}) — it will be sent as a notice.
            </span>
          )}
        </div>
      )}
      <textarea
        ref={area}
        value={text}
        autoFocus={autoFocus}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          }
        }}
        onPaste={(e) => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            addFiles(e.clipboardData.files);
          }
        }}
        rows={1}
        placeholder="Paste HTML, scraper JSON or tender data…"
        className="max-h-[220px] w-full resize-none bg-transparent px-1.5 py-1 text-[15px] text-fg outline-none placeholder:text-faint"
        aria-label="Message"
      />
      <div className="mt-1 flex items-center gap-2">
        {error && <span className="truncate text-xs text-red-300">{error}</span>}
        <input
          ref={picker}
          type="file"
          accept={ACCEPT}
          multiple
          hidden
          data-testid="file-input"
          onChange={(e) => {
            if (e.target.files) addFiles(e.target.files);
            e.target.value = "";
          }}
        />
        <button
          type="button"
          onClick={() => picker.current?.click()}
          className="ml-auto rounded-lg p-1.5 text-muted transition hover:bg-surface-3 hover:text-fg"
          aria-label="Attach a file"
          title="Attach HTML, JSON, PDF, Word/Excel, image or ZIP"
        >
          <Paperclip size={18} />
        </button>
        {busy ? (
          <button
            type="button"
            onClick={onStop}
            className="rounded-full bg-fg p-1.5 text-bg transition hover:opacity-90"
            aria-label="Stop"
          >
            <Square size={16} fill="currentColor" />
          </button>
        ) : (
          <button
            type="button"
            onClick={submit}
            disabled={!text.trim() && !files.length}
            className="rounded-full bg-fg p-1.5 text-bg transition hover:opacity-90 disabled:opacity-30"
            aria-label="Send"
          >
            <ArrowUp size={18} strokeWidth={2.5} />
          </button>
        )}
      </div>
    </div>
  );
}
