import { describe, expect, it } from "vitest";

import { applyEvent } from "@/lib/chatEvents";
import { SSEParser } from "@/lib/sse";
import type { ChatMessage, ResultView } from "@/lib/types";

describe("SSEParser", () => {
  it("parses events split across chunks and ignores keep-alives", () => {
    const parser = new SSEParser();
    expect(parser.push('event: token\ndata: {"text": "Hel')).toEqual([]);
    const events = parser.push('lo"}\n\n: keep-alive\n\nevent: stage\r\ndata: {"stage":"rules","label":"Running"}\r\n\r\n');
    expect(events).toEqual([
      { event: "token", data: { text: "Hello" } },
      { event: "stage", data: { stage: "rules", label: "Running" } },
    ]);
  });

  it("skips malformed data", () => {
    expect(new SSEParser().push("event: token\ndata: {not json}\n\n")).toEqual([]);
  });
});

describe("applyEvent", () => {
  const base: ChatMessage = { id: "p", role: "assistant", content: "", attachments: [], results: [], batches: [], question: null };

  it("accumulates tokens, stages, results and batches", () => {
    let m = applyEvent(base, { event: "token", data: { text: "Hi " } });
    m = applyEvent(m, { event: "token", data: { text: "there" } });
    m = applyEvent(m, { event: "stage", data: { stage: "rules", label: "Rules" } });
    m = applyEvent(m, { event: "result", data: { result: { result_id: "r1" } as ResultView } });
    m = applyEvent(m, { event: "batch", data: { batch: { id: "b1", done: 1, total: 3 } as never } });
    m = applyEvent(m, { event: "batch", data: { batch: { id: "b1", done: 3, total: 3 } as never } });
    expect(m.content).toBe("Hi there");
    expect(m.stages).toHaveLength(1);
    expect(m.results[0].result_id).toBe("r1");
    expect(m.batches).toHaveLength(1);
    expect(m.batches[0].done).toBe(3);
  });

  it("records errors, questions and the saved message id", () => {
    let m = applyEvent(base, { event: "error", data: { message: "boom" } });
    m = applyEvent(m, { event: "question", data: { question: { upload_id: "u", text: "Which source?", options: [] } } });
    m = applyEvent(m, { event: "assistant_message", data: { id: "saved-id", title: "T" } });
    expect(m.error).toBe("boom");
    expect(m.question?.text).toBe("Which source?");
    expect(m.id).toBe("saved-id");
  });
});
