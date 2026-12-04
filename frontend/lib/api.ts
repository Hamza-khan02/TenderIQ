import type {
  ChatDetail, ChatSummary, CoverageReport, Health, ManualTask, ResultView, SourceHealth, UploadResponse, UsageTotals,
} from "./types";

// All calls go to /api/* on this Next.js server, which proxies them to the FastAPI backend
// (app/api/[...path]/route.ts). The backend URL and access token never reach the browser.

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, init);
  if (!response.ok) throw new ApiError(response.status, await errorMessage(response));
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function errorMessage(response: Response): Promise<string> {
  try {
    const body = await response.json();
    if (typeof body?.detail === "string") return body.detail;
    if (Array.isArray(body?.detail)) return body.detail.map((d: { msg?: string }) => d.msg).join("; ");
    if (typeof body?.error === "string") return body.error;
  } catch {
    /* not JSON */
  }
  return `Request failed (${response.status})`;
}

const json = (body: unknown): RequestInit => ({
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  health: () => request<Health>("/health"),
  listChats: () => request<ChatSummary[]>("/chats"),
  createChat: () => request<ChatSummary>("/chats", { method: "POST", ...json({}) }),
  getChat: (id: string) => request<ChatDetail>(`/chats/${id}`),
  renameChat: (id: string, title: string) => request<ChatSummary>(`/chats/${id}`, { method: "PATCH", ...json({ title }) }),
  deleteChat: (id: string) => request<void>(`/chats/${id}`, { method: "DELETE" }),
  getResult: (id: string) => request<ResultView>(`/results/${id}`),
  usage: (chatId?: string) => request<UsageTotals>(`/usage${chatId ? `?chat_id=${chatId}` : ""}`),

  upload: (file: File, chatId?: string): Promise<UploadResponse> => {
    const form = new FormData();
    form.append("file", file);
    if (chatId) form.append("chat_id", chatId);
    return request<UploadResponse>("/uploads", { method: "POST", body: form });
  },

  sourcesHealth: () => request<SourceHealth[]>("/sources/health"),
  coverage: (body: { family: string; date_from: string; date_to: string; upload_id?: string; kinds?: string[]; queue_missing?: boolean }) =>
    request<CoverageReport>("/coverage", { method: "POST", ...json(body) }),
  manualQueue: (status = "open") => request<ManualTask[]>(`/manual-queue?status=${status}`),
  updateTask: (id: string, status: string, note = "") =>
    request<ManualTask>(`/manual-queue/${id}`, { method: "PATCH", ...json({ status, note }) }),

  /** Full engine output (complete notice_text, `_review` block for review records). */
  downloadText: async (resultId: string): Promise<string> => {
    const response = await fetch(`/api/results/${resultId}/download`);
    if (!response.ok) throw new ApiError(response.status, await errorMessage(response));
    return response.text();
  },

  sendMessage: (chatId: string, text: string, uploadIds: string[], signal?: AbortSignal) =>
    fetch(`/api/chats/${chatId}/messages`, {
      method: "POST",
      signal,
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ text, upload_ids: uploadIds }),
    }),
};

export const resultDownloadUrl = (id: string) => `/api/results/${id}/download`;
export const batchDownloadUrl = (id: string) => `/api/batches/${id}/download`;
export const coverageCsvUrl = (id: string) => `/api/coverage/${id}/missing.csv`;
