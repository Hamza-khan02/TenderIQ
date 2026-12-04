import { describe, expect, it } from "vitest";

import { aiPathSet, describePaste, formatBytes, formatCost, groupChats } from "@/lib/format";

describe("describePaste", () => {
  it("keeps short text as an instruction", () => {
    expect(describePaste("extract this please")).toEqual({ instruction: "extract this please", pasted: null, kind: "" });
  });

  it("splits instruction from long HTML", () => {
    const html = "<html><body>" + "<p>x</p>".repeat(400) + "</body></html>";
    const result = describePaste(`Extract this tender ${html}`);
    expect(result.kind).toBe("HTML");
    expect(result.instruction).toBe("Extract this tender");
    expect(result.pasted?.startsWith("<html>")).toBe(true);
  });

  it("keeps instruction + JSON together even when notice_text holds HTML", () => {
    const record = { notice_text: "<html><body>" + "<div>x</div>".repeat(300) + "</body></html>", notice_url: "https://x.org/1" };
    const result = describePaste(`Extract this tender. ${JSON.stringify(record)}`);
    expect(result.kind).toBe("JSON");
    expect(result.instruction).toBe("Extract this tender.");
    expect(JSON.parse(result.pasted!).notice_url).toBe("https://x.org/1");
  });

  it("detects long JSON", () => {
    const json = JSON.stringify([{ notice_text: "x".repeat(3000) }]);
    expect(describePaste(json).kind).toBe("JSON");
  });
});

describe("aiPathSet", () => {
  it("maps engine field names to viewer paths", () => {
    const paths = aiPathSet(["notice_title", "customer_details.org_email", "lot_details[2].lot_title_english"]);
    expect(paths.has("notice_title")).toBe(true);
    expect(paths.has("customer_details.0.org_email")).toBe(true);
    expect(paths.has("lot_details.2.lot_title_english")).toBe(true);
  });
});

describe("groupChats", () => {
  it("groups by recency", () => {
    const now = new Date("2026-11-27T12:00:00");
    const chat = (id: string, iso: string) => ({ id, title: id, created_at: iso, updated_at: iso });
    const groups = groupChats(
      [chat("a", "2026-11-27T09:00:00"), chat("b", "2026-11-26T09:00:00"), chat("c", "2026-11-22T09:00:00"), chat("d", "2026-01-01T09:00:00")],
      now,
    );
    expect(groups.map((g) => g.label)).toEqual(["Today", "Yesterday", "Previous 7 days", "Older"]);
    expect(groupChats([])).toEqual([]);
  });
});

describe("formatting", () => {
  it("formats bytes and costs", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.0 KB");
    expect(formatCost(0)).toBe("$0.00");
    expect(formatCost(0.0042)).toBe("$0.0042");
    expect(formatCost(1.5)).toBe("$1.50");
  });
});
