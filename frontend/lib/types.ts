// Types mirroring the FastAPI backend payloads (backend/app/api/routes.py, services.py).

export type AiMode = "claude" | "litellm" | "rules" | "mock" | "fallback";

export interface LlmModelStatus {
  model: string;
  role: "primary" | "fallback" | "chat";
  provider: string | null;
  ready: boolean;
  reason: string;
}

export interface Health {
  status: string;
  ai_mode: AiMode;
  ai_mode_reason: string;
  provider?: "anthropic" | "litellm";
  model: string | null;
  fallback_models?: string[];
  llm_models?: LlmModelStatus[];
  max_upload_mb: number;
  schema_fields: number;
  script_names: string[];
  auth_required: boolean;
}

export interface ChatSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ReviewReason {
  field: string;
  reason: string;
  severity?: string;
  detail?: string;
  path?: string;
}

export interface UsageInfo {
  calls: number;
  cached_calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  cost_estimated?: boolean;
  failed_calls?: number;
  models?: string[];
}

export interface ResultView {
  result_id: string;
  status: "valid" | "review";
  schema_valid: boolean;
  schema_errors: ReviewReason[];
  field_count: number;
  schema_field_count: number;
  record: Record<string, unknown>;
  review_reasons: ReviewReason[];
  notes: ReviewReason[];
  ai_fields: string[];
  attachment: { status: string; detail: string };
  usage: UsageInfo;
  mode: AiMode;
  script_name: string;
  notice_url: string;
  elapsed_s: number;
  truncated_fields: string[];
  documents?: DocumentReport | null;
  document_fields?: string[];
  timings?: Record<string, number>;
}

export interface DocumentResult {
  url: string;
  name: string;
  kind: string;
  origin: string;
  critical: boolean;
  status: "ok" | "skipped" | "failed" | "blocked" | "archived" | "unsupported" | "engine" | "pending";
  detail: string;
  block_kind: string;
  pages: number;
  ocr_pages: number;
  chars: number;
  method: string;
  ocr_confidence: number | null;
  seconds: number;
}

export interface DocumentReport {
  documents: DocumentResult[];
  text_chars: number;
  fields_from_documents: string[];
  expected_missing: string[];
  seconds: number;
}

export interface SourceHealth {
  family: string;
  name: string;
  url: string;
  via_proxy: boolean;
  status_code: number | null;
  verdict: string;
  detail: string;
  latency_ms: number | null;
  captcha_per_client_sheet: boolean | null;
}

export interface OfficialNotice {
  source: string;
  id: string;
  url: string;
  kind: string;
  notice_type: string;
  published: string;
  title: string;
  buyer: string;
  country: string;
}

export interface CoverageReport {
  id: string;
  family: string;
  date_from: string;
  date_to: string;
  kinds: string[];
  official_total: number;
  official_in_scope: number;
  official_by_kind: Record<string, number>;
  scraped: number | null;
  matched: number;
  missing_count: number;
  coverage: number | null;
  missing_by_kind: Record<string, number>;
  missing_sample: OfficialNotice[];
  extra_not_in_feed: string[];
  queued_tasks: number;
}

export interface ManualTask {
  id: string;
  kind: string;
  source: string;
  url: string;
  title: string;
  detail: string;
  hint: string;
  result_id: string | null;
  status: "open" | "resolved" | "dismissed";
  note: string;
  created_at: string;
}

export interface BatchView {
  id: string;
  status: "queued" | "running" | "done" | "failed" | "stopped";
  total: number;
  done: number;
  valid: number;
  review: number;
  failed: number;
  skipped: number;
  duplicates: number;
  cost_usd: number;
  error: string;
  download_ready: boolean;
  top_review_reasons?: [string, number][];
  performance?: {
    seconds: number;
    records_per_minute: number | null;
    workers: number;
    stage_seconds: Record<string, number>;
    attachments: Record<string, number>;
  };
  manual_queue_tasks?: number;
}

export interface QuestionOption {
  value: string;
  label: string;
}

export interface Question {
  fields?: string[];
  field?: string;
  upload_id: string;
  text: string;
  options: QuestionOption[];
}

export interface AttachmentInfo {
  id: string;
  filename: string;
  size: number;
  kind: string;
  summary?: Record<string, unknown>;
}

export interface Stage {
  stage: string;
  label: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  created_at?: string;
  attachments: AttachmentInfo[];
  results: ResultView[];
  batches: BatchView[];
  question: Question | null;
  mode?: AiMode | null;
  // client-only state while streaming
  streaming?: boolean;
  stages?: Stage[];
  notices?: string[];
  error?: string;
  stopped?: boolean;
}

export interface ChatDetail extends ChatSummary {
  messages: ChatMessage[];
  /** a message of this chat is still being processed on the server */
  busy?: boolean;
}

export interface UploadResponse {
  id: string;
  filename: string;
  size: number;
  kind: string;
  summary: {
    kind: string;
    records: number;
    script_name: string | null;
    notice_url: string | null;
    missing: string[];
    assumptions: string[];
  };
}

export interface UsageTotals {
  extractions: { records: number; cost_usd: number; input_tokens: number; output_tokens: number };
  chat: { calls: number; cost_usd: number; input_tokens: number; output_tokens: number };
  total_cost_usd: number;
}

export type ServerEvent =
  | { event: "token"; data: { text: string } }
  | { event: "stage"; data: Stage }
  | { event: "notice"; data: { message: string } }
  | { event: "tool"; data: { name: string } }
  | { event: "result"; data: { result: ResultView } }
  | { event: "batch"; data: { batch: BatchView } }
  | { event: "batch_notice"; data: { message: string } }
  | { event: "batch_error"; data: { message: string } }
  | { event: "question"; data: { question: Question } }
  | { event: "user_message"; data: { id: string; attachments: string[] } }
  | { event: "assistant_message"; data: { id: string; title: string } }
  | { event: "error"; data: { message: string } }
  | { event: "done"; data: Record<string, never> };
