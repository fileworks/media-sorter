/** Every past run: what they add up to, and each one's result and report. */

import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import { useReportHistory } from "@/hooks/useReportHistory";
import { useToast } from "@/context/toast-context";
import { api } from "@/services/api";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ColumnChart, ProportionBar } from "@/components/ui/charts";
import { FilterSelect } from "@/components/ui/filter-select";
import { SearchField } from "@/components/ui/search-field";
import { Tooltip } from "@/components/ui/tooltip";
import { Modal, ModalBody, ModalHeader } from "@/components/ui/modal";
import { ReportPanel } from "@/components/ReportPanel";
import { StateView } from "@/components/StateView";
import { triggerDownload } from "@/lib/download";
import { formatDuration, leaf } from "@/lib/formatters";
import { formatDate } from "@/lib/dateFormatters";
import { FiAlertTriangle, FiDownload, FiTrash2 } from "react-icons/fi";
import { useI18n } from "@/i18n/I18nContext";
import { operationParts } from "@/lib/runParts";
import { presentOutcome } from "@/lib/statusPresentation";
import { cn } from "@/lib/utils";
import type {
  HistoryFilter,
  HistoryTotals,
  OperationListItem,
  OperationOutcome,
  OperationReport,
} from "@/types/api";

// ── Report Modal ──────────────────────────────────────────────────────────────

function ReportModal({
  operationId,
  title,
  onClose,
}: {
  operationId: string;
  title: string;
  onClose: () => void;
}) {
  const { t } = useI18n();

  const {
    data: report,
    isLoading,
    isError,
    refetch,
  } = useQuery<OperationReport>({
    queryKey: ["report", operationId],
    queryFn: () => api.getReport(operationId),
    staleTime: 60_000,
  });

  return (
    <Modal open onClose={onClose} title={title} size="xl" className="h-[calc(100dvh-2rem)]">
      <ModalHeader />
      <ModalBody>
        {isLoading ? (
          <div className="animate-pulse space-y-4" aria-busy>
            <div className="h-24 rounded-window bg-muted" />
            <div className="h-48 rounded-window bg-muted" />
            <div className="h-64 rounded-window bg-muted" />
          </div>
        ) : isError ? (
          <StateView
            variant="error"
            title={t("history.loadFailed")}
            onRetry={() => void refetch()}
          />
        ) : report ? (
          <ReportPanel report={report} />
        ) : (
          <p className="py-12 text-center text-sm text-muted-foreground">
            {t("history.loadFailed")}
          </p>
        )}
      </ModalBody>
    </Modal>
  );
}

// ── Clear History confirmation ────────────────────────────────────────────────

function ClearHistoryButton() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);

  // The last two direct API calls in the app. As mutations they get a pending
  // state, an error surface and cache invalidation like everything else.
  const clearHistory = useMutation({
    mutationFn: () => api.clearHistory(),
    onSuccess: async () => {
      // Invalidate all report-related queries so the list refreshes immediately
      await queryClient.invalidateQueries({ queryKey: ["reports"] });
      toast(t("history.cleared"), "success");
    },
    onError: () => toast(t("history.clearFailed"), "error"),
    onSettled: () => setConfirming(false),
  });
  const clearing = clearHistory.isPending;

  const handleClear = () => clearHistory.mutate();

  if (confirming) {
    return (
      <div className="flex items-center gap-2 rounded-panel border border-destructive/40 bg-destructive/10 px-3 py-2">
        <FiAlertTriangle className="h-3.5 w-3.5 shrink-0 text-destructive" />
        <span className="text-xs text-destructive">{t("history.deleteAll")}</span>
        <Button
          size="sm"
          variant="destructive"
          disabled={clearing}
          onClick={() => void handleClear()}
          className="h-6 px-2 text-xs"
        >
          {clearing ? t("history.deleting") : t("history.confirmDelete")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={clearing}
          onClick={() => setConfirming(false)}
          className="h-6 px-2 text-xs"
        >
          {t("common.cancel")}
        </Button>
      </div>
    );
  }

  return (
    <Button
      variant="ghost"
      size="sm"
      onClick={() => setConfirming(true)}
      className="text-muted-foreground hover:text-destructive hover:bg-destructive/10 gap-2"
    >
      <FiTrash2 className="h-3.5 w-3.5" />
      {t("history.clear")}
    </Button>
  );
}

// ── Overview ──────────────────────────────────────────────────────────────────

/** The periods up to the newest run, with the quiet ones at zero. */
function withQuietPeriods({ unit, points }: HistoryTotals["timeline"]) {
  const first = points[0];
  const last = points[points.length - 1];
  if (!first || !last) return [];
  const known = new Map(points.map((point) => [point.start, point]));
  const at = (start: string) => new Date(unit === "month" ? `${start}-01` : start);
  const all: (typeof points)[number][] = [];
  for (
    const day = at(last.start);
    day >= at(first.start) && all.length < (unit === "month" ? 12 : 31);
  ) {
    const start = day.toISOString().slice(0, unit === "month" ? 7 : 10);
    all.unshift(
      known.get(start) ?? { start, sorted: 0, duplicates: 0, quarantined: 0, attention: 0 },
    );
    if (unit === "month") day.setUTCMonth(day.getUTCMonth() - 1);
    else day.setUTCDate(day.getUTCDate() - 1);
  }
  return all;
}

function Overview({ totals }: { totals: HistoryTotals }) {
  const { t, locale, formatNumber } = useI18n();
  const { unit } = totals.timeline;
  const periods = useMemo(() => withQuietPeriods(totals.timeline), [totals.timeline]);
  const label = new Intl.DateTimeFormat(locale, {
    timeZone: "UTC",
    month: "short",
    ...(unit === "month" ? { year: "2-digit" } : { day: "numeric" }),
  });
  const figures = [
    { key: "history.total.runs", value: totals.runs },
    { key: "report.summary.sorted", value: totals.sorted, dot: "bg-success" },
    { key: "report.summary.duplicates", value: totals.duplicates, dot: "bg-info" },
    { key: "report.summary.quarantined", value: totals.quarantined, dot: "bg-warning" },
    { key: "report.summary.attention", value: totals.attention, dot: "bg-error" },
  ];
  return (
    <section
      aria-label={t("history.overview")}
      className="rounded-window border border-border bg-card"
    >
      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-window bg-border md:grid-cols-5">
        {figures.map(({ key, value, dot }) => (
          <div key={key} className="bg-card px-4 py-3 first:col-span-2 md:first:col-span-1">
            <dt className="flex items-center gap-2 text-xs text-muted-foreground">
              {dot && <span aria-hidden className={cn("h-2 w-2 shrink-0 rounded-full", dot)} />}
              {t(key)}
            </dt>
            <dd className="mt-0.5 text-xl font-semibold tabular-nums text-foreground">
              {formatNumber(value)}
            </dd>
          </div>
        ))}
      </dl>
      {periods.length > 1 && (
        <div className="border-t border-border p-4">
          <h2 className="mb-1 text-xs font-semibold text-foreground">
            {t(unit === "month" ? "history.perMonth" : "history.perDay")}
          </h2>
          <ColumnChart
            height={72}
            bars={periods.map(({ start, ...counts }) => {
              // The same parts and colours as the totals above.
              const parts = [
                { id: "sorted", value: counts.sorted, className: "bg-success" },
                { id: "duplicates", value: counts.duplicates, className: "bg-info" },
                { id: "quarantined", value: counts.quarantined, className: "bg-warning" },
                { id: "attention", value: counts.attention, className: "bg-error" },
              ];
              const value = parts.reduce((sum, part) => sum + part.value, 0);
              return {
                id: start,
                label: label.format(new Date(unit === "month" ? `${start}-01` : start)),
                value,
                text: formatNumber(value),
                parts,
              };
            })}
          />
        </div>
      )}
    </section>
  );
}

// ── Runs ──────────────────────────────────────────────────────────────────────

function outcomeTone(outcome: OperationOutcome): BadgeTone {
  return outcome === "unknown" ? "neutral" : presentOutcome(outcome).tone;
}

function rootsOf(run: OperationListItem) {
  return run.source_roots.length > 0
    ? run.source_roots
    : [{ root_id: "legacy", path: run.source_path, display_name: null }];
}

function runName(run: OperationListItem): string {
  const sources = rootsOf(run).map((root) => root.display_name ?? leaf(root.path));
  return `${sources.join(", ")} → ${leaf(run.dest_path)}`;
}

function RunRow({
  run,
  exporting,
  onOpen,
  onExport,
}: {
  run: OperationListItem;
  exporting: boolean;
  onOpen: () => void;
  onExport: () => void;
}) {
  const { t, locale, formatNumber } = useI18n();
  const parts = operationParts(run)
    .filter((part) => part.value > 0)
    .map((part) => ({ ...part, label: t(`report.summary.${part.id}`) }));
  const paths = rootsOf(run).map((root) => root.path);
  return (
    <li className="relative flex items-center gap-3 px-4 py-3 transition-colors hover:bg-muted/40">
      <div className="grid min-w-0 flex-1 items-center gap-x-8 gap-y-2 md:grid-cols-2">
        <div className="min-w-0 space-y-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            {/* The whole row opens the report; the name is what says so. */}
            <button
              type="button"
              onClick={onOpen}
              title={`${paths.join(", ")} → ${run.dest_path}`}
              className="min-w-0 truncate rounded-control text-left text-sm font-medium text-foreground after:absolute after:inset-0 after:content-[''] focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-ring"
            >
              {runName(run)}
            </button>
            <Badge tone={outcomeTone(run.outcome)}>{t(`report.outcome.${run.outcome}`)}</Badge>
          </div>
          <p className="text-xs text-muted-foreground">
            {t("history.operationWhen", {
              date: formatDate(run.finished_at ?? run.execution_date, { locale }),
              duration: formatDuration(run.duration_seconds, { locale }),
              mode: t(`report.runMode.${run.run_mode}`),
            })}
          </p>
        </div>
        <div className="min-w-0 space-y-2">
          <ProportionBar segments={parts} />
          {parts.length > 0 && (
            <ul className="flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
              {parts.map((part) => (
                <li key={part.id} className="flex items-center gap-2">
                  <span aria-hidden className={cn("h-2 w-2 rounded-full", part.className)} />
                  {part.label}{" "}
                  <span className="tabular-nums text-foreground">{formatNumber(part.value)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      <Tooltip label={t("history.export")}>
        <Button
          variant="ghost"
          size="sm"
          className="relative z-[1]"
          aria-label={`${t("history.export")}: ${runName(run)}`}
          disabled={exporting}
          onClick={onExport}
        >
          <FiDownload className="h-4 w-4" aria-hidden />
        </Button>
      </Tooltip>
    </li>
  );
}

// ── History Panel ─────────────────────────────────────────────────────────────

const PAGE_SIZE = 10;
const SEARCH_DELAY_MS = 250;
const RESULTS = ["all", "success", "attention", "cancelled"] as const;
const PERIODS = ["all", "30", "90", "365"] as const;

export function HistoryPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const [page, setPage] = useState(0);
  const [draft, setDraft] = useState("");
  const [search, setSearch] = useState("");
  const [result, setResult] = useState<(typeof RESULTS)[number]>("all");
  const [period, setPeriod] = useState<(typeof PERIODS)[number]>("all");
  const [open, setOpen] = useState<OperationListItem | null>(null);

  // The page changes together with the search it belongs to.
  useEffect(() => {
    const next = draft.trim();
    if (next === search) return;
    const timer = window.setTimeout(() => {
      setSearch(next);
      setPage(0);
    }, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [draft, search]);

  const filter: HistoryFilter = {
    ...(result === "all" ? {} : { result }),
    ...(period === "all" ? {} : { days: Number(period) }),
  };
  const { operations, total, totals, isLoading, isPlaceholderData, error, refetch } =
    useReportHistory(PAGE_SIZE, page * PAGE_SIZE, search, filter);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  // Runs can disappear under an open page; never strand the reader past the end.
  useEffect(() => {
    if (!isPlaceholderData && !isLoading && page >= totalPages) setPage(totalPages - 1);
  }, [isLoading, isPlaceholderData, page, totalPages]);

  // Exporting reads; it changes nothing, so it is not confirmed.
  const exportReport = useMutation({
    mutationFn: async (operationId: string) => {
      const blob = await api.exportReport(operationId, "csv");
      const filename = `mediasort_${operationId}_${new Date().toISOString().slice(0, 10)}.csv`;
      return triggerDownload(blob, filename);
    },
    onSuccess: (saved) => {
      if (saved) toast(t("history.exported"), "success");
    },
    onError: () => toast(t("history.exportFailed"), "error"),
  });

  if (isLoading) {
    return (
      <div className="animate-pulse space-y-3 py-4">
        {[...Array(4)].map((_, i) => (
          <div key={i} className="h-16 rounded-window bg-muted" />
        ))}
      </div>
    );
  }

  const narrowed = draft.trim() !== "" || search !== "" || result !== "all" || period !== "all";
  const reset = () => {
    setDraft("");
    setSearch("");
    setResult("all");
    setPeriod("all");
    setPage(0);
  };

  if (error && !narrowed) {
    return (
      <StateView variant="error" title={t("history.listFailed")} onRetry={() => void refetch()} />
    );
  }

  if (total === 0 && !narrowed && !isPlaceholderData) {
    return (
      <div className="flex flex-col items-center justify-center py-20 text-center">
        <p className="text-sm font-medium text-foreground">{t("history.empty")}</p>
        <p className="mt-1 text-xs text-muted-foreground">{t("history.emptyHelp")}</p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <SearchField
          value={draft}
          onChange={setDraft}
          label={t("history.searchLabel")}
          placeholder={t("history.searchPlaceholder")}
          className="min-w-48 max-w-sm flex-1"
        />
        <FilterSelect
          label={t("history.result")}
          value={result}
          options={RESULTS.map((value) => ({ value, label: t(`history.result.${value}`) }))}
          onChange={(value) => {
            setResult(value);
            setPage(0);
          }}
        />
        <FilterSelect
          label={t("history.period")}
          value={period}
          options={PERIODS.map((value) => ({ value, label: t(`history.period.${value}`) }))}
          onChange={(value) => {
            setPeriod(value);
            setPage(0);
          }}
        />
        {narrowed && (
          <Button size="sm" variant="ghost" onClick={reset}>
            {t("filter.reset")}
          </Button>
        )}
        <span className="ml-auto">
          <ClearHistoryButton />
        </span>
      </div>

      {error ? (
        <StateView variant="error" title={t("history.listFailed")} onRetry={() => void refetch()} />
      ) : operations.length === 0 ? (
        <p role="status" className="py-10 text-center text-sm text-muted-foreground">
          {t("history.noMatches")}
        </p>
      ) : (
        <>
          {totals && <Overview totals={totals} />}
          <ul className="divide-y divide-border rounded-window border border-border bg-card">
            {operations.map((run) => (
              <RunRow
                key={run.id}
                run={run}
                exporting={exportReport.isPending && exportReport.variables === run.id}
                onOpen={() => setOpen(run)}
                onExport={() => exportReport.mutate(run.id)}
              />
            ))}
          </ul>

          {totalPages > 1 && (
            <div className="flex items-center justify-center gap-3">
              <Button
                variant="ghost"
                size="sm"
                disabled={page === 0 || isPlaceholderData}
                onClick={() => setPage((p) => p - 1)}
              >
                {t("history.previous")}
              </Button>
              <span className="text-xs tabular-nums text-muted-foreground">
                {t("history.page", { page: page + 1, pages: totalPages })}
              </span>
              <Button
                variant="ghost"
                size="sm"
                disabled={(page + 1) * PAGE_SIZE >= total || isPlaceholderData}
                onClick={() => setPage((p) => p + 1)}
              >
                {t("history.next")}
              </Button>
            </div>
          )}
        </>
      )}

      {open && (
        <ReportModal operationId={open.id} title={runName(open)} onClose={() => setOpen(null)} />
      )}
    </div>
  );
}
