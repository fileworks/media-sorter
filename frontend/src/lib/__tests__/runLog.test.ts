import { describe, expect, it } from "vitest";

import { fileLine, isReadable, matchesLog, recordNote, runLine } from "@/lib/runLog";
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

describe("what the backend writes about a file", () => {
  const note = (text: string) =>
    recordNote(text, (key, params) => [key, ...Object.values(params ?? {})].join("|"));

  // The backend's own files, so a reworded sentence there fails here instead of
  // quietly appearing in English again.
  const backend = Object.values(
    import.meta.glob("../../../../backend/app/**/*.py", {
      query: "?raw",
      import: "default",
      eager: true,
    }) as Record<string, string>,
  )
    .join("\n")
    .replace(/"\s*\n\s*f?"/g, "");

  it.each([
    ["A planned source changed after preview; generate preview again.", "report.note.changed"],
    ["A planned source changed size after preview; generate preview again.", "report.note.changed"],
    [
      "The final destination differs from the reviewed plan; generate preview again.",
      "report.note.changed",
    ],
    [
      "This file was added after the preview and stays where it is; generate preview again to include it.",
      "report.note.added",
    ],
    [
      "The file chosen to be kept could not be confirmed, so this one stays where it is.",
      "report.note.keeperMissing",
    ],
    ["Companion intentionally left in source.", "report.note.companionLeft"],
    [
      "The main file is already in the library, but this companion is not; it stays in the source.",
      "report.note.companionNew",
    ],
    [
      "The primary or an earlier unit member did not commit.",
      "report.note.companionWithoutPrimary",
    ],
    ["The wrong date inside this file could not be corrected.", "report.note.dateNotCorrected"],
  ])("translates %s", (text, key) => {
    expect(backend).toContain(text);
    expect(note(text)).toBe(key);
  });

  it("still translates what version 2 wrote into its reports", () => {
    expect(note("Companion intentionally left in source; unit split.")).toBe(
      "report.note.companionLeft",
    );
  });

  it("carries the measured values over and leaves an unexpected note alone", () => {
    expect(
      note(
        "The destination is verified but the source could not be removed. The source was retained; review the unresolved integrity action.",
      ),
    ).toBe("report.note.sourceNotRemoved");
    expect(note("Suspicious EXIF: Year 2099 is in the future")).toBe("report.note.oddYear|2099");
    expect(note("file size 16B below floor (8KB)")).toBe("report.note.junkSize|8");
    expect(note("resolution 60x40 below floor (64px shorter side)")).toBe(
      "report.note.junkResolution|60x40|64",
    );
    expect(
      note(
        "The library already has a a.xmp that is different or cannot be read; this companion stays in the source.",
      ),
    ).toBe("report.note.companionOther|a.xmp");
    expect(note("filename matches junk pattern 'thumb*'")).toBe("report.note.junkName|thumb*");
    expect(note("[Errno 28] No space left on device")).toBe("[Errno 28] No space left on device");
  });
});
