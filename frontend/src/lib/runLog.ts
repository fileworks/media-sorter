/**
 * The live log, as a person reads it.
 *
 * The backend sends one `run.file` line per file and one `run.phase` line per
 * pass, next to the structured events of its own log. Those events name codes
 * ("action.outcome") and hashed paths, which help nobody watching a run, so the
 * ones a readable line already covers are left out.
 */

import type { LogEntry } from "@/types/api";

const COVERED = new Set([
  "action.authorized",
  "action.outcome",
  "action.issue",
  "operation.authorized",
  "operation.checkpoint",
  "operation.phase_changed",
  "operation.preflight",
  "Planned file was not processed",
  "Failed to process file",
]);

export interface FileLine {
  status: string;
  source: string;
  destination: string | null;
  duplicateOf: string | null;
  error: string | null;
}

const text = (value: unknown): string | null =>
  typeof value === "string" && value !== "" ? value : null;

/** The file a line is about, or null for a line about the run itself. */
export function fileLine(entry: LogEntry): FileLine | null {
  const source = text(entry.context?.source);
  const status = text(entry.context?.status);
  if (entry.message !== "run.file" || source === null || status === null) return null;
  return {
    status,
    source,
    destination: text(entry.context?.destination),
    duplicateOf: text(entry.context?.duplicate_of),
    error: text(entry.context?.error),
  };
}

const EVENT_KEYS: Readonly<Record<string, string>> = {
  "operation.started": "execute.log.started",
  "operation.completed": "execute.log.completed",
  "operation.completed_with_warnings": "execute.log.completedWithWarnings",
  "operation.partial": "execute.log.partial",
  "operation.cancelled": "execute.log.cancelled",
  "operation.failed": "execute.log.failed",
  "operation.authorization_refused": "execute.log.refused",
  "operation.cancellation_requested": "execute.log.cancelling",
  "operation.cancellation_observed": "execute.log.cancelling",
  "integrity.violation": "execute.log.integrity",
  "transfer.degraded": "execute.log.degraded",
  "transfer.retry": "execute.log.retry",
  "Converted image": "execute.log.converted",
  "Converted video": "execute.log.converted",
};

const PHASE_KEYS: Readonly<Record<string, string>> = {
  validating: "execute.phase.check",
  scanning_source: "execute.phase.scan",
  indexing_destination: "execute.phase.duplicates",
  ranking: "execute.phase.duplicates",
  sorting: "execute.phase.organize",
};

/** The sentence for a line about the run: a message key, or the raw text when there is none. */
export function runLine(entry: LogEntry): { key: string | null; detail: string | null } {
  const phase = text(entry.context?.phase);
  const key =
    entry.message === "run.phase" && phase !== null
      ? (PHASE_KEYS[phase] ?? null)
      : (EVENT_KEYS[entry.message] ?? null);
  const path = text(entry.context?.path) ?? text(entry.context?.source);
  const detail = [
    // An event's own paths are hashed; only a real one is worth showing.
    path !== null && !path.startsWith("<") ? path : null,
    text(entry.context?.error) ?? text(entry.context?.reason),
  ]
    .filter((part) => part !== null)
    .join(": ");
  return { key, detail: detail === "" ? null : detail };
}

export const isProblem = (entry: LogEntry): boolean =>
  entry.level === "warning" || entry.level === "error" || entry.level === "critical";

/** A line is shown when it has a sentence of its own, or reports a problem nothing else does. */
export function isReadable(entry: LogEntry): boolean {
  if (COVERED.has(entry.message)) return false;
  return isProblem(entry) || fileLine(entry) !== null || runLine(entry).key !== null;
}

export function matchesLog(entry: LogEntry, search: string): boolean {
  const needle = search.trim().toLowerCase();
  if (needle === "") return true;
  return [entry.message, ...Object.values(entry.context ?? {})]
    .join("\n")
    .toLowerCase()
    .includes(needle);
}

/** What a file's note says; the one the backend writes about a sorted file is translated. */
export function recordNote(note: string, t: (key: string) => string): string {
  return note === "The wrong date inside this file could not be corrected."
    ? t("report.note.dateNotCorrected")
    : note;
}
