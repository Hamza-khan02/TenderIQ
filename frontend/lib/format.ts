import type { ChatSummary } from "./types";

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function formatTokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
}

export function formatCost(usd: number): string {
  if (!usd) return "$0.00";
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export type ChatGroup = { label: string; chats: ChatSummary[] };

/** Sidebar grouping: Today / Yesterday / Previous 7 days / Previous 30 days / Older. */
export function groupChats(chats: ChatSummary[], now?: Date): ChatGroup[] {
  // the clock is read only when there is something to group (never during the static prerender)
  if (!chats.length) return [];
  const ref = now ?? new Date();
  const startOfToday = new Date(ref.getFullYear(), ref.getMonth(), ref.getDate()).getTime();
  const day = 86_400_000;
  const buckets: [string, (t: number) => boolean][] = [
    ["Today", (t) => t >= startOfToday],
    ["Yesterday", (t) => t >= startOfToday - day],
    ["Previous 7 days", (t) => t >= startOfToday - 7 * day],
    ["Previous 30 days", (t) => t >= startOfToday - 30 * day],
    ["Older", () => true],
  ];
  const groups: ChatGroup[] = buckets.map(([label]) => ({ label, chats: [] }));
  for (const chat of chats) {
    const t = new Date(chat.updated_at).getTime();
    const index = buckets.findIndex(([, test]) => test(t));
    groups[index].chats.push(chat);
  }
  return groups.filter((g) => g.chats.length);
}

const PASTE_MIN = 2000;

function isJson(text: string): boolean {
  try {
    JSON.parse(text);
    return true;
  } catch {
    return false;
  }
}

/** Long pasted HTML / JSON is shown as a chip instead of a wall of text. */
export function describePaste(text: string): { instruction: string; pasted: string | null; kind: string } {
  const trimmed = text.trim();
  if (trimmed.length < PASTE_MIN) return { instruction: text, pasted: null, kind: "" };
  if (/^[[{]/.test(trimmed)) return { instruction: "", pasted: trimmed, kind: "JSON" };
  // instruction followed by scraper JSON (before the HTML check: notice_text inside JSON holds tags)
  const brace = trimmed.search(/[[{]\s*["{]/);
  if (brace !== -1 && brace <= 600 && isJson(trimmed.slice(brace))) {
    return { instruction: trimmed.slice(0, brace).trim(), pasted: trimmed.slice(brace), kind: "JSON" };
  }
  const tag = trimmed.search(/<[a-zA-Z!]/);
  if (tag !== -1) {
    return { instruction: trimmed.slice(0, tag).trim().slice(0, 600), pasted: trimmed.slice(tag), kind: "HTML" };
  }
  const [first, ...rest] = trimmed.split("\n");
  if (first.length <= 200 && /\b(extract|process|generate|convert|json|fields?|parse|fill)\b/i.test(first)) {
    return { instruction: first, pasted: rest.join("\n"), kind: "text" };
  }
  return { instruction: "", pasted: trimmed, kind: "text" };
}

/** Engine AI-field names -> JSON paths used by the viewer ("lot_details[0].x" -> "lot_details.0.x"). */
export function aiPathSet(aiFields: string[]): Set<string> {
  const paths = new Set<string>();
  for (const field of aiFields) {
    const normalised = field.replace(/\[(\d+)\]/g, ".$1");
    if (normalised.startsWith("customer_details.") && !/^customer_details\.\d+\./.test(normalised)) {
      paths.add(normalised.replace(/^customer_details\./, "customer_details.0."));
    } else {
      paths.add(normalised);
    }
  }
  return paths;
}

export const AI_MODES = new Set(["claude", "litellm"]);

/** "Claude: 2 calls · 12.0k in / 800 out · $0.06" or "gemini/gemini-2.5-flash: 1 call (1 failed) · … · cost unknown". */
export function usageSummary(usage: {
  calls: number;
  cached_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  cost_estimated?: boolean;
  failed_calls?: number;
  models?: string[];
}, mode: string): string {
  if (!usage.calls && !usage.cached_calls && !usage.failed_calls) return "No AI cost";
  const who = mode === "claude" ? "Claude" : usage.models?.length ? usage.models.join(" → ") : "AI";
  const calls = `${usage.calls} call${usage.calls === 1 ? "" : "s"}`;
  const extra = [
    usage.cached_calls ? `+${usage.cached_calls} cached` : "",
    usage.failed_calls ? `${usage.failed_calls} failed` : "",
  ].filter(Boolean).join(", ");
  const cost = usage.cost_estimated === false ? `≥ ${formatCost(usage.cost_usd)} (some prices unknown)` : formatCost(usage.cost_usd);
  return `${who}: ${calls}${extra ? ` (${extra})` : ""} · ${formatTokens(usage.input_tokens)} in / ${formatTokens(usage.output_tokens)} out · ${cost}`;
}

export const MODE_LABEL: Record<string, string> = {
  claude: "Claude",
  litellm: "LiteLLM",
  rules: "Rules-only",
  mock: "Demo (mock AI)",
  fallback: "Built-in assistant",
};

/** Upload check shared by the composer: type and size. Returns an error message or null. */
export const UPLOAD_EXTENSIONS = [
  ".html", ".htm", ".txt", ".xml", ".json", ".jsonl", ".pdf", ".docx", ".xlsx", ".xls", ".zip",
  ".png", ".jpg", ".jpeg", ".tif", ".tiff",
];

export function acceptFile(file: File, maxMb: number): string | null {
  const name = file.name.toLowerCase();
  const dot = name.lastIndexOf(".");
  const ext = dot > 0 ? name.slice(dot) : "";       // files without an extension are sniffed by the server
  if (ext && !UPLOAD_EXTENSIONS.includes(ext)) {
    return `${file.name}: upload HTML, text, JSON, PDF, Word/Excel, an image or a ZIP archive`;
  }
  if (file.size > maxMb * 1024 * 1024) return `${file.name} is larger than ${maxMb} MB`;
  return null;
}

/** The backend's default title is "New chat"; in the list it must not look like the New chat button. */
export function displayTitle(title: string): string {
  return !title || title === "New chat" ? "Untitled chat" : title;
}
