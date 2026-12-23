import { describe, expect, it } from "vitest";

import { fileLine, isReadable, matchesLog, runLine } from "@/lib/runLog";
import type { LogEntry } from "@/types/api";

const entry = (
  message: string,
  context: Record<string, unknown> = {},
  level: LogEntry["level"] = "info",
): LogEntry => ({ timestamp: "2026-12-23T12:00:00Z", level, message, context });

describe("the live log", () => {
  it("shows a line per file and leaves out the event codes that say the same", () => {
    const file = entry("run.file", { status: "success", source: "/in/a.jpg", destination: "/o/a" });
    expect(isReadable(file)).toBe(true);
    expect(fileLine(file)).toMatchObject({ status: "success", destination: "/o/a", error: null });
    for (const code of ["action.outcome", "action.authorized", "operation.checkpoint"]) {
      expect(isReadable(entry(code, { outcome: "completed" }))).toBe(false);
    }
    expect(isReadable(entry("Duplicate detected"))).toBe(false);
  });

  it("keeps every problem nothing else reports, with its reason", () => {
    const problem = entry("Tag embedding failed", { path: "/o/a", error: "disk full" }, "warning");
    expect(isReadable(problem)).toBe(true);
    expect(runLine(problem)).toEqual({ key: null, detail: "/o/a: disk full" });
  });

  it("names the phases and never shows a hashed path", () => {
    expect(runLine(entry("run.phase", { phase: "sorting" })).key).toBe("execute.phase.organize");
    const event = entry("integrity.violation", { path: "<root1>/…3/ab12", reason: "changed" });
    expect(runLine(event)).toEqual({ key: "execute.log.integrity", detail: "changed" });
  });

  it("searches the message and everything in it", () => {
    const file = entry("run.file", { status: "success", source: "/in/Lake.jpg" });
    expect(matchesLog(file, "lake")).toBe(true);
    expect(matchesLog(file, "beach")).toBe(false);
  });
});
