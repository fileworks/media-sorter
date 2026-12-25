/**
 * How an executed file's status maps onto the report's filter tabs.
 *
 * The report screen used to hold this twice: `FILTER_TABS` decided which rows a
 * tab showed, and a separate if/else chain decided the number on the tab. Two
 * lists of the same strings in one file is one list too many, so both now read
 * this one.
 *
 * The relation is pinned against `contracts/review-statuses.json` in
 * `__tests__/reportStatuses.test.ts`. Every status the executor writes must be
 * in exactly one tab or explicitly unfiltered below — otherwise a row is
 * counted in "All" and reachable from no tab, which is how
 * `companion_left_in_place` and `kept_in_place` became invisible.
 */

export type ReportFilterTab = "all" | "sorted" | "quarantined" | "duplicates" | "kept" | "failed";

export const REPORT_FILTER_TABS: readonly {
  id: ReportFilterTab;
  /** `null` means "no status filter" — the "all" tab. */
  statuses: readonly string[] | null;
}[] = [
  { id: "all", statuses: null },
  { id: "sorted", statuses: ["success"] },
  { id: "quarantined", statuses: ["unknown_date", "future_date", "corrupted", "junk"] },
  { id: "duplicates", statuses: ["duplicate", "already_in_destination"] },
  { id: "kept", statuses: ["kept_in_place"] },
  {
    id: "failed",
    statuses: [
      "failed",
      "incomplete_unit",
      "cancelled",
      "blocked",
      "companion_left_in_place",
      "unmatched_companion",
    ],
  },
];

/** Statuses in no tab on purpose, so an omission is stated rather than accidental. */
export const UNFILTERED_RECORD_STATUSES: readonly string[] = [];

/** The tab a status belongs to, or `null` when it is deliberately unfiltered. */
export function reportTabForStatus(status: string): ReportFilterTab | null {
  for (const tab of REPORT_FILTER_TABS) {
    if (tab.statuses?.includes(status)) return tab.id;
  }
  return null;
}

/**
 * Where a file of a finished run is now, or null when it was not placed.
 *
 * Only a file that is already there has a stand-in. A photo that merely looks like
 * another one is not safe at that other place.
 */
export function placeOf(
  status: string,
  destination: string | null | undefined,
  duplicateOf: string | null | undefined,
): string | null {
  // Older reports name the place a file was meant for here.
  if (UNCERTAIN_PLACE.has(status)) return null;
  return destination || (status === "already_in_destination" && duplicateOf) || null;
}

/** Statuses whose file may have gone missing or changed; the note says what is known. */
export const UNCERTAIN_PLACE: ReadonlySet<string> = new Set([
  "failed",
  "incomplete_unit",
  "blocked",
  "cancelled",
]);
