/** The two filters of each Review tab, as plain predicates. */

import { isOpenSet, type BrowseEntry, type SetEntry } from "@/lib/reviewBrowse";
import { mediaKind, type MediaKind } from "@/lib/mediaKind";
import type { ReviewRow } from "@/lib/reviewRows";

export const MEDIA_FILTERS = ["all", "photo", "video", "other"] as const;
export type MediaFilter = "all" | MediaKind;

export const SHOW_FILTERS = [
  "all",
  "duplicates",
  "undated",
  "odd_date",
  "name_clash",
  "companions",
  "stays",
] as const;
export type ShowFilter = (typeof SHOW_FILTERS)[number];

export const SET_STATES = ["all", "open", "decided"] as const;
export type SetState = (typeof SET_STATES)[number];

export const SET_KINDS = ["all", "exact", "similar", "burst", "many"] as const;
export type SetKind = (typeof SET_KINDS)[number];

function rowShows(row: ReviewRow, show: ShowFilter): boolean {
  switch (show) {
    case "all":
      return true;
    case "duplicates":
      return row.stack !== null || row.status === "duplicate";
    case "undated":
      return row.undated;
    case "odd_date":
      return row.suspiciousDate || row.futureDate;
    case "name_clash":
      return row.flags.includes("name_clash");
    case "companions":
      return row.companionCount > 0;
    case "stays":
      return row.status === "baseline" || (row.destination === null && !row.destinationPending);
  }
}

/** Text over name and both folders, the way the search field promises it. */
function rowSays(row: ReviewRow, needle: string): boolean {
  return (
    needle === "" ||
    `${row.name}\n${row.folder}\n${row.destination ?? ""}`.toLowerCase().includes(needle)
  );
}

/** A set is shown whole as soon as one of its copies matches everything asked. */
export function filterEntries(
  entries: BrowseEntry[],
  filter: { search: string; media: MediaFilter; show: ShowFilter },
): BrowseEntry[] {
  const needle = filter.search.trim().toLowerCase();
  if (needle === "" && filter.media === "all" && filter.show === "all") return entries;
  const matches = (row: ReviewRow) =>
    (filter.media === "all" || mediaKind(row.source) === filter.media) &&
    rowShows(row, filter.show) &&
    rowSays(row, needle);
  return entries.filter((entry) =>
    entry.kind === "file" ? matches(entry.row) : entry.rows.some(matches),
  );
}

export function filterSets(
  sets: SetEntry[],
  filter: { search: string; state: SetState; kind: SetKind },
): SetEntry[] {
  const needle = filter.search.trim().toLowerCase();
  if (needle === "" && filter.state === "all" && filter.kind === "all") return sets;
  return sets.filter(
    (entry) =>
      (filter.state === "all" || isOpenSet(entry) === (filter.state === "open")) &&
      (filter.kind === "all" ||
        (filter.kind === "many" ? entry.rows.length > 2 : entry.setKind === filter.kind)) &&
      entry.rows.some((row) => rowSays(row, needle)),
  );
}
