import { useState, useCallback, useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/services/api";
import { isStatusUnavailable, usePollBackoff } from "@/hooks/usePollBackoff";
import { useI18n } from "@/i18n/I18nContext";
import { extractErrorMessage, userFacingError, type ExtractedError } from "@/lib/errorUtils";
import {
  planRecoveryRefusal,
  recoveredExclusions,
  type PlanRecoveryRefusal,
} from "@/lib/planRecovery";
import { dropScopedExcept, readStored, removeStored, writeStored } from "@/lib/storage";
import type { PlanRecoveryResponse } from "@/services/api";
import type { AnalysisResult, PreviewResult, TaskProgress } from "@/types/api";

const COMPLETED_PLAN_KEY = "mediasort_completed_plan";
/** Legacy browser snapshots plus the current per-plan view stop. */
const PLAN_SCOPED_PREFIXES = ["mediasort_review_state:", "mediasort_review_stop:"];

/** Forget the completed plan and everything the Review screen kept about it. */
function forgetCompletedPlan(): void {
  removeStored(COMPLETED_PLAN_KEY);
  for (const prefix of PLAN_SCOPED_PREFIXES) dropScopedExcept(prefix, null);
}

interface StoredCompletedPlan {
  schemaVersion: 3;
  planId: string;
  configFingerprint: string;
  /**
   * The scan the plan was built from.
   *
   * Kept here rather than under a key of its own so it inherits the plan's
   * proof: it is restored only when the backend still vouches for the same
   * plan, configuration, destination and sources. Without it a restart brought
   * the plan back and left the scan behind, so the stepper showed every stage
   * complete while Configure said the folders had never been scanned.
   */
  analysis: AnalysisResult | null;
}

function validStoredPlan(value: unknown): value is StoredCompletedPlan {
  if (typeof value !== "object" || value === null) return false;
  const stored = value as Partial<StoredCompletedPlan>;
  if (
    stored.schemaVersion !== 3 ||
    typeof stored.planId !== "string" ||
    stored.planId.length === 0 ||
    typeof stored.configFingerprint !== "string" ||
    stored.configFingerprint.length === 0 ||
    (stored.analysis !== null && typeof stored.analysis !== "object")
  ) {
    return false;
  }
  return true;
}

/** How long an explicit retry may take; the backend re-reads the destination. */
const RECOVERY_RETRY_TIMEOUT_MS = 10 * 60_000;

/** The usable pointer, or null after discarding one that names no plan. */
function readStoredPlan(): StoredCompletedPlan | null {
  const raw = readStored(COMPLETED_PLAN_KEY);
  if (raw === null) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (validStoredPlan(parsed)) return parsed;
  } catch {
    // Unreadable is the same as unusable.
  }
  forgetCompletedPlan();
  return null;
}

/** Why the saved plan is not on screen, and whether asking again can help. */
export interface PlanRecoveryFailure {
  message: string;
  refusal: PlanRecoveryRefusal;
  retrying: boolean;
}

export type PlanPersistenceState = "idle" | "saving" | "saved" | "error";

/**
 * Runs the preview as a background task and polls for real progress, so the UI
 * can show a determinate "N / M files" bar instead of an opaque spinner.
 */
export function usePreview(
  scan: AnalysisResult | null = null,
  /**
   * Receives the roots a plan was built without, in the same update that shows
   * the plan. A plan from an earlier session or a reattached task carries a scope
   * this screen has not chosen, and every request about it must repeat it.
   */
  onPlanScope?: (excludedRoots: string[]) => void,
) {
  const { t } = useI18n();
  const recoveryTranslateRef = useRef(t);
  const queryClient = useQueryClient();

  const [taskId, setTaskId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ExtractedError | null>(null);
  const [cancelled, setCancelled] = useState(false);
  const [result, setResult] = useState<PreviewResult | null>(null);
  const [generation, setGeneration] = useState(0);
  const [elapsed, setElapsed] = useState(0);
  const [rehydrated, setRehydrated] = useState(false);
  /** True only after the backend revalidates a durable completed-plan snapshot. */
  const [recovered, setRecovered] = useState(false);
  /** The scan that came back with a recovered plan, until a live one replaces it. */
  const [recoveredScan, setRecoveredScan] = useState<AnalysisResult | null>(null);
  const [recoveryEvidence, setRecoveryEvidence] = useState<PlanRecoveryResponse | null>(null);
  const [persistenceState, setPersistenceState] = useState<PlanPersistenceState>("idle");
  const [persistenceError, setPersistenceError] = useState<string | null>(null);
  const [persistenceAttempt, setPersistenceAttempt] = useState(0);
  const [recoveryFailure, setRecoveryFailure] = useState<PlanRecoveryFailure | null>(null);
  /** Bumped by anything that replaces the plan, so a late recovery is ignored. */
  const recoveryAttemptRef = useRef(0);
  const onPlanScopeRef = useRef(onPlanScope);
  useEffect(() => {
    onPlanScopeRef.current = onPlanScope;
  }, [onPlanScope]);
  // Guard so we handle the terminal status exactly once.
  const handledRef = useRef(false);
  const releaseLoaderRef = useRef<(() => void) | null>(null);
  const lastEventSequenceRef = useRef(0);
  // Same contract as `useAnalysis.runAnalysis`: starting the task and finishing
  // it are different moments, and a caller chaining work after the dry run has
  // to await the second one.
  const settleRef = useRef<((result: PreviewResult | null) => void) | null>(null);

  // localStorage owns only a compact pointer. The backend owns the frozen plan,
  // the exact rendered snapshot, all fingerprints, and Review's durable state.
  // A large library therefore cannot silently overflow browser storage and
  // leave the UI pretending that restart recovery is available.
  const recoverPlan = useCallback(async (timeoutMs?: number): Promise<void> => {
    const attempt = ++recoveryAttemptRef.current;
    const translate = recoveryTranslateRef.current;
    const storedPlan = readStoredPlan();
    if (storedPlan === null) {
      setRecoveryFailure(null);
      setRehydrated(true);
      return;
    }
    setPersistenceState("saving");
    setPersistenceError(null);
    setRecoveryFailure((current) => (current === null ? null : { ...current, retrying: true }));
    /** Only a refusal that names this plan as gone may cost the user the plan. */
    const refuse = (refusal: PlanRecoveryRefusal, message: string) => {
      if (refusal === "gone") forgetCompletedPlan();
      setRecoveryFailure({ message, refusal, retrying: false });
      setPersistenceState("error");
      setPersistenceError(message);
    };
    try {
      const liveRecovery = await api.recoverSortPlan(storedPlan.planId, timeoutMs);
      if (attempt !== recoveryAttemptRef.current) return;
      const liveResult = liveRecovery.preview_result;
      if (
        liveRecovery.plan_id !== storedPlan.planId ||
        liveRecovery.config_fingerprint !== storedPlan.configFingerprint ||
        liveResult.plan_id !== storedPlan.planId ||
        liveResult.config_fingerprint !== storedPlan.configFingerprint
      ) {
        refuse("gone", translate("review.persistence.stale"));
      } else {
        onPlanScopeRef.current?.(recoveredExclusions(liveResult));
        setRecoveryFailure(null);
        setRecoveryEvidence(liveRecovery);
        setRecovered(true);
        setRecoveredScan(storedPlan.analysis);
        setResult(liveResult);
        setPersistenceState("saved");
        setGeneration((current) => current + 1);
      }
    } catch (cause) {
      if (attempt !== recoveryAttemptRef.current) return;
      const refusal = planRecoveryRefusal(cause);
      refuse(
        refusal,
        extractErrorMessage(
          cause,
          translate(
            refusal === "gone"
              ? "review.persistence.recoveryFailed"
              : "review.persistence.recoveryUnavailable",
          ),
        ).message,
      );
    }
    setRehydrated(true);
  }, []);

  useEffect(() => {
    void recoverPlan();
    return () => {
      recoveryAttemptRef.current += 1;
    };
  }, [recoverPlan]);

  const retryRecovery = useCallback(
    () => void recoverPlan(RECOVERY_RETRY_TIMEOUT_MS),
    [recoverPlan],
  );

  /** Something else is becoming the current plan; the saved one no longer is. */
  const abandonRecovery = useCallback(() => {
    recoveryAttemptRef.current += 1;
    setRecoveryFailure(null);
    setRehydrated(true);
  }, []);

  useEffect(() => {
    if (!rehydrated) return;
    if (result === null) {
      // The saved plan could not be checked, which says nothing about the plan.
      if (recoveryFailure !== null && recoveryFailure.refusal !== "gone") return;
      forgetCompletedPlan();
      // Rehydration also reaches this branch after a failed/stale recovery.
      // Keep that actionable error visible; explicit clear/new-run paths reset
      // persistence themselves.
      setPersistenceState((current) => (current === "error" ? current : "idle"));
      return;
    }
    const persist = () => {
      const stored: StoredCompletedPlan = {
        schemaVersion: 3,
        planId: result.plan_id,
        configFingerprint: result.config_fingerprint,
        analysis: scan ?? recoveredScan,
      };
      if (!writeStored(COMPLETED_PLAN_KEY, JSON.stringify(stored))) {
        setPersistenceState("error");
        setPersistenceError(t("review.persistence.pointerFailed"));
        return;
      }
      setPersistenceState("saved");
      setPersistenceError(null);
    };
    setPersistenceState("saving");
    setPersistenceError(null);
    // A completed preview is returned only after PreviewService has durably
    // written the frozen plan and this exact snapshot. Calling recovery here
    // used to hash the complete destination a second time before Review could
    // proceed. Full freshness validation belongs at restart recovery and live
    // execution; the new-plan path only needs to store its compact pointer.
    if (recoveryEvidence === null) {
      persist();
      return;
    }
    if (
      recoveryEvidence.plan_id !== result.plan_id ||
      recoveryEvidence.config_fingerprint !== result.config_fingerprint ||
      recoveryEvidence.preview_result.plan_id !== result.plan_id ||
      recoveryEvidence.preview_result.config_fingerprint !== result.config_fingerprint
    ) {
      setPersistenceState("error");
      setPersistenceError(t("review.persistence.stale"));
      return;
    }
    persist();
  }, [
    persistenceAttempt,
    recoveredScan,
    recoveryEvidence,
    recoveryFailure,
    rehydrated,
    result,
    scan,
    t,
  ]);

  const retryPersistence = useCallback(() => {
    setPersistenceAttempt((current) => current + 1);
  }, []);

  const settle = useCallback((value: PreviewResult | null) => {
    settleRef.current?.(value);
    settleRef.current = null;
  }, []);

  const releaseLoader = useCallback(() => {
    releaseLoaderRef.current?.();
    releaseLoaderRef.current = null;
  }, []);

  const isPolling = !!taskId && loading;

  const { track, pollDelay } = usePollBackoff();
  const { data: status, error: statusError } = useQuery({
    queryKey: ["preview", taskId],
    queryFn: () =>
      taskId ? track(api.getPreviewStatus(taskId, lastEventSequenceRef.current)) : null,
    enabled: isPolling,
    refetchInterval: isPolling ? () => pollDelay(500) : false,
    retry: false,
  });
  /** Status cannot be read right now; the preview itself is still assumed to run. */
  const connectionLost = loading && isStatusUnavailable(statusError);

  // Count up elapsed seconds while loading (fallback label before total is known)
  useEffect(() => {
    if (!loading) {
      setElapsed(0);
      return;
    }
    const id = setInterval(() => setElapsed((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, [loading]);

  // React to terminal statuses
  useEffect(() => {
    if (!status || handledRef.current) return;
    lastEventSequenceRef.current = Math.max(
      lastEventSequenceRef.current,
      status.last_event_sequence,
    );

    if (status.status === "completed") {
      handledRef.current = true;
      setLoading(false);
      setCancelled(false);
      setError(null);
      releaseLoader();
      if (status.result) {
        onPlanScopeRef.current?.(recoveredExclusions(status.result));
        setRecovered(false);
        setResult(status.result);
        setGeneration((current) => current + 1);
      } else setError({ message: t("preview.noResult"), code: "PREVIEW_NO_RESULT" });
      settle(status.result ?? null);
    } else if (status.status === "failed") {
      handledRef.current = true;
      setLoading(false);
      releaseLoader();
      setError({
        message: userFacingError(status.failure?.message ?? status.error ?? t("preview.failed")),
        code: status.failure?.code ?? "PREVIEW_FAILED",
      });
      settle(null);
    } else if (status.status === "cancelled") {
      handledRef.current = true;
      setLoading(false);
      setError(null);
      releaseLoader();
      setCancelled(true);
      settle(null);
    }
  }, [status, releaseLoader, settle, t]);

  useEffect(() => {
    // The backend works on while it cannot be reached, so only an answer that
    // it does not know this task ends the wait.
    if (!statusError || isStatusUnavailable(statusError) || handledRef.current) return;
    handledRef.current = true;
    setLoading(false);
    releaseLoader();
    const extracted = extractErrorMessage(statusError, t("preview.statusFailed"));
    setError({ ...extracted, code: extracted.code ?? "PREVIEW_STATUS_UNAVAILABLE" });
    settle(null);
  }, [statusError, releaseLoader, settle, t]);

  useEffect(
    () => () => {
      releaseLoader();
      settle(null);
    },
    [releaseLoader, settle],
  );

  const generatePreview = useCallback(
    async (excludedRoots: string[] = []): Promise<PreviewResult | null> => {
      settle(null);
      abandonRecovery();
      // Clear the old task id *before* setting loading so the stale query key
      // (`["preview", oldId]`) is never polled during the async startPreview call.
      setTaskId(null);
      void queryClient.removeQueries({ queryKey: ["preview"] });
      setError(null);
      setCancelled(false);
      setResult(null);
      setRecovered(false);
      setRecoveredScan(null);
      setRecoveryEvidence(null);
      setPersistenceState("idle");
      setPersistenceError(null);
      setElapsed(0);
      handledRef.current = false;
      lastEventSequenceRef.current = 0;
      releaseLoader();
      releaseLoaderRef.current = api.beginOperation();
      setLoading(true);
      const settled = new Promise<PreviewResult | null>((resolve) => {
        settleRef.current = resolve;
      });
      try {
        const id = await api.startPreview(excludedRoots);
        setTaskId(id);
      } catch (err) {
        handledRef.current = true;
        releaseLoader();
        const extracted = extractErrorMessage(err, t("preview.failed"));
        setError({ ...extracted, code: extracted.code ?? "PREVIEW_START_FAILED" });
        setLoading(false);
        settle(null);
      }
      return settled;
    },
    [abandonRecovery, queryClient, releaseLoader, settle, t],
  );

  const clear = useCallback(() => {
    abandonRecovery();
    setResult(null);
    setRecovered(false);
    setRecoveredScan(null);
    setRecoveryEvidence(null);
    setPersistenceState("idle");
    setPersistenceError(null);
    setError(null);
    setCancelled(false);
    setElapsed(0);
    setTaskId(null);
    setLoading(false);
    handledRef.current = false;
    lastEventSequenceRef.current = 0;
    releaseLoader();
    settle(null);
    void queryClient.removeQueries({ queryKey: ["preview"] });
    forgetCompletedPlan();
  }, [abandonRecovery, queryClient, releaseLoader, settle]);

  const resumePreview = useCallback(
    (activeTaskId: string) => {
      if (taskId === activeTaskId && loading) return;
      settle(null);
      abandonRecovery();
      setResult(null);
      setRecovered(false);
      setRecoveredScan(null);
      setRecoveryEvidence(null);
      setError(null);
      setCancelled(false);
      setElapsed(0);
      handledRef.current = false;
      lastEventSequenceRef.current = 0;
      releaseLoader();
      releaseLoaderRef.current = api.beginOperation();
      setTaskId(activeTaskId);
      setLoading(true);
    },
    [abandonRecovery, loading, releaseLoader, settle, taskId],
  );

  const cancelPreview = useCallback(async () => {
    if (taskId) {
      try {
        await api.cancelPreview(taskId);
        // Keep polling until the worker observes the request and reports the
        // terminal cancelled state; that is also when the global loader ends.
        return;
      } catch (cancelError) {
        const extracted = extractErrorMessage(cancelError, t("preview.cancelFailed"));
        setError({ ...extracted, code: extracted.code ?? "PREVIEW_CANCEL_FAILED" });
      }
    }
  }, [taskId, t]);

  // Live progress only while the run is in flight.
  const progress: TaskProgress | null = loading ? (status?.progress ?? null) : null;

  return {
    taskId,
    generation,
    loading,
    error,
    cancelled,
    result,
    elapsed,
    progress,
    statusSettled: status !== undefined || Boolean(statusError),
    connectionLost,
    rehydrated,
    recovered,
    recoveredScan,
    recoveryEvidence,
    recoveryFailure,
    retryRecovery,
    persistenceState,
    persistenceError,
    retryPersistence,
    generatePreview,
    resumePreview,
    cancelPreview,
    clear,
  };
}
