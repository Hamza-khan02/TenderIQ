import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import Composer from "@/components/Composer";
import { acceptFile } from "@/lib/format";
import ResultCard from "@/components/ResultCard";
import type { ResultView } from "@/lib/types";

const result: ResultView = {
  result_id: "abc123",
  status: "review",
  schema_valid: true,
  schema_errors: [],
  field_count: 72,
  schema_field_count: 72,
  record: {
    notice_title: "Road Construction",
    cpvs: [{ cpv_code: "45233120" }],
    customer_details: [{ org_name: "PWD", org_email: "pwd@example.org" }],
  },
  review_reasons: [
    { field: "cpvs", reason: "cpv_needs_classification", severity: "review" },
    { field: "cpvs", reason: "cpv_needs_classification", severity: "review" },
  ],
  notes: [],
  ai_fields: ["notice_title", "customer_details.org_email"],
  attachment: { status: "ok", detail: "NIT PDF" },
  usage: { calls: 2, cached_calls: 0, input_tokens: 12000, output_tokens: 800, cache_read_tokens: 0, cache_write_tokens: 0, cost_usd: 0.064 },
  mode: "claude",
  script_name: "in_ireps_spn",
  notice_url: "https://ireps.gov.in/x.pdf",
  elapsed_s: 4.2,
  truncated_fields: [],
};

describe("ResultCard", () => {
  it("shows status, field count, AI markers, usage and download link", () => {
    render(<ResultCard result={result} />);
    expect(screen.getByText("Needs review")).toBeInTheDocument();
    expect(screen.getByText(/72 fields generated/)).toBeInTheDocument();
    expect(screen.getByText("2 AI-filled")).toBeInTheDocument();
    expect(screen.getAllByTitle("Filled by the AI model").length).toBeGreaterThanOrEqual(1);   // notice_title marker
    expect(screen.getByTestId("usage-footer")).toHaveTextContent("Claude: 2 calls · 12.0k in / 800 out · $0.06");
    expect(screen.getByText("Download JSON").closest("a")).toHaveAttribute("href", "/api/results/abc123/download");
  });

  it("shows the LiteLLM models, failed fallbacks and unknown prices in the usage footer", () => {
    render(
      <ResultCard
        result={{
          ...result,
          mode: "litellm",
          usage: { ...result.usage, calls: 3, failed_calls: 1, cost_estimated: false, models: ["openrouter/google/gemini-2.5-flash"] },
        }}
      />,
    );
    const footer = screen.getByTestId("usage-footer");
    expect(footer).toHaveTextContent("openrouter/google/gemini-2.5-flash: 3 calls (1 failed)");
    expect(footer).toHaveTextContent("some prices unknown");
    expect(screen.getByText("LiteLLM")).toBeInTheDocument();
  });

  it("shows the documents tab with OCR and blocked attachments, and DOC markers", () => {
    render(
      <ResultCard
        result={{
          ...result,
          record: { ...result.record, est_amount: 1250000 },
          document_fields: ["est_amount"],
          documents: {
            documents: [
              { url: "http://x/rc.pdf", name: "RC.pdf", kind: "specification", origin: "scraper", critical: true, status: "ok",
                detail: "", block_kind: "", pages: 1, ocr_pages: 1, chars: 400, method: "ocr", ocr_confidence: 0.97, seconds: 2 },
              { url: "http://x/cctp.pdf", name: "CCTP.pdf", kind: "specification", origin: "scraper", critical: true,
                status: "blocked", detail: "CAPTCHA / human verification page", block_kind: "captcha", pages: 0, ocr_pages: 0,
                chars: 0, method: "", ocr_confidence: null, seconds: 0.1 },
            ],
            text_chars: 400, fields_from_documents: ["est_amount"], expected_missing: [], seconds: 2.1,
          },
        }}
      />,
    );
    expect(screen.getAllByTitle("Taken from an attachment").length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByText("Documents (2)"));
    const tab = screen.getByTestId("documents-tab");
    expect(tab).toHaveTextContent("RC.pdf");
    expect(tab).toHaveTextContent("1 (1 OCR, 97%)");
    expect(tab).toHaveTextContent("captcha");
    expect(tab).toHaveTextContent("Filled from attachments: est_amount");
  });

  it("lists de-duplicated review reasons in the review tab", () => {
    render(<ResultCard result={result} />);
    fireEvent.click(screen.getByText("Review (1)"));
    expect(screen.getByText(/No CPV at source/)).toBeInTheDocument();
  });

  it("shows a valid badge and no review tab for valid results", () => {
    render(<ResultCard result={{ ...result, status: "valid", review_reasons: [], ai_fields: [], usage: { ...result.usage, calls: 0 } }} />);
    expect(screen.getByText("Valid")).toBeInTheDocument();
    expect(screen.queryByText(/Review \(/)).not.toBeInTheDocument();
    expect(screen.getByTestId("usage-footer")).toHaveTextContent("No AI cost");
  });
});

describe("Composer", () => {
  it("accepts only html/json/txt within the size limit", () => {
    expect(acceptFile(new File(["x"], "a.html"), 25)).toBeNull();
    expect(acceptFile(new File(["x"], "a.json"), 25)).toBeNull();
    expect(acceptFile(new File(["x"], "a.pdf"), 25)).toBeNull();
    expect(acceptFile(new File(["x"], "tender.zip"), 25)).toBeNull();
    expect(acceptFile(new File(["x"], "notice_text"), 25)).toBeNull();          // no extension: sniffed by the server
    expect(acceptFile(new File(["x"], "setup.exe"), 25)).toMatch(/upload HTML/);
    expect(acceptFile(new File(["x".repeat(2000)], "big.json"), 0.001)).toMatch(/larger/);
  });

  it("sends on Enter, keeps Shift+Enter for new lines, and attaches files", async () => {
    const onSend = vi.fn();
    render(<Composer busy={false} maxUploadMb={25} onSend={onSend} onStop={() => {}} />);
    const box = screen.getByLabelText("Message");
    await userEvent.type(box, "line one{Shift>}{Enter}{/Shift}line two");
    expect(onSend).not.toHaveBeenCalled();
    const file = new File(['{"notice_text":"x"}'], "record.json", { type: "application/json" });
    await userEvent.upload(screen.getByTestId("file-input"), file);
    expect(screen.getByText("record.json")).toBeInTheDocument();
    await userEvent.type(box, "{Enter}");
    expect(onSend).toHaveBeenCalledWith("line one\nline two", [file]);
  });

  it("shows a stop button while busy", () => {
    const onStop = vi.fn();
    render(<Composer busy maxUploadMb={25} onSend={() => {}} onStop={onStop} />);
    fireEvent.click(screen.getByLabelText("Stop"));
    expect(onStop).toHaveBeenCalled();
  });
});
