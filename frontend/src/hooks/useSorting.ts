import { useState, useCallback, useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ReviewedSet, type ReviewedTags } from "@/services/api";
import { isStatusUnavailable, usePollBackoff } from "@/hooks/usePollBackoff";
import { useToast } from "@/context/toast-context";
import { extractErrorMessage } from "@/lib/errorUtils";
import { useI18n } from "@/i18n/I18nContext";
import type { OperationReport } from "@/types/api";
import {
  canRetryExecutionStart,
  hasPersistedTerminalReport,
  terminalOperationId,
} from "@/lib/executionLifecycle";

/** Retries of the finished run's report, at 1, 2, 4, 8 and 8 seconds. */
const REPORT_RETRIES = 5;

type SortingUIStatus = "idle" | "pending" | "running" | "completed" | "failed" | "cancelled";

// ── System notification ───────────────────────────────────────────────────────

/** Request permission (if needed) and fire a system notification when the sort completes. */
async function notifyComplete(title: string, body: string): Promise<void> {
  try {
    const { isPermissionGranted, requestPermission, sendNotification } =
      await import("@tauri-apps/plugin-notification");

    let granted = await isPermissionGranted();
    if (!granted) {
      const permission = await requestPermission();
      granted = permission === "granted";
    }
    if (granted) {
      sendNotification({
        title,
        body,
        icon: "icons/icon.png",
      });
    }
  } catch {
    // Notification API not available (e.g., browser dev mode) — ignore
  }
}

// ── Hook ──────────────────────────────────────────────────────────────────────

export function useSorting() {
  const { t, formatNumber } = useI18n();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [taskId, setTaskId] = useState<string | null>(null);
  const [uiStatus, setUiStatus] = useState<SortingUIStatus>("idle");
  const [operationId, setOperationId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The run finished but named no operation, so there is no report to load. */
  const [reportMissing, setReportMissing] = useState(false);
  // The system "sort complete" notification must fire exactly once.
  const notifiedRef = useRef(false);
  // Tracks which percentage milestones (25, 50, 75) have already been toasted.
  const milestonesRef = useRef(new Set<number>());
  /** The operation whose report has been announced, successfully or not. */
  const reportAnnouncedRef = useRef<string | null>(null);
  const releaseLoaderRef = useRef<(() => void) | null>(null);
  const lastEventSequenceRef = useRef(0);

  const releaseLoader = useCallback(() => {
    releaseLoaderRef.current?.();
    releaseLoaderRef.current = null;
  }, []);

  const isPolling = !!taskId && (uiStatus === "pending" || uiStatus === "running");

  const { track, pollDelay } = usePollBackoff();
  const { data: progress, error: progressError } = useQuery({
    queryKey: ["sorting", taskId],
    queryFn: () => (taskId ? track(api.getSortStatus(taskId, lastEventSequenceRef.current)) : null),
    enabled: isPolling,
    refetchInterval: isPolling ? () => pollDelay(1000) : false,
    retry: false,
  });
  /** Status cannot be read right now; the run itself is still assumed to go on. */
  const connectionLost = isPolling && isStatusUnavailable(progressError);

  // A query of its own, keyed by the operation. It used to be retried by the
  // status poll re-running an effect, which it does not when two polls are equal,
  // so one failed round left the report loading forever.
  const reportQuery = useQuery({
    queryKey: ["sorting", "report", operationId],
    queryFn: () => api.getReport(operationId!),
    enabled: operationId !== null,
    staleTime: Infinity,
    retry: REPORT_RETRIES,
    retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 8000),
  });
  const report: OperationReport | null = (operationId !== null && reportQuery.data) || null;
  const { isError: reportFailed, isFetching: reportFetching, refetch: refetchReport } = reportQuery;

  // Sync backend status → UI status and fetch report when done
  useEffect(() => {
    if (!progress) return;
    lastEventSequenceRef.current = Math.max(
      lastEventSequenceRef.current,
      progress.last_event_sequence,
    );

    const s = progress.status;
    if (s === "running" || s === "completed" || s === "failed" || s === "cancelled") {
      setUiStatus(s);
    }

    // Milestone toasts at 25%, 50%, 75% (non-blocking, fire once each).
    // Gate on the "sorting" phase: the ranking pre-pass also walks 0→100% while
    // status is already "running", so without this the toasts would fire (and be
    // exhausted) during ranking, before any file is actually sorted. An absent
    // phase (older backend) falls through to no toast — the safe default.
    if (s === "running" && progress.progress?.phase === "sorting") {
      const { current, total, percentage } = progress.progress;
      if (total > 0 && percentage !== undefined) {
        const milestones = [
          {
            pct: 25,
            msg: t("sort.milestone.25", {
              current: formatNumber(current),
              total: formatNumber(total),
            }),
          },
          {
            pct: 50,
            msg: t("sort.milestone.50", {
              current: formatNumber(current),
              total: formatNumber(total),
            }),
          },
          {
            pct: 75,
            msg: t("sort.milestone.75", {
              current: formatNumber(current),
              total: formatNumber(total),
            }),
          },
        ];
        for (const m of milestones) {
          if (percentage >= m.pct && !milestonesRef.current.has(m.pct)) {
            milestonesRef.current.add(m.pct);
            toast(m.msg, "info");
          }
        }
      }
    }

    if (hasPersistedTerminalReport(s)) {
      releaseLoader();
      // `result` is optional and loosely typed — read every field defensively
      // with runtime checks rather than an unsafe `as` cast.
      const result = progress.result;

      // Fire the system notification + counts exactly once for this sort.
      if (s === "completed" && !notifiedRef.current) {
        notifiedRef.current = true;
        const sorted = typeof result?.sorted === "number" ? result.sorted : 0;
        const failed = typeof result?.failed === "number" ? result.failed : 0;
        void notifyComplete(
          t("sort.notificationTitle"),
          t(failed > 0 ? "sort.notificationBodyFailed" : "sort.notificationBody", {
            sorted: formatNumber(sorted),
            failed: formatNumber(failed),
          }),
        );
      }

      const opId = terminalOperationId(progress);
      if (opId) {
        setOperationId(opId);
      } else if (!reportMissing) {
        // No operation record to fetch — surface once.
        setReportMissing(true);
        setError(t("sort.reportMissing"));
        toast(t("sort.reportMissing"), "warning");
      }
    }

    if (s === "failed") {
      releaseLoader();
      const message = progress.failure?.message ?? progress.error ?? t("sort.failedDetails");
      setError(message);
      toast(message, "error");
    }
  }, [progress, toast, reportMissing, releaseLoader, t, formatNumber]);

  useEffect(() => {
    if (operationId === null || reportAnnouncedRef.current === operationId) return;
    if (report !== null) {
      reportAnnouncedRef.current = operationId;
      toast(t(uiStatus === "completed" ? "sort.reportReady" : "sort.cancelledReportReady"), "info");
    } else if (reportFailed && !reportFetching) {
      reportAnnouncedRef.current = operationId;
      toast(t("sort.reportLoadFailed"), "warning");
    }
  }, [operationId, report, reportFailed, reportFetching, t, toast, uiStatus]);

  useEffect(() => {
    // The run goes on while the backend cannot be reached. Only an answer, such as
    // "no such task", ends it here.
    if (!progressError || isStatusUnavailable(progressError) || uiStatus === "failed") return;
    const message = extractErrorMessage(progressError, t("sort.statusFailed")).message;
    setUiStatus("failed");
    setError(message);
    releaseLoader();
    toast(message, "error");
  }, [progressError, uiStatus, releaseLoader, toast, t]);

  useEffect(() => releaseLoader, [releaseLoader]);

  const startSorting = useCallback(
    async (
      dryRun = false,
      expectedConfigFingerprint?: string,
      planId?: string,
      // Review's decisions for this run. Not configuration: they are sent with
      // the run and forgotten.
      decisions: {
        excludedRoots?: string[];
        reviewedSets?: ReviewedSet[];
        reviewedTags?: ReviewedTags[];
      } = {},
    ) => {
      // Clear old task id before the async call so the stale ["sorting", oldId]
      // query is never polled during the API round-trip.
      setTaskId(null);
      void queryClient.removeQueries({ queryKey: ["sorting"] });
      setError(null);
      setOperationId(null);
      setReportMissing(false);
      notifiedRef.current = false;
      milestonesRef.current = new Set();
      reportAnnouncedRef.current = null;
      lastEventSequenceRef.current = 0;
      releaseLoader();
      releaseLoaderRef.current = api.beginOperation();
      setUiStatus("pending");
      try {
        const id = await api.startSort(
          dryRun,
          undefined,
          expectedConfigFingerprint,
          planId,
          decisions,
        );
        setTaskId(id);
        setUiStatus("running");
      } catch (err) {
        releaseLoader();
        const msg = extractErrorMessage(err, t("sort.startFailed")).message;
        setUiStatus("failed");
        setError(msg);
        toast(msg, "error");
      }
    },
    [toast, queryClient, releaseLoader, t],
  );

  const cancelSorting = useCallback(async () => {
    if (!taskId) return;
    // If the backend has already transitioned to a terminal state, don't fire
    // the cancel POST — that would race with the completion toast.
    const currentStatus = progress?.status;
    if (
      currentStatus === "completed" ||
      currentStatus === "failed" ||
      currentStatus === "cancelled"
    ) {
      return;
    }
    try {
      await api.cancelSort(taskId);
      toast(t("sort.cancelRequested"), "info");
    } catch (err) {
      const msg = extractErrorMessage(err, t("sort.cancelFailed")).message;
      setError(msg);
      toast(msg, "error");
    }
  }, [taskId, toast, progress, t]);

  const resumeSorting = useCallback(
    (activeTaskId: string, activeStatus: "pending" | "running") => {
      if (taskId === activeTaskId && (uiStatus === "pending" || uiStatus === "running")) return;
      setOperationId(null);
      setError(null);
      setReportMissing(false);
      notifiedRef.current = false;
      milestonesRef.current = new Set();
      reportAnnouncedRef.current = null;
      lastEventSequenceRef.current = 0;
      releaseLoader();
      releaseLoaderRef.current = api.beginOperation();
      setTaskId(activeTaskId);
      setUiStatus(activeStatus);
    },
    [releaseLoader, taskId, uiStatus],
  );

  // Invalidate report-history cache whenever a persisted terminal run settles so HistoryPanel
  // automatically shows the new operation without a manual refresh.
  useEffect(() => {
    if (hasPersistedTerminalReport(uiStatus)) {
      void queryClient.invalidateQueries({ queryKey: ["reports"] });
    }
  }, [uiStatus, queryClient]);

  const retryReport = useCallback(() => {
    if (operationId === null) return;
    reportAnnouncedRef.current = null;
    void refetchReport();
  }, [operationId, refetchReport]);

  const clearReport = useCallback(() => {
    setTaskId(null);
    setOperationId(null);
    setUiStatus("idle");
    setError(null);
    setReportMissing(false);
    notifiedRef.current = false;
    milestonesRef.current = new Set();
    reportAnnouncedRef.current = null;
    lastEventSequenceRef.current = 0;
    releaseLoader();
    void queryClient.removeQueries({ queryKey: ["sorting"] });
  }, [queryClient, releaseLoader]);

  return {
    taskId,
    progress,
    statusSettled: progress !== undefined || Boolean(progressError),
    report,
    operationId,
    status: uiStatus,
    connectionLost,
    error: error ?? (reportFailed && !reportFetching ? t("sort.reportLoadFailed") : null),
    reportLoading:
      hasPersistedTerminalReport(uiStatus) &&
      report === null &&
      !reportMissing &&
      (reportFetching || !reportFailed),
    canRetryStart: canRetryExecutionStart(uiStatus, taskId),
    startSorting,
    resumeSorting,
    cancelSorting,
    clearReport,
    retryReport,
  };
}
