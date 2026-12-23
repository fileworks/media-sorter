/** Breakdowns of a finished run, from the same records its file table lists. */

import { fileFormat } from "@/lib/mediaKind";
import type { FileOperationRecord } from "@/types/api";

export interface ReportFacets {
  /** Empty means "all". */
  year: string;
  format: string;
  camera: string;
  dateSource: string;
}

export const NO_FACETS: ReportFacets = { year: "", format: "", camera: "", dateSource: "" };

/** Where the date came from; empty for a file without one. */
export const dateSourceOf = (file: FileOperationRecord): string =>
  file.extracted_date ? (file.metadata_source ?? "") : "";

export const yearOf = (file: FileOperationRecord): string => {
  const year = String(file.extracted_date ?? "").slice(0, 4);
  return /^\d{4}$/.test(year) ? year : "";
};
export const formatOf = (file: FileOperationRecord): string => fileFormat(file.source_path);
export const cameraOf = (file: FileOperationRecord): string => {
  const camera = file.camera_model?.trim() ?? "";
  return camera.toLowerCase() === "unknown" ? "" : camera;
};

/** The files that share a value, such as a year. The files are kept to colour the bar. */
export type StatEntry = [value: string, files: readonly FileOperationRecord[]];

export interface ReportStats {
  /** Oldest first, without gaps, so distance on the axis is distance in time. */
  years: StatEntry[];
  formats: StatEntry[];
  cameras: StatEntry[];
  bytes: number;
  undated: number;
}

const grouped = (
  files: readonly FileOperationRecord[],
  keyOf: (file: FileOperationRecord) => string,
): Map<string, FileOperationRecord[]> => {
  const groups = new Map<string, FileOperationRecord[]>();
  for (const file of files) {
    const key = keyOf(file);
    if (key === "") continue;
    const group = groups.get(key);
    if (group) group.push(file);
    else groups.set(key, [file]);
  }
  return groups;
};

const byCount = (groups: Map<string, FileOperationRecord[]>): StatEntry[] =>
  [...groups].sort(([a, m], [b, n]) => n.length - m.length || a.localeCompare(b));

export function reportStats(files: readonly FileOperationRecord[]): ReportStats {
  const years = grouped(files, yearOf);
  const known = [...years.keys()].map(Number).sort((a, b) => a - b);
  const first = known[0];
  const last = known[known.length - 1];
  // One absurd date must not stretch the axis over a thousand empty years.
  const whole = first !== undefined && last - first < 60;
  const axis = whole ? Array.from({ length: last - first + 1 }, (_, i) => first + i) : known;
  return {
    years: axis.map((year): StatEntry => [String(year), years.get(String(year)) ?? []]),
    formats: byCount(grouped(files, formatOf)),
    cameras: byCount(grouped(files, cameraOf)),
    bytes: files.reduce((total, file) => total + (file.file_size ?? 0), 0),
    undated: files.filter((file) => yearOf(file) === "").length,
  };
}

export function matchesReport(
  file: FileOperationRecord,
  facets: ReportFacets,
  search: string,
): boolean {
  if (facets.year !== "" && yearOf(file) !== facets.year) return false;
  if (facets.format !== "" && formatOf(file) !== facets.format) return false;
  if (facets.camera !== "" && cameraOf(file) !== facets.camera) return false;
  if (facets.dateSource !== "" && dateSourceOf(file) !== facets.dateSource) return false;
  const needle = search.trim().toLowerCase();
  if (needle === "") return true;
  return [file.source_path, file.dest_path, file.camera_model, file.category, ...file.tags]
    .filter(Boolean)
    .join("\n")
    .toLowerCase()
    .includes(needle);
}
