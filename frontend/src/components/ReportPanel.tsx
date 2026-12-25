/**
 * A finished run: how it ended, what became of its files, and every one of them.
 *
 * One set of filters governs the table. The row above it sets them, and so do
 * the tiles and the charts, so a number that raises a question opens its files.
 */

import { useDeferredValue, useMemo, useState } from "react";
import type { IconType } from "react-icons";
import {
  FiAlertTriangle,
  FiCheck,
  FiChevronRight,
  FiFilter,
  FiHelpCircle,
  FiInfo,
  FiX,
} from "react-icons/fi";
import { FileStatusBadge } from "@/components/FileStatusBadge";
import { api } from "@/services/api";
import { useToast } from "@/context/toast-context";
import { Button } from "@/components/ui/button";
import { BarList, ColumnChart, ProportionBar } from "@/components/ui/charts";
import { Menu, type MenuGroup } from "@/components/ui/menu";
import { SearchField } from "@/components/ui/search-field";
import { Select, SelectItem } from "@/components/ui/select";
import { companionRoleLabel } from "@/lib/evidenceLabels";
import { ValidationBadge } from "@/components/ui/validation-badge";
import { triggerDownload } from "@/lib/download";
import { cn } from "@/lib/utils";
import { formatBytes, formatDuration, leaf } from "@/lib/formatters";
import { formatDate } from "@/lib/dateFormatters";
import { formatMetadataSource } from "@/lib/metadataSource";
import {
  placeOf,
  REPORT_FILTER_TABS,
  reportTabForStatus,
  UNCERTAIN_PLACE,
  type ReportFilterTab,
} from "@/lib/reportStatuses";
import { relativeDestination } from "@/lib/reviewRows";
import {
  dateSourceOf,
  matchesReport,
  NO_FACETS,
  reportStats,
  type ReportFacets,
  type StatEntry,
} from "@/lib/reportStats";
import { recordNote } from "@/lib/runLog";
import { notedCount, partsOfFiles, reportParts, type RunPart } from "@/lib/runParts";
import { presentOutcome, type StatusTone } from "@/lib/statusPresentation";
import type { FileOperationRecord, OperationOutcome, OperationReport } from "@/types/api";
import { useI18n } from "@/i18n/I18nContext";

export interface ReportPanelProps {
  report: OperationReport;
}

// ── Outcome ───────────────────────────────────────────────────────────────────

const TONE: Record<StatusTone | "neutral", { className: string; icon: IconType }> = {
  success: { className: "bg-tint-success text-success", icon: FiCheck },
  warning: { className: "bg-tint-warning text-warning", icon: FiAlertTriangle },
  info: { className: "bg-tint-info text-info", icon: FiInfo },
  error: { className: "bg-tint-error text-error", icon: FiX },
  neutral: { className: "bg-muted text-muted-foreground", icon: FiHelpCircle },
};

function outcomeTone(outcome: OperationOutcome) {
  return TONE[outcome === "unknown" ? "neutral" : presentOutcome(outcome).tone];
}

/** One part of the run: its colour in the bar, its number, and the filter it sets. */
function PartTile({
  part,
  active,
  onSelect,
}: {
  part: { label: string; value: number; className?: string };
  active: boolean;
  onSelect: (() => void) | null;
}) {
  const { locale } = useI18n();
  const body = (
    <>
      <span className="flex items-center gap-2 text-xs text-muted-foreground">
        {part.className && (
          <span aria-hidden className={cn("h-2 w-2 shrink-0 rounded-full", part.className)} />
        )}
        {part.label}
      </span>
      <span className="mt-0.5 block text-xl font-semibold tabular-nums text-foreground">
        {part.value.toLocaleString(locale)}
      </span>
    </>
  );
  const box = "min-w-28 flex-1 rounded-panel border px-3 py-2 text-left";
  return onSelect ? (
    <button
      type="button"
      aria-pressed={active}
      onClick={onSelect}
      className={cn(
        box,
        "transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        active
          ? "border-primary bg-tint-primary"
          : "border-border hover:border-border-strong hover:bg-muted/50",
      )}
    >
      {body}
    </button>
  ) : (
    <div className={cn(box, "border-border")}>{body}</div>
  );
}

// ── Statistics ────────────────────────────────────────────────────────────────

const CHART_ROWS = 6;
/** More years than this need the whole width. */
const WIDE_YEARS = 15;

function Chart({
  title,
  className,
  children,
}: {
  title: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <section className={cn("min-w-0", className)}>
      <h3 className="mb-3 text-xs font-semibold text-foreground">{title}</h3>
      {children}
    </section>
  );
}

/**
 * Figures and charts over what the filters leave. A chart ignores only its own
 * filter, so the bars beside the chosen one stay there to switch to.
 */
function StatsDashboard({
  files,
  matching,
  facets,
  search,
  onFacet,
}: {
  files: readonly FileOperationRecord[];
  /** Of `files`, those every filter leaves. */
  matching: readonly FileOperationRecord[];
  facets: ReportFacets;
  search: string;
  onFacet: (facet: keyof ReportFacets, value: string) => void;
}) {
  const { t, locale, formatNumber } = useI18n();
  const { stats, years, formats, cameras } = useMemo(() => {
    const all = reportStats(matching);
    // Only a chart whose own filter is set has other files to count.
    const without = (facet: keyof ReportFacets) =>
      facets[facet] === ""
        ? all
        : reportStats(
            files.filter((file) => matchesReport(file, { ...facets, [facet]: "" }, search)),
          );
    return {
      stats: all,
      years: without("year").years,
      formats: without("format").formats,
      cameras: without("camera").cameras,
    };
  }, [files, matching, facets, search]);
  const bars = (entries: readonly StatEntry[], upper = false) =>
    entries.map(([id, members]) => ({
      id,
      label: upper ? id.toUpperCase() : id,
      value: members.length,
      text: formatNumber(members.length),
      parts: partsOfFiles(members),
    }));
  const known = stats.years.filter(([, members]) => members.length > 0);
  const figures = [
    { key: "report.figure.size", value: formatBytes(stats.bytes, { locale }) },
    ...(known.length > 0
      ? [
          {
            key: "report.figure.period",
            value:
              known.length === 1 ? known[0][0] : `${known[0][0]} – ${known[known.length - 1][0]}`,
          },
        ]
      : []),
    { key: "report.figure.cameras", value: formatNumber(stats.cameras.length) },
    { key: "report.figure.undated", value: formatNumber(stats.undated) },
  ];

  return (
    <section
      aria-label={t("report.statistics")}
      className="rounded-window border border-border bg-card"
    >
      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-t-window border-b border-border bg-border lg:grid-cols-4">
        {figures.map(({ key, value }) => (
          <div key={key} className="bg-card px-4 py-3">
            <dt className="text-xs text-muted-foreground">{t(key)}</dt>
            <dd className="mt-0.5 text-base font-semibold tabular-nums text-foreground">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="grid gap-x-10 gap-y-6 p-4 md:grid-cols-2">
        {years.length > 1 && (
          <Chart
            title={t("report.filesPerYear")}
            className={years.length > WIDE_YEARS ? "md:col-span-2" : undefined}
          >
            <ColumnChart
              bars={bars(years)}
              selected={facets.year || null}
              onSelect={(year) => onFacet("year", year)}
            />
          </Chart>
        )}
        {formats.length > 0 && (
          <Chart title={t("report.fileTypes")}>
            <BarList
              bars={bars(formats.slice(0, CHART_ROWS), true)}
              selected={facets.format || null}
              onSelect={(format) => onFacet("format", format)}
            />
          </Chart>
        )}
        {cameras.length > 0 && (
          <Chart title={t("report.cameraModels")}>
            <BarList
              bars={bars(cameras.slice(0, CHART_ROWS))}
              selected={facets.camera || null}
              onSelect={(camera) => onFacet("camera", camera)}
            />
          </Chart>
        )}
      </div>
    </section>
  );
}

// ── File table ────────────────────────────────────────────────────────────────

type SortCol = keyof Pick<
  FileOperationRecord,
  "source_path" | "dest_path" | "extracted_date" | "status" | "file_size"
>;

const PAGE_SIZES = ["10", "25", "50", "100"] as const;

/** Fixed shares of the width: sorting and paging must not move a column. */
const COLUMNS: { col: SortCol; key: string; className: string }[] = [
  { col: "source_path", key: "report.column.source", className: "w-[33%] md:w-[31%]" },
  { col: "dest_path", key: "report.column.destination", className: "w-[25%] md:w-[26%]" },
  { col: "extracted_date", key: "report.column.date", className: "w-[20%] md:w-[16%]" },
  { col: "status", key: "report.column.status", className: "w-[22%] md:w-[18%]" },
  { col: "file_size", key: "report.column.size", className: "hidden md:table-cell w-[9%]" },
];

function FileTable({
  files,
  total,
  allFiles,
  destinationRoot,
  sourceRoots,
  filters,
  toolbar,
}: {
  /** What the filters leave. */
  files: readonly FileOperationRecord[];
  total: number;
  allFiles: readonly FileOperationRecord[];
  destinationRoot: string;
  sourceRoots: readonly { path: string; display_name: string | null }[];
  /** What each column can be narrowed by. */
  filters: Partial<Record<SortCol, MenuGroup[]>>;
  toolbar: React.ReactNode;
}) {
  const { t, tCount, locale, formatNumber } = useI18n();
  const [sortCol, setSortCol] = useState<SortCol>("source_path");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [size, setSize] = useState<(typeof PAGE_SIZES)[number]>("10");
  const [page, setPage] = useState(0);
  const [shown, setShown] = useState(files);
  if (shown !== files) {
    setShown(files);
    setPage(0);
  }
  const pageSize = Number(size);

  const handleSortClick = (col: SortCol) => {
    if (col === sortCol) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortCol(col);
      setSortDir("asc");
    }
    setPage(0);
  };

  // Files that other files belong to. A photo on its own is not one of them.
  const mainFiles = useMemo(
    () =>
      new Set(
        allFiles.flatMap((f) =>
          f.unit_primary_path && f.unit_primary_path !== f.source_path ? [f.unit_primary_path] : [],
        ),
      ),
    [allFiles],
  );
  const suspiciousCount = useMemo(() => files.filter((f) => f.suspicious === true).length, [files]);

  const sorted = useMemo(() => {
    const collator = new Intl.Collator(locale, { numeric: true });
    return [...files].sort((a, b) => {
      const cmp =
        sortCol === "file_size"
          ? (a.file_size ?? -1) - (b.file_size ?? -1)
          : collator.compare(String(a[sortCol] ?? ""), String(b[sortCol] ?? ""));
      return sortDir === "asc" ? cmp : -cmp;
    });
  }, [files, sortCol, sortDir, locale]);

  const totalPages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const safePage = Math.min(page, totalPages - 1);
  const pageFiles = sorted.slice(safePage * pageSize, (safePage + 1) * pageSize);

  /** The folder a file came from, starting at the source it was picked with. */
  const cameFrom = (path: string): string => {
    const folder = path.slice(0, -leaf(path).length);
    for (const root of sourceRoots) {
      const inside = relativeDestination(folder, root.path);
      if (inside !== relativeDestination(folder)) {
        return [root.display_name ?? leaf(root.path), inside].filter(Boolean).join("/");
      }
    }
    return folder;
  };

  /** Under the name: what the file belongs to, or else the folder it came from. */
  const about = (f: FileOperationRecord): string => {
    if (f.unit_id && f.unit_primary_path !== f.source_path) {
      return [
        f.companion_role
          ? t("report.unit.companion", { role: companionRoleLabel(f.companion_role, t) })
          : t("report.unit.unknownRole"),
        f.unit_primary_path
          ? t("report.unit.primaryFile", { file: leaf(f.unit_primary_path) })
          : t("report.unit.primaryUnknown"),
      ].join(" · ");
    }
    const parts = [mainFiles.has(f.source_path) ? t("report.unit.primary") : "", ...f.tags];
    return parts.filter(Boolean).join(" · ") || cameFrom(f.source_path);
  };

  return (
    <section
      aria-label={t("report.files")}
      className="rounded-window border border-border bg-card text-xs"
    >
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
        <h3 className="mr-1 text-sm font-semibold text-foreground">{t("report.files")}</h3>
        {toolbar}
        <p role="status" className="ml-auto tabular-nums text-muted-foreground">
          {t("report.shown", { shown: formatNumber(files.length), total: formatNumber(total) })}
        </p>
      </div>

      {/* EXIF sanity warning banner */}
      {suspiciousCount > 0 && (
        <div className="px-4 pt-3">
          <ValidationBadge
            severity="warning"
            message={tCount("report.suspiciousDates", suspiciousCount, {
              count: suspiciousCount.toLocaleString(locale),
            })}
          />
        </div>
      )}

      {/* The last, shorter page keeps the height of a full one, so the page
          buttons stay under the pointer. */}
      <div style={totalPages > 1 ? { minHeight: `${pageSize * 3.0625 + 2.5}rem` } : undefined}>
        <table className="w-full table-fixed">
          <thead className="bg-muted/60">
            <tr>
              {COLUMNS.map(({ col, key, className }) => {
                const groups = filters[col] ?? [];
                return (
                  <th
                    key={col}
                    className={cn("h-10 px-3 text-left font-medium first:pl-4", className)}
                    aria-sort={
                      sortCol === col ? (sortDir === "asc" ? "ascending" : "descending") : "none"
                    }
                  >
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => handleSortClick(col)}
                        className={cn(
                          "inline-flex min-h-6 min-w-0 select-none items-center gap-1 rounded-control hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                          sortCol === col ? "text-foreground" : "text-muted-foreground",
                        )}
                      >
                        <span className="truncate">{t(key)}</span>
                        <span aria-hidden className="w-3 shrink-0 text-center">
                          {sortCol === col ? (sortDir === "asc" ? "↑" : "↓") : "↕"}
                        </span>
                      </button>
                      {groups.length > 0 && (
                        <Menu
                          compact
                          icon={FiFilter}
                          label={t("report.filterColumn", { column: t(key) })}
                          groups={groups}
                          active={groups.some((group) => !group.actions[0]?.checked)}
                        />
                      )}
                    </div>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {pageFiles.length === 0 ? (
              <tr>
                <td
                  colSpan={COLUMNS.length}
                  className="px-4 py-10 text-center text-muted-foreground"
                >
                  {t("report.noFilterMatch")}
                </td>
              </tr>
            ) : (
              pageFiles.map((f) => {
                const target = placeOf(f.status, f.dest_path, f.duplicate_of);
                const where = target === null ? "" : relativeDestination(target, destinationRoot);
                return (
                  <tr key={f.id} className="h-[3.0625rem] transition-colors hover:bg-muted/40">
                    <td className="px-3 py-1 pl-4">
                      <p className="truncate font-medium text-foreground" title={f.source_path}>
                        {leaf(f.source_path)}
                      </p>
                      <p className="truncate text-muted-foreground" title={about(f)}>
                        {about(f)}
                      </p>
                    </td>
                    <td className="px-3 py-1 text-muted-foreground">
                      {target === null ? (
                        UNCERTAIN_PLACE.has(f.status) ? (
                          "—"
                        ) : (
                          t("review.destination.stays")
                        )
                      ) : (
                        <>
                          <p className="truncate text-foreground">
                            {f.dest_path === null ? t("report.sameFileAt") : leaf(target)}
                          </p>
                          <p className="truncate" title={target}>
                            {f.dest_path === null ? where : where.slice(0, -leaf(target).length)}
                          </p>
                        </>
                      )}
                    </td>
                    <td className="px-3 py-1">
                      <p className="truncate tabular-nums text-foreground">
                        {f.extracted_date ?? "—"}
                      </p>
                      <p className="truncate capitalize text-muted-foreground">
                        {f.extracted_date && formatMetadataSource(f.metadata_source, t)}
                      </p>
                    </td>
                    <td className="px-3 py-1">
                      <div className="flex min-w-0 flex-wrap items-center gap-1">
                        <FileStatusBadge status={f.status} coveredBy={f.covered_by} />
                        {f.duplicate_type === "perceptual" && (
                          <span className="tabular-nums text-muted-foreground">
                            {t("report.similarity", { percent: f.duplicate_similarity ?? 0 })}
                          </span>
                        )}
                      </div>
                      {f.error_message && (
                        <p
                          className={cn(
                            "mt-1 break-words",
                            reportTabForStatus(f.status) === "failed"
                              ? "text-error"
                              : "text-warning",
                          )}
                        >
                          {recordNote(f.error_message, t)}
                        </p>
                      )}
                    </td>
                    <td className="hidden truncate px-3 py-1 tabular-nums text-muted-foreground md:table-cell">
                      {f.file_size == null ? "—" : formatBytes(f.file_size, { locale })}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {sorted.length > Number(PAGE_SIZES[0]) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2">
          <label className="flex items-center gap-2 text-muted-foreground">
            {t("report.perPage")}
            <Select
              size="sm"
              value={size}
              onValueChange={(next) => {
                setSize(next as typeof size);
                setPage(0);
              }}
            >
              {PAGE_SIZES.map((value) => (
                <SelectItem key={value} value={value}>
                  {value}
                </SelectItem>
              ))}
            </Select>
          </label>
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              disabled={safePage === 0}
              onClick={() => setPage(safePage - 1)}
            >
              {t("report.previous")}
            </Button>
            <span className="min-w-24 text-center tabular-nums text-muted-foreground">
              {t("report.page", {
                page: formatNumber(safePage + 1),
                pages: formatNumber(totalPages),
              })}
            </span>
            <Button
              variant="ghost"
              size="sm"
              disabled={safePage >= totalPages - 1}
              onClick={() => setPage(safePage + 1)}
            >
              {t("report.next")}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

// ── Main Export ───────────────────────────────────────────────────────────────

const FACETS = ["year", "format", "camera", "dateSource"] as const;

const TAB_LABELS: Record<Exclude<ReportFilterTab, "all">, string> = {
  sorted: "report.summary.sorted",
  duplicates: "report.summary.duplicates",
  quarantined: "report.summary.quarantined",
  kept: "report.summary.skipped",
  failed: "report.summary.attention",
};

function choices(files: readonly FileOperationRecord[]): Record<keyof ReportFacets, string[]> {
  const stats = reportStats(files);
  return {
    year: stats.years.flatMap(([year, members]) => (members.length > 0 ? [year] : [])).reverse(),
    format: stats.formats.map(([format]) => format),
    camera: stats.cameras.map(([camera]) => camera),
    dateSource: [...new Set(files.map(dateSourceOf))].filter(Boolean).sort(),
  };
}

export function ReportPanel({ report }: ReportPanelProps) {
  const { toast } = useToast();
  const { t, locale } = useI18n();
  const [exporting, setExporting] = useState<"csv" | "json" | null>(null);
  const [tab, setTab] = useState<ReportFilterTab>("all");
  const [facets, setFacets] = useState<ReportFacets>(NO_FACETS);
  const [typed, setSearch] = useState("");
  // Typing stays quick over a long report; the figures follow a moment later.
  const search = useDeferredValue(typed);

  const handleExport = async (format: "csv" | "json") => {
    if (exporting) return;
    setExporting(format);
    try {
      const blob = await api.exportReport(report.operation_id, format);
      const filename = `mediasort_${report.operation_id}_${new Date()
        .toISOString()
        .slice(0, 10)}.${format}`;
      if (await triggerDownload(blob, filename)) toast(t("report.exportSuccess"), "success");
    } catch {
      toast(t("report.exportFailed"), "error");
    } finally {
      setExporting(null);
    }
  };

  const { summary, files } = report;
  const parts = useMemo(() => reportParts(summary, files), [summary, files]);
  const amount = (id: RunPart["id"]) => parts.find((part) => part.id === id)?.value ?? 0;
  // A file that was already there is a duplicate, but nothing happened to it.
  const untouched =
    files.length > 0
      ? files.filter((file) => file.status === "already_in_destination").length
      : (summary.already_in_destination ?? 0);
  const hasRecords = files.length > 0;

  // The tiles count what the other filters leave, so each opens what it says.
  const found = useMemo(
    () => files.filter((file) => matchesReport(file, facets, search)),
    [files, facets, search],
  );
  const labelled = useMemo(
    () =>
      reportParts(summary, files, found).map((part) => ({
        ...part,
        label: t(`report.summary.${part.id}`),
      })),
    [files, found, summary, t],
  );
  const [inTab, matching] = useMemo(() => {
    const statuses = REPORT_FILTER_TABS.find((option) => option.id === tab)?.statuses ?? null;
    const only = (list: typeof files) =>
      statuses === null ? list : list.filter((file) => statuses.includes(file.status));
    return [only(files), only(found)];
  }, [files, found, tab]);
  const options = useMemo(() => choices(files), [files]);
  const filtered = tab !== "all" || typed !== "" || FACETS.some((facet) => facets[facet] !== "");
  const reset = () => {
    setTab("all");
    setFacets(NO_FACETS);
    setSearch("");
  };
  const toggleFacet = (facet: keyof ReportFacets, value: string) =>
    setFacets((current) => ({ ...current, [facet]: current[facet] === value ? "" : value }));

  const facetGroup = (facet: keyof ReportFacets, name: (value: string) => string): MenuGroup[] =>
    options[facet].length > 1 || facets[facet] !== ""
      ? [
          {
            label: t(`report.facet.${facet}`),
            actions: ["", ...options[facet]].map((value) => ({
              label: value === "" ? t(`report.facet.${facet}.all`) : name(value),
              checked: facets[facet] === value,
              onSelect: () => setFacets((current) => ({ ...current, [facet]: value })),
            })),
          },
        ]
      : [];
  const results = REPORT_FILTER_TABS.filter(
    ({ id, statuses }) =>
      statuses === null || id === tab || files.some((file) => statuses.includes(file.status)),
  );
  const columnFilters: Partial<Record<SortCol, MenuGroup[]>> = {
    source_path: [
      ...facetGroup("format", (value) => value.toUpperCase()),
      ...facetGroup("camera", (value) => value),
    ],
    extracted_date: [
      ...facetGroup("year", (value) => value),
      ...facetGroup("dateSource", (value) => formatMetadataSource(value, t)),
    ],
    status:
      results.length > 2 || tab !== "all"
        ? [
            {
              label: t("report.column.status"),
              actions: results.map(({ id }) => ({
                label: id === "all" ? t("report.facet.result.all") : t(TAB_LABELS[id]),
                checked: tab === id,
                onSelect: () => setTab(id),
              })),
            },
          ]
        : [],
  };

  const sourceRoots =
    report.source_roots?.length > 0
      ? report.source_roots
      : [
          {
            root_id: "legacy-input",
            role: "input" as const,
            path: report.source_path,
            display_name: null,
          },
        ];
  const outcome = report.outcome ?? "unknown";
  const noted = notedCount(summary, files);
  let detail: string = outcome;
  if (outcome === "completed_with_warnings" && noted === 0) detail = `${outcome}.unread`;
  // Earlier versions stored 0 here although files remained.
  if (outcome === "cancelled" && amount("remaining") === 0) detail = `${outcome}.open`;
  const tone = outcomeTone(outcome);
  const OutcomeIcon = tone.icon;

  return (
    <div className="space-y-4">
      <section className="space-y-4 rounded-window border border-border bg-card p-4">
        <div className="flex flex-wrap items-start gap-3">
          <span
            aria-hidden
            className={cn("grid h-9 w-9 shrink-0 place-items-center rounded-full", tone.className)}
          >
            <OutcomeIcon className="h-5 w-5" />
          </span>
          <div className="min-w-0 flex-1 basis-64" role="status" aria-live="polite">
            <p className="text-sm font-semibold text-foreground">
              {t(`report.outcome.${outcome}`)}
            </p>
            <p className="text-xs text-muted-foreground">
              {t(`report.outcome.${detail}.detail`, {
                changed: (
                  amount("sorted") +
                  amount("quarantined") +
                  amount("duplicates") -
                  untouched
                ).toLocaleString(locale),
                attention: amount("attention").toLocaleString(locale),
                noted: noted.toLocaleString(locale),
                remaining: amount("remaining").toLocaleString(locale),
              })}
            </p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {t("report.finishedAt", {
                date: formatDate(report.finished_at ?? report.execution_date, { locale }),
              })}
              {" · "}
              {t("report.duration", {
                duration: formatDuration(report.duration_seconds, { style: "long", locale }),
              })}
            </p>
          </div>
          <div className="flex gap-2">
            {(["csv", "json"] as const).map((format) => (
              <Button
                key={format}
                variant="outline"
                size="sm"
                disabled={exporting !== null}
                onClick={() => void handleExport(format)}
              >
                {exporting === format
                  ? t("report.exporting")
                  : t(format === "csv" ? "report.exportCsv" : "report.exportJson")}
              </Button>
            ))}
          </div>
        </div>

        <ProportionBar segments={labelled} className="h-3" />
        <div className="flex flex-wrap gap-2">
          <PartTile
            part={{ label: t("report.filter.all"), value: found.length }}
            active={tab === "all"}
            onSelect={hasRecords ? () => setTab("all") : null}
          />
          {labelled.map((part) => {
            const { tab: target } = part;
            const active = tab === target;
            if (amount(part.id) === 0 && !["sorted", "duplicates"].includes(part.id)) return null;
            return (
              <PartTile
                key={part.id}
                part={part}
                active={active}
                onSelect={
                  target === null || !hasRecords || (part.value === 0 && !active)
                    ? null
                    : () => setTab(active ? "all" : target)
                }
              />
            );
          })}
        </div>

        <details className="group">
          <summary className="inline-flex cursor-pointer list-none items-center gap-1 rounded-control text-xs text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            <FiChevronRight
              className="h-3 w-3 transition-transform group-open:rotate-90"
              aria-hidden
            />
            {t("report.details")}
          </summary>
          <dl className="mt-2 grid gap-x-4 gap-y-2 text-xs sm:grid-cols-[auto_1fr]">
            <dt className="text-muted-foreground">{t("report.runKind")}</dt>
            <dd className="flex flex-wrap gap-x-2 text-foreground">
              <span>{t(`report.runMode.${report.run_mode ?? "unknown"}`)}</span>
              <span>{t(`report.transferMode.${report.transfer_mode ?? "unknown"}`)}</span>
            </dd>
            <dt className="text-muted-foreground">
              {t("report.sourcesUsed", { count: sourceRoots.length })}
            </dt>
            <dd>
              <ul className="space-y-0.5">
                {sourceRoots.map((root) => (
                  <li key={root.root_id} className="flex flex-wrap gap-x-2">
                    <span className="font-medium text-foreground">
                      {root.display_name ?? t(`report.sourceRole.${root.role}`)}
                    </span>
                    <span className="break-all text-muted-foreground">{root.path}</span>
                  </li>
                ))}
              </ul>
            </dd>
            <dt className="text-muted-foreground">{t("report.column.destination")}</dt>
            <dd className="break-all text-foreground">{report.dest_path}</dd>
          </dl>
        </details>

        {(report.excluded_roots?.length ?? 0) > 0 && (
          <div className="text-xs">
            <p className="font-medium text-foreground">
              {t("report.excludedRoots", { count: report.excluded_roots?.length ?? 0 })}
            </p>
            <ul className="mt-0.5 space-y-0.5 text-muted-foreground">
              {report.excluded_roots?.map((path) => (
                <li key={path} className="break-all">
                  {path}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>

      {hasRecords && (
        <StatsDashboard
          files={inTab}
          matching={matching}
          facets={facets}
          search={search}
          onFacet={toggleFacet}
        />
      )}

      <FileTable
        files={matching}
        total={files.length}
        allFiles={files}
        destinationRoot={report.dest_path}
        sourceRoots={sourceRoots}
        filters={columnFilters}
        toolbar={
          <>
            <SearchField
              value={typed}
              onChange={setSearch}
              label={t("report.searchLabel")}
              placeholder={t("report.searchPlaceholder")}
              className="min-w-48 max-w-sm flex-1"
            />
            {filtered && (
              <Button size="sm" variant="ghost" onClick={reset}>
                {t("filter.reset")}
              </Button>
            )}
          </>
        }
      />
    </div>
  );
}
