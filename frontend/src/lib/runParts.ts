/**
 * The parts a run divides its files into, in the order every screen shows them.
 *
 * The report and the history draw the same bar from this one list, and each part
 * that has records of its own names the report filter that lists them.
 */

import type { Segment } from "@/components/ui/charts";
import { reportTabForStatus, type ReportFilterTab } from "@/lib/reportStatuses";
import type { OperationListItem, OperationReport } from "@/types/api";

export interface RunPart extends Omit<Segment, "label"> {
  id: "sorted" | "duplicates" | "quarantined" | "skipped" | "attention" | "remaining";
  /** Null where the run kept no record per file. */
  tab: ReportFilterTab | null;
}

interface Counts {
  sorted: number;
  duplicates: number;
  quarantined: number;
  skipped: number;
  attention: number;
  remaining: number;
}

function parts(counts: Counts): RunPart[] {
  return [
    { id: "sorted", value: counts.sorted, className: "bg-success", tab: "sorted" },
    { id: "duplicates", value: counts.duplicates, className: "bg-info", tab: "duplicates" },
    { id: "quarantined", value: counts.quarantined, className: "bg-warning", tab: "quarantined" },
    { id: "skipped", value: counts.skipped, className: "bg-muted-foreground", tab: "kept" },
    { id: "attention", value: counts.attention, className: "bg-error", tab: "failed" },
    { id: "remaining", value: counts.remaining, className: "bg-faint", tab: null },
  ];
}

/**
 * Counted from the file records wherever there are any, so a number and the
 * list it opens cannot disagree; the summary answers for runs without records.
 * `shown` narrows the count to the records a filter leaves.
 */
export function reportParts(
  summary: OperationReport["summary"],
  files: readonly { status: string }[],
  shown: readonly { status: string }[] = files,
): RunPart[] {
  const counted = parts({
    sorted: summary.sorted,
    duplicates: summary.duplicates + (summary.already_in_destination ?? 0),
    quarantined:
      summary.future_dates + summary.unknown_dates + summary.corrupted + (summary.junk ?? 0),
    skipped: summary.skipped,
    attention:
      summary.failed + (summary.incomplete_units ?? 0) + (summary.unmatched_companions ?? 0),
    remaining: summary.remaining,
  });
  if (files.length === 0) return counted;
  const rows = new Map<string, number>();
  for (const file of shown) {
    const tab = reportTabForStatus(file.status);
    if (tab !== null) rows.set(tab, (rows.get(tab) ?? 0) + 1);
  }
  return counted.map((part) => ({
    ...part,
    value: part.tab === null ? part.value : (rows.get(part.tab) ?? 0),
  }));
}

/**
 * How many files made the run end with a warning: the ones that need attention, damaged
 * photos that were set aside, and sorted files where something could not be done.
 */
export function notedCount(
  summary: OperationReport["summary"],
  files: readonly { status: string; error_message: string | null }[],
): number {
  if (files.length === 0) {
    const attention = reportParts(summary, files).find((part) => part.id === "attention");
    return (attention?.value ?? 0) + summary.corrupted;
  }
  return files.filter(
    ({ status, error_message }) =>
      reportTabForStatus(status) === "failed" ||
      status === "corrupted" ||
      (status === "success" && error_message),
  ).length;
}

/** The same parts while the run is going on, from the backend's tally per status. */
export function liveParts(outcomes: Readonly<Record<string, number>>): RunPart[] {
  const sum = (tab: ReportFilterTab) =>
    Object.entries(outcomes).reduce(
      (total, [status, count]) => total + (reportTabForStatus(status) === tab ? count : 0),
      0,
    );
  return parts({
    sorted: sum("sorted"),
    duplicates: sum("duplicates"),
    quarantined: sum("quarantined"),
    skipped: sum("kept"),
    attention: sum("failed"),
    remaining: 0,
  });
}

/** The same colours for a breakdown of files: one entry per part that occurs. */
export function partsOfFiles(files: readonly { status: string }[]): RunPart[] {
  const outcomes: Record<string, number> = {};
  for (const { status } of files) outcomes[status] = (outcomes[status] ?? 0) + 1;
  return liveParts(outcomes).filter((part) => part.value > 0);
}

export function operationParts(run: OperationListItem): RunPart[] {
  return parts({ ...run.counts, remaining: run.remaining_files });
}
