/**
 * The application: one window, four screens, one primary action at a time.
 *
 * This file owns the wiring — server state, the folder list, the run — and
 * nothing about presentation. Each screen is handed exactly the data it draws
 * and exactly the callbacks it can fire, which is what keeps "can I press
 * Execute?" answerable in one place (`stageModel`) rather than in four.
 *
 * The one flow decision that lives here: Configure's primary action runs the
 * scan and the dry run, then moves to Review. Review is the plan, so there is
 * nothing to review until that has happened, and making the user press "scan"
 * and then "preview" as two separate acts was asking them to know why.
 */

import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQuery } from "@tanstack/react-query";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import { FolderBrowserDialog } from "@/components/FolderBrowserDialog";
import { isRunning, preflight } from "@/lib/operationCenter";
import { ExecutePreflight, OperationCenter } from "@/components/OperationCenter";
import { PlanRecoveryNotice } from "@/components/PlanRecoveryNotice";
import { RecoveryNotices } from "@/components/RecoveryBanner";
import { StageShell, type StageNav } from "@/components/StageShell";
import { StateView } from "@/components/StateView";
import { UpdateBanner } from "@/components/UpdateBanner";
import { StageStepper } from "@/components/shell/StageStepper";
import { StageFooter } from "@/components/shell/StageFooter";
import { StartupScreen } from "@/components/shell/StartupScreen";
import { TitleBar, type BackendState } from "@/components/shell/TitleBar";
import { ConfigureScreen } from "@/components/screens/ConfigureScreen";
import { ExecuteScreen } from "@/components/screens/ExecuteScreen";
import { SetupScreen } from "@/components/screens/SetupScreen";
import { RecipeScreen } from "@/components/screens/RecipeScreen";
import { ReviewPlanLifecycle } from "@/components/screens/ReviewPlanLifecycle";
import { ScreenHeader } from "@/components/screens/ScreenHeader";
import { RunLog } from "@/components/screens/RunLog";
import { SourcesScreen } from "@/components/screens/SourcesScreen";
import { Button } from "@/components/ui/button";
import { useToast } from "@/context/toast-context";
import { useAnalysis } from "@/hooks/useAnalysis";

import { planImpactFingerprint, usePlanImpact, useReviewedItems } from "@/hooks/usePlanImpact";
import { useConfig } from "@/hooks/useConfig";
import { useGlobalLoader } from "@/hooks/useGlobalLoader";
import { useInitialProgressRestoration } from "@/hooks/useInitialProgressRestoration";
import { useReviewDurability } from "@/hooks/useReviewDurability";
import { useLogs } from "@/hooks/useLogs";
import { useRecipes } from "@/hooks/useRecipes";
import { useRootFolders } from "@/hooks/useRootFolders";
import { useRootProbes } from "@/hooks/useRootProbes";
import { usePreview } from "@/hooks/usePreview";
import { useSorting } from "@/hooks/useSorting";
import { useStartupProgress } from "@/hooks/useStartupProgress";
import { useStartupRecovery } from "@/hooks/useStartupRecovery";
import { useTheme } from "@/hooks/useTheme";
import { useUpdateCheck } from "@/hooks/useUpdateCheck";
import { useI18n } from "@/i18n/I18nContext";
import { requestedCapabilities, splitValidation } from "@/lib/configGates";
import type { CarriedReview } from "@/lib/carriedReview";
import { sampleFiles } from "@/lib/configSummary";
import { extractErrorMessage } from "@/lib/errorUtils";
import {
  EMPTY_RUN_DECISIONS,
  sameReviewedSets,
  type ReviewDecisionUpdate,
  type RunDecisions,
} from "@/lib/runDecisions";
import { activeCards, blockingConflicts, rootCards, validateRoots } from "@/lib/sourcesStage";
import {
  readiness,
  stageComplete,
  type StageInputs,
  type StageKey,
  type StageState,
} from "@/lib/stageModel";
import { isTauri } from "@/lib/utils";
import { invalidationForConfigPatch } from "@/lib/workflowInvalidation";
import {
  knownFreeBytes,
  operationSummaries,
  type OperationSummary,
  type PreflightInput,
} from "@/lib/operationCenter";
import { api, type PlanReviewState } from "@/services/api";
import type { Config, ConfigIssue } from "@/types/api";

const HistoryPanel = lazy(() =>
  import("@/components/HistoryPanel").then((module) => ({ default: module.HistoryPanel })),
);
/**
 * Review is the largest screen in the app — the browse pane, the resolve queue,
 * the comparison modal and the media viewer between them are most of the
 * bundle — and it is unreachable until a plan exists. Splitting it keeps that
 * weight out of the first paint, which happens on the Sources screen.
 */
const ReviewScreen = lazy(() =>
  import("@/components/screens/ReviewScreen").then((module) => ({ default: module.ReviewScreen })),
);
const FinishedRun = lazy(() =>
  import("@/components/screens/FinishedRun").then((module) => ({ default: module.FinishedRun })),
);

export default function MainPage({ onReady }: { onReady?: () => void }) {
  const { toast } = useToast();
  const { theme, toggle: toggleTheme } = useTheme();
  const {
    config,
    error: configError,
    validationErrors,
    updateConfig,
    saveError,
    retrySave,
    settleConfig,
  } = useConfig();
  const { setLocale, locale, t, tCount } = useI18n();

  const [historyOpen, setHistoryOpen] = useState(false);
  const [cancelConfirmOpen, setCancelConfirmOpen] = useState(false);
  const [acknowledgedImpact, setAcknowledgedImpact] = useState<string | null>(null);
  const [excludedForRun, setExcludedForRun] = useState<string[]>([]);
  const [stage, setStage] = useState<StageState["stage"]>("sources");
  const [requestedStage, setRequestedStage] = useState<StageState["stage"] | null>(null);
  const [pendingSettingAnchor, setPendingSettingAnchor] = useState<string | null>(null);
  const [adjustingSettings, setAdjustingSettings] = useState(false);
  // What Review decided for this run. Lifted here so Execute sends it, and so
  // the preflight can ask the plan what those decisions leave.
  const [runDecisions, setRunDecisions] = useState<RunDecisions>(EMPTY_RUN_DECISIONS);
  // The answers themselves outlive the plan they were given on.
  const reviewCarry = useRef<CarriedReview | null>(null);

  const analysis = useAnalysis();
  const adoptPlanScope = useCallback((excludedRoots: string[]) => {
    setExcludedForRun((current) =>
      current.length === excludedRoots.length &&
      current.every((rootId, index) => rootId === excludedRoots[index])
        ? current
        : excludedRoots,
    );
  }, []);
  const preview = usePreview(analysis.result, adoptPlanScope);
  // A restored plan brings its scan back with it. Everything that asks "has
  // this been scanned?" reads the same answer, so the stepper cannot say a
  // stage is complete while the screen behind it says nothing was scanned.
  const scan = analysis.result ?? preview.recoveredScan;
  const sorting = useSorting();
  const loaderActive = useGlobalLoader();
  const { logs, clear: clearLogs } = useLogs();
  const { data: updateInfo } = useUpdateCheck(config?.update_check_enabled === true);

  const { data: health, isError: healthError } = useQuery({
    queryKey: ["health"],
    queryFn: () => api.health(),
    refetchInterval: 10_000,
    retry: 3,
  });
  const { data: historyMeta } = useQuery({
    queryKey: ["reports", 1, 0],
    queryFn: () => api.listReports(1, 0),
    enabled: health?.status === "ok",
    staleTime: 30_000,
  });
  const startupRecovery = useStartupRecovery(health?.status === "ok");
  const { diagnostics, diagnosticsError, recoveryOperations, workBlocked, recoveryReason } =
    startupRecovery;

  useEffect(() => {
    setAcknowledgedImpact(null);
    if (preview.result !== null && preview.recovered) {
      setRequestedStage("review");
    }
  }, [preview.recovered, preview.result]);

  const scanned = scan !== null && analysis.error === null;
  const planned = preview.result !== null && preview.error === null;
  const isSorting = sorting.status === "running" || sorting.status === "pending";
  const activeTask = diagnostics?.active_task ?? null;
  const externalTaskActive =
    activeTask !== null && !["analysis", "preview", "sort"].includes(activeTask.operation_kind);
  const isAnyRunning = analysis.loading || preview.loading || isSorting || externalTaskActive;
  const initialProgressRestored = useInitialProgressRestoration({
    diagnosticsReady: diagnostics !== undefined,
    activeTask,
    analysis,
    preview,
    sorting,
    onRecoveredStage: setRequestedStage,
  });

  const configuredCards = useMemo(
    () => rootCards(config, scanned, scan?.by_root),
    [config, scan?.by_root, scanned],
  );
  // The probe is the authority on whether a folder is usable; the scan only
  // knows what it saw last time it ran.
  const probes = useRootProbes(configuredCards);
  const cards = useMemo(
    () => configuredCards.map((card) => ({ ...card, state: probes[card.rootId] ?? card.state })),
    [configuredCards, probes],
  );

  // ── Configuration ──────────────────────────────────────────────────────────

  const planExists = preview.result !== null;

  // The Configure previews are drawn with the user's own files once a dry run
  // has produced any. A scan reports totals but no filenames, so the dry run is
  // the first moment real names exist.
  const configureSamples = useMemo(
    () => sampleFiles(preview.result?.items ?? []),
    [preview.result?.items],
  );

  /** Invalidate only artifacts downstream of a still-valid scan. */
  const discardPlan = useCallback(() => {
    preview.clear();
    setRunDecisions(EMPTY_RUN_DECISIONS);
    setAcknowledgedImpact(null);
  }, [preview]);

  /** Source scope and traversal changes also invalidate the scan itself. */
  const discardScan = useCallback(() => {
    analysis.clear();
    discardPlan();
  }, [analysis, discardPlan]);

  const handleConfigSave = useCallback(
    (patch: Partial<Config>) => {
      const invalidation = invalidationForConfigPatch(patch);
      if (invalidation === "scan") discardScan();
      else if (invalidation === "preview") discardPlan();
      updateConfig(patch);
    },
    [discardPlan, discardScan, updateConfig],
  );

  const onPickerFailed = useCallback(
    () => toast(t("sources.folderPickerFailed"), "error"),
    [t, toast],
  );
  const { changeRoots, requestFolder, removeFolder, folderBrowser } = useRootFolders({
    config,
    cards,
    saveConfig: handleConfigSave,
    onPickerFailed,
  });

  // ── Recipes ────────────────────────────────────────────────────────────────

  const { savedRecipes, saveRecipe, deleteRecipe } = useRecipes({
    enabled: health?.status === "ok",
    onSaved: (name) => toast(t("recipes.saved", { name }), "success"),
    onDeleteFailed: () => toast(t("recipes.deleteFailed"), "error"),
  });

  // ── Gates ──────────────────────────────────────────────────────────────────

  /** A validation issue as the one sentence the user reads. */
  const issueText = useCallback(
    (issue: ConfigIssue) => t(issue.message_key, issue.params, issue.message),
    [t],
  );

  // Two gates, not one. A folder problem stops the flow at Sources, where it can
  // be fixed; a settings problem stops it at Configure, for the same reason.
  // Reporting either as the other is how somebody ends up on a screen that says
  // to choose folders they have already chosen.
  const { roots: rootIssues, settings: settingIssues } = useMemo(
    () => splitValidation(validationErrors),
    [validationErrors],
  );
  const activeRootCards = useMemo(
    () => activeCards(cards, excludedForRun),
    [cards, excludedForRun],
  );
  const rootConflicts = useMemo(() => validateRoots(activeRootCards), [activeRootCards]);
  // The client-side conflict is named first: it is computed from the cards on
  // screen, so it is both more specific and never a round-trip behind them.
  const rootBlocker = blockingConflicts(rootConflicts)[0];
  // Saved-profile validation still sees roots deliberately omitted from this
  // run. Once scope is narrowed, active-card validation and the scoped backend
  // operation are authoritative; otherwise an offline skipped drive would keep
  // blocking the very escape hatch intended for it.
  const rootIssue = excludedForRun.length === 0 ? (rootIssues[0] ?? null) : null;
  const settingIssue = settingIssues[0] ?? null;
  const rootsReady = !rootBlocker && rootIssue === null;

  // ── The run ────────────────────────────────────────────────────────────────

  /**
   * Scan and plan in one act, then hand back whether there is a plan.
   *
   * Splitting these into two buttons made the user responsible for knowing that
   * a dry run needs a fresh index. It does; that is our problem, not theirs.
   *
   * Both steps are awaited to *completion*, not to "started": the backend runs
   * one operation at a time and rejects the second with a 409. Starting the dry
   * run the moment the scan had been queued meant the button did nothing at all
   * on a fast scan, silently, which is the worst version of that.
   */
  const planningRef = useRef(false);
  // Read after the settings settled: a change saved meanwhile discards the scan.
  const scanRef = useRef(scan);
  useEffect(() => {
    scanRef.current = scan;
  }, [scan]);
  const buildPlan = useCallback(async (): Promise<boolean> => {
    if (workBlocked) {
      toast(recoveryReason ?? t("stage.recovery.blocked"), "warning");
      return false;
    }
    // Whichever gate is closed, the toast says which one — the backend would
    // refuse the plan for exactly this reason, and repeating a generic folder
    // warning for a settings problem sends the user to the wrong screen.
    if (rootBlocker) {
      toast(
        t(`sources.conflict.${rootBlocker.kind}`, rootBlocker.params, rootBlocker.message),
        "warning",
      );
      return false;
    }
    if (planningRef.current) return false;
    planningRef.current = true;
    try {
      const issues = await settleConfig();
      if (issues === null) {
        toast(t("config.unsavedBlocksPlan"), "error");
        return false;
      }
      const current = splitValidation(issues);
      const blocker = (excludedForRun.length === 0 && current.roots[0]) || current.settings[0];
      if (blocker) {
        toast(issueText(blocker), "warning");
        return false;
      }
    } finally {
      planningRef.current = false;
    }
    if (scanRef.current === null) {
      preview.clear();
      // A failure or cancellation is surfaced on Review; pressing on would
      // plan on nothing.
      if (!(await analysis.runAnalysis(excludedForRun))) return false;
    }
    setRunDecisions(EMPTY_RUN_DECISIONS);
    return (await preview.generatePreview(excludedForRun)) !== null;
  }, [
    analysis,
    excludedForRun,
    issueText,
    preview,
    workBlocked,
    recoveryReason,
    rootBlocker,
    settleConfig,
    t,
    toast,
  ]);

  const cancellableOperation = analysis.loading
    ? "analysis"
    : preview.loading
      ? "preview"
      : isSorting
        ? "sort"
        : null;

  const cancelCurrent = async () => {
    setCancelConfirmOpen(false);
    if (cancellableOperation === "analysis") await analysis.cancelAnalysis();
    if (cancellableOperation === "preview") await preview.cancelPreview();
    if (cancellableOperation === "sort") await sorting.cancelSorting();
  };

  /**
   * Put the application back at Sources, ready for a second run.
   *
   * Clears everything scoped to the finished run — the report, the analysis,
   * the preview and Review's decisions — and leaves configuration alone. A
   * fresh run therefore requires a fresh preview, which is what the stage gates
   * already enforce once the plan is gone.
   */
  const startNewRun = useCallback(() => {
    sorting.clearReport();
    analysis.clear();
    preview.clear();
    reviewCarry.current = null;
    setExcludedForRun([]);
    setRunDecisions(EMPTY_RUN_DECISIONS);
    setAcknowledgedImpact(null);
    setRequestedStage("sources");
  }, [analysis, preview, sorting]);

  // ── Stage wiring ───────────────────────────────────────────────────────────

  const reviewStateDurable = useReviewDurability(
    preview.persistenceState,
    runDecisions.persistenceState,
  );

  // Both objects are read by `StageShell` from an effect and a memo, so their
  // identity is load-bearing: rebuilding them every render re-ran reconciliation
  // on every render, which is a re-render loop, not a re-render.
  const stageInputs = useMemo<StageInputs>(
    () => ({
      rootsReady,
      rootsReason: rootBlocker
        ? t(`sources.conflict.${rootBlocker.kind}`, rootBlocker.params, rootBlocker.message)
        : rootIssue
          ? issueText(rootIssue)
          : null,
      scanned,
      planned,
      plannedReason: t("stage.gate.plan"),
      // What the reader decided, and nothing about whether a save is in flight.
      duplicateReviewReady:
        runDecisions.planId === preview.result?.plan_id && runDecisions.outstandingSets === 0,
      reviewStateDurable,
      duplicateReviewReason:
        preview.persistenceState === "error" || runDecisions.persistenceState === "error"
          ? t("stage.gate.reviewPersistence")
          : runDecisions.planId !== preview.result?.plan_id ||
              runDecisions.outstandingSets === null ||
              !reviewStateDurable
            ? t("stage.gate.duplicateLoading")
            : tCount("stage.gate.duplicates", runDecisions.outstandingSets),
      executionActive: isSorting || activeTask?.operation_kind === "sort",
      blocked: workBlocked,
      blockedReason: recoveryReason,
    }),
    [
      issueText,
      activeTask?.operation_kind,
      isSorting,
      planned,
      workBlocked,
      recoveryReason,
      rootBlocker,
      rootIssue,
      rootsReady,
      reviewStateDurable,
      runDecisions.outstandingSets,
      runDecisions.persistenceState,
      runDecisions.planId,
      scanned,
      t,
      tCount,
      preview.result?.plan_id,
      preview.persistenceState,
    ],
  );

  const stageKey = useMemo<StageKey>(
    () => ({
      profileId: config?.library_profile.profile_id ?? "",
      catalogGeneration: scanned ? analysis.generation : 0,
      planVersion: planned ? preview.generation : 0,
      taskId: sorting.taskId ?? preview.taskId ?? analysis.taskId,
    }),
    [
      analysis.generation,
      analysis.taskId,
      config?.library_profile.profile_id,
      planned,
      preview.generation,
      preview.taskId,
      scanned,
      sorting.taskId,
    ],
  );

  // The preflight asks the scoped plan for exactly what will happen after the
  // duplicate confirmations on Review.
  const runImpact = usePlanImpact(
    preview.result?.plan_id,
    excludedForRun,
    runDecisions.reviewedSets,
  );
  const plannedItems = useReviewedItems(preview.result, runDecisions.reviewedSets);
  const impactFingerprint = planImpactFingerprint(excludedForRun, runDecisions.reviewedSets);
  const impactAcknowledged = acknowledgedImpact === impactFingerprint;
  const impact = runImpact.isSuccess ? runImpact.data : undefined;

  const preflightInput: PreflightInput = {
    impactState: runImpact.isError ? "error" : runImpact.isSuccess ? "ready" : "loading",
    actionableGroups: impact?.actionable_groups ?? 0,
    quarantineCount: impact?.quarantine_count ?? 0,
    quarantineBytes: impact?.quarantine_bytes ?? 0,
    copyCount: impact?.copy_count ?? 0,
    moveCount: impact?.move_count ?? 0,
    skipCount: impact?.skip_count ?? 0,
    referenceFolders: activeRootCards.filter((card) => card.role === "reference").length,
    sourceMutations: impact?.source_mutations ?? 0,
    acknowledgedSourceMutations: impactAcknowledged,
    unresolvedFiles: impact?.unresolved_count ?? 0,
    freeBytes: knownFreeBytes(analysis.result?.disk_space),
    requiredBytes: impact?.required_bytes ?? null,
    conversionWithoutOriginals: impact?.conversion_without_originals ?? 0,
    companionsLeftInPlace: impact?.companions_left_in_place ?? 0,
    embeddedTagCount: impact?.embedded_tag_count ?? 0,
    rewritesContents: config
      ? requestedCapabilities({ ...config, embed_tags_in_files: false }).length > 0
      : false,
  };
  // The same answer the run screen shows, so its button and this guard agree.
  const runCheck = preflight(preflightInput);
  const decisionsSaved =
    runDecisions.persistenceState === "saved" && preview.persistenceState === "saved";
  const runAllowed = runCheck.executable && decisionsSaved;

  const startRun = useCallback(() => {
    if (
      !runImpact.isSuccess ||
      !runAllowed ||
      runDecisions.planId !== preview.result?.plan_id ||
      runDecisions.outstandingSets !== 0
    ) {
      return;
    }
    clearLogs();
    void sorting.startSorting(false, preview.result?.config_fingerprint, preview.result?.plan_id, {
      excludedRoots: excludedForRun,
      reviewedSets: runDecisions.reviewedSets,
      reviewedTags: runDecisions.reviewedTags,
    });
  }, [
    clearLogs,
    excludedForRun,
    runAllowed,
    preview.result,
    runDecisions,
    runImpact.isSuccess,
    sorting,
  ]);

  /**
   * A refused impact is a refused decision, and it has to say so here.
   *
   * The backend rejects a keeper that cannot stand in for the copies it
   * replaces — different companion files, most often — and this query was the
   * only thing asking. Its error was never read, so the refusal was silent and
   * the figures below quietly fell back to the pre-decision impact: the one
   * screen whose job is "exactly what will happen" then showed a number for a
   * run that would not happen. Execute re-validates and would still refuse, so
   * nothing unsafe could run; the user just found out several screens later.
   */
  const impactError = runImpact.error;
  useEffect(() => {
    if (impactError === null) return;
    toast(extractErrorMessage(impactError, t("review.impactRefused")).message, "warning");
  }, [impactError, t, toast]);

  // A stable publication boundary prevents an effect/render feedback loop.
  // Keep the draft with its plan when navigation unmounts Review.
  const publishRunDecisions = useCallback(
    (decisions: ReviewDecisionUpdate) => {
      const planId = preview.result?.plan_id ?? null;
      setRunDecisions((current) =>
        current.planId === planId &&
        current.outstandingSets === decisions.outstandingSets &&
        current.proposedSets === decisions.proposedSets &&
        current.undecidedSets === decisions.undecidedSets &&
        current.persistenceState === decisions.persistenceState &&
        current.persistenceError === decisions.persistenceError &&
        current.reviewState === decisions.reviewState &&
        current.reviewedTags === decisions.reviewedTags &&
        sameReviewedSets(current.reviewedSets, decisions.reviewedSets)
          ? current
          : { ...decisions, planId },
      );
    },
    [preview.result?.plan_id],
  );

  /** Review was left while it saved. Only the very state it saved is settled. */
  const settleReviewSave = useCallback((state: PlanReviewState, error: string | null) => {
    setRunDecisions((current) =>
      current.reviewState === state && current.persistenceState === "saving"
        ? {
            ...current,
            persistenceState: error === null ? "saved" : "error",
            persistenceError: error,
          }
        : current,
    );
  }, []);

  /** Open Configure and focus a named setting row once it has mounted. */
  const openSetting = useCallback((anchorId: string, nav: StageNav) => {
    setAdjustingSettings(true);
    setPendingSettingAnchor(anchorId);
    nav.go("configure");
  }, []);

  useEffect(() => {
    if (stage !== "configure" || !pendingSettingAnchor) return;
    const id = window.setTimeout(() => {
      document.getElementById(pendingSettingAnchor)?.scrollIntoView({
        behavior: "smooth",
        block: "center",
      });
      setPendingSettingAnchor(null);
    }, 80);
    return () => window.clearTimeout(id);
  }, [pendingSettingAnchor, stage]);

  const backendState: BackendState =
    health?.status === "ok" ? "ready" : healthError ? "lost" : "connecting";

  const startup = useStartupProgress({
    configReady: config !== undefined,
    configFailed: Boolean(configError),
    backendReady: health?.status === "ok",
    backendFailed: Boolean(healthError),
    restoreReady: initialProgressRestored,
    restoreFailed: diagnostics === undefined && diagnosticsError,
  });

  useEffect(() => {
    if (startup.started) onReady?.();
  }, [onReady, startup.started]);

  // Reports provide completed runs; diagnostics provides the one task that may
  // still be running. Combining them makes the operation center available from
  // every workflow stage instead of only from Execute.
  const operations = useMemo<OperationSummary[]>(
    () => operationSummaries(historyMeta?.operations ?? [], activeTask, recoveryOperations),
    [activeTask, historyMeta?.operations, recoveryOperations],
  );

  // Diagnostics are polled and lag behind; work this window saw finish is over.
  const activeOperation = isAnyRunning && operations.some(isRunning);
  const titleBar = (steps: ReactNode) => (
    <TitleBar
      backend={backendState}
      version={health?.version ?? null}
      theme={theme}
      onToggleTheme={toggleTheme}
      locale={locale}
      onLocaleChange={setLocale}
      onOpenHistory={() => {
        // The shell unmounts behind History; come back to the same step.
        setRequestedStage(stage);
        setHistoryOpen((open) => !open);
      }}
      historyOpen={historyOpen}
      historyNotice={
        recoveryOperations.length > 0
          ? t("operations.needsAttention")
          : activeOperation
            ? t("app.runInProgress")
            : null
      }
      busy={isAnyRunning || loaderActive}
    >
      {steps}
    </TitleBar>
  );

  const saveFailure = saveError ? extractErrorMessage(saveError, t("config.saveFailedHelp")) : null;

  const banners = (
    <>
      <RecoveryNotices recovery={startupRecovery} onOpenReport={() => setHistoryOpen(true)} />
      {preview.recoveryFailure && (
        <PlanRecoveryNotice failure={preview.recoveryFailure} onRetry={preview.retryRecovery} />
      )}
      {updateInfo?.update_available && <UpdateBanner info={updateInfo} />}
      {healthError && (
        <StateView
          variant="error"
          compact
          title={isTauri ? t("backend.lost") : t("backend.browserLost")}
          action={
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-panel border border-current px-3 py-1 text-xs"
            >
              {t("app.reload")}
            </button>
          }
        />
      )}
      {!healthError &&
        (analysis.connectionLost || preview.connectionLost || sorting.connectionLost) && (
          <StateView
            variant="stale-derived"
            compact
            title={t("backend.statusLost")}
            detail={t("backend.statusLostHelp")}
          />
        )}
      {saveFailure && (
        <StateView
          variant="error"
          compact
          title={t("config.saveFailed")}
          detail={saveFailure.message}
          code={saveFailure.code}
          onRetry={retrySave}
        />
      )}
      {externalTaskActive && (
        <StateView variant="loading" compact title={t("app.activeBackgroundTask")} />
      )}
    </>
  );

  // ── Starting ───────────────────────────────────────────────────────────────

  // Placed after every hook, alongside the History branch, so the hook order is
  // identical on the first render and on the thousandth.
  if (!startup.started) {
    return (
      <StartupScreen
        steps={startup.steps}
        failure={startup.failure}
        onRetry={() => window.location.reload()}
      />
    );
  }

  // ── History is a separate place, not a stage ───────────────────────────────

  if (historyOpen) {
    return (
      <div className="flex h-screen flex-col overflow-hidden bg-background">
        {titleBar(
          <StageStepper
            current={null}
            gate={(candidate) => readiness(candidate, stageInputs)}
            complete={(candidate) => stageComplete(candidate, stageInputs, sorting.report !== null)}
            onSelect={(candidate) => {
              setRequestedStage(candidate);
              setHistoryOpen(false);
            }}
          />,
        )}
        <main className="flex-1 overflow-y-auto" aria-labelledby="current-stage-heading">
          <div className="workspace-frame space-y-3 py-4">
            <ScreenHeader
              title={t("history.title")}
              actions={
                <Button variant="outline" size="sm" onClick={() => setHistoryOpen(false)}>
                  {t("app.back")}
                </Button>
              }
            />
            {(activeOperation || recoveryOperations.length > 0) && (
              <OperationCenter
                operations={operations}
                progress={sorting.progress?.progress ?? preview.progress ?? analysis.progress}
              />
            )}
            <Suspense
              fallback={<StateView variant="loading" layout="page" title={t("state.loading")} />}
            >
              <HistoryPanel />
            </Suspense>
          </div>
        </main>
      </div>
    );
  }

  return (
    <>
      <StageShell
        inputs={stageInputs}
        stageKey={stageKey}
        requestedStage={requestedStage}
        titleBar={titleBar}
        banners={banners}
        planExists={planExists}
        onUnlock={discardPlan}
        complete={(candidate) => stageComplete(candidate, stageInputs, sorting.report !== null)}
        onStateChange={(state) => {
          setStage(state.stage);
          if (state.stage === requestedStage) setRequestedStage(null);
        }}
        footer={(state, nav) => (
          <StageFooter
            stage={state.stage}
            nav={nav}
            analysis={scan}
            busy={analysis.loading || preview.loading}
            previewReady={{
              ok: rootsReady && settingIssue === null && !isAnyRunning,
              reason: !rootsReady
                ? stageInputs.rootsReason
                : settingIssue
                  ? issueText(settingIssue)
                  : isAnyRunning
                    ? t("footer.busy")
                    : null,
            }}
            run={
              sorting.status === "idle" && !sorting.report
                ? {
                    label: t(
                      preflightInput.sourceMutations > 0
                        ? "preflight.executeMove"
                        : "preflight.execute",
                    ),
                    ok: runAllowed && !isSorting,
                    reason: t(
                      !decisionsSaved
                        ? "stage.gate.reviewPersistence"
                        : runCheck.canExecute
                          ? "preflight.needsAcknowledgement"
                          : preflightInput.impactState === "loading"
                            ? "preflight.blocking.impactLoading"
                            : "preflight.seeAbove",
                    ),
                    onStart: startRun,
                  }
                : null
            }
            onPreview={() => {
              // Review owns both the computation and its result. Move first so
              // the first visible state is progress, then replace it in place.
              // This is the one path that *asks* to be taken to the finished
              // plan's review, so it is the one path that names the stop.
              nav.go("review");
              void buildPlan();
            }}
          />
        )}
      >
        {(state, nav, locked) => {
          if (state.stage === "sources") {
            return config ? (
              <SourcesScreen
                cards={cards}
                excludedForRun={excludedForRun}
                analysis={scan}
                config={config}
                disabled={isAnyRunning}
                onChange={changeRoots}
                onExcludeForRun={(next) => {
                  setExcludedForRun(next);
                  discardScan();
                }}
                onAddFolder={(role) => void requestFolder({ kind: "add", role })}
                onChangeFolder={(rootId) => void requestFolder({ kind: "change", rootId })}
                onRemove={removeFolder}
              />
            ) : (
              <StateView variant="loading" layout="page" title={t("state.loading")} />
            );
          }

          if (state.stage === "configure") {
            return config ? (
              <SetupScreen
                adjusting={adjustingSettings}
                onAdjustingChange={setAdjustingSettings}
                recipe={
                  <RecipeScreen
                    config={config}
                    savedRecipes={savedRecipes}
                    onApply={handleConfigSave}
                    onDelete={(id) => deleteRecipe.mutate(id)}
                    disabled={isAnyRunning || locked}
                    onOpenSetting={(anchorId) =>
                      anchorId ? openSetting(anchorId, nav) : setAdjustingSettings(true)
                    }
                  />
                }
                settings={(onBack) => (
                  <ConfigureScreen
                    disabled={isAnyRunning}
                    locked={locked}
                    onSaveConfig={handleConfigSave}
                    onSaveRecipe={async (name, settings) => {
                      await saveRecipe.mutateAsync({ name, settings });
                    }}
                    savedRecipes={savedRecipes}
                    onEditRecipe={onBack}
                    samples={configureSamples}
                  />
                )}
              />
            ) : (
              <StateView variant="loading" layout="page" title={t("state.loading")} />
            );
          }

          if (state.stage === "review") {
            return (
              <ReviewPlanLifecycle
                analysis={analysis}
                preview={preview}
                ready={Boolean(preview.result && config)}
                onCancel={() => setCancelConfirmOpen(true)}
                onRetry={() => void buildPlan()}
              >
                {preview.result && config ? (
                  <Suspense
                    fallback={
                      <StateView variant="loading" layout="page" title={t("state.loading")} />
                    }
                  >
                    <ReviewScreen
                      key={preview.result.plan_id}
                      result={preview.result}
                      config={config}
                      recoveredState={
                        runDecisions.planId === preview.result.plan_id
                          ? (runDecisions.reviewState ?? preview.recoveryEvidence?.review_state)
                          : preview.recoveryEvidence?.review_state
                      }
                      recoveredStateSaved={
                        runDecisions.planId !== preview.result.plan_id ||
                        runDecisions.persistenceState === "saved"
                      }
                      planPersistenceState={preview.persistenceState}
                      planPersistenceError={preview.persistenceError}
                      onRetryPlanPersistence={preview.retryPersistence}
                      onOpenSetting={(anchorId) => openSetting(anchorId, nav)}
                      onOpenSources={() => nav.go("sources")}
                      carry={reviewCarry}
                      onRecalculate={(reset) => {
                        if (reset) reviewCarry.current = null;
                        void buildPlan();
                      }}
                      onRerunPreview={() => {
                        setRunDecisions(EMPTY_RUN_DECISIONS);
                        void preview.generatePreview(excludedForRun);
                      }}
                      impact={impact}
                      onReviewSaved={settleReviewSave}
                      onDecisionsChange={publishRunDecisions}
                    />
                  </Suspense>
                ) : null}
              </ReviewPlanLifecycle>
            );
          }

          // Execute.
          if (!config)
            return <StateView variant="loading" layout="page" title={t("state.loading")} />;
          if (sorting.report) {
            return (
              <Suspense
                fallback={<StateView variant="loading" layout="page" title={t("state.loading")} />}
              >
                <FinishedRun report={sorting.report} onStartNewRun={startNewRun} />
              </Suspense>
            );
          }
          if (sorting.status === "idle") {
            // The other three screens open with a heading; this one used to
            // start at a card, which also left `<main>`'s `aria-labelledby`
            // pointing at nothing on the one screen that decides to move files.
            return (
              <div className="mx-auto max-w-5xl">
                <ScreenHeader title={t("preflight.title")} subtitle={t("preflight.description")} />
                <ExecutePreflight
                  input={preflightInput}
                  companionItems={plannedItems}
                  onAcknowledge={(acknowledged) =>
                    setAcknowledgedImpact(acknowledged ? impactFingerprint : null)
                  }
                />
              </div>
            );
          }
          return (
            <ExecuteScreen
              status={sorting.status === "pending" ? "running" : sorting.status}
              progress={sorting.progress?.progress ?? null}
              outcomes={sorting.progress?.progress?.outcomes ?? {}}
              companionItems={plannedItems}
              error={sorting.error}
              config={config}
              reportLoading={sorting.reportLoading}
              onCancel={() => setCancelConfirmOpen(true)}
              onRetry={sorting.canRetryStart ? startRun : undefined}
              onRetryReport={
                sorting.operationId && sorting.error && !sorting.reportLoading
                  ? sorting.retryReport
                  : undefined
              }
              onStartNewRun={startNewRun}
              onOpenHistory={() => setHistoryOpen(true)}
            >
              <RunLog
                entries={logs}
                running={isSorting}
                destinationRoot={config.target_directory}
              />
            </ExecuteScreen>
          );
        }}
      </StageShell>

      <FolderBrowserDialog {...folderBrowser} />

      <ConfirmDialog
        open={cancelConfirmOpen}
        title={t(
          cancellableOperation === "analysis"
            ? "dialog.cancelAnalysis.title"
            : cancellableOperation === "preview"
              ? "dialog.cancelPreview.title"
              : "dialog.cancelSort.title",
        )}
        description={t(
          cancellableOperation === "analysis"
            ? "dialog.cancelAnalysis.description"
            : cancellableOperation === "preview"
              ? "dialog.cancelPreview.description"
              : "dialog.cancelSort.description",
        )}
        confirmLabel={t("dialog.yesCancel")}
        cancelLabel={t("dialog.keepGoing")}
        onClose={() => setCancelConfirmOpen(false)}
        onConfirm={() => void cancelCurrent()}
      />
    </>
  );
}
