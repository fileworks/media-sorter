import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";

import type { ViewMode } from "@/components/screens/review/ReviewToolbar";
import {
  keeperProposals,
  keeperRecommendations,
  withKeepAll,
  withKeeper,
  withKeepers,
  withManyKeptWhole,
  decisionFits,
  type DecisionSet,
  type DuplicateDecision,
} from "@/lib/duplicateDecisions";
import { rememberReview, restoreReview, type CarriedReview } from "@/lib/carriedReview";
import { planDuplicateSets, reviewedSetsFrom, toReviewRows } from "@/lib/reviewRows";
import { REVIEW_SORTS, type ReviewSort } from "@/lib/reviewSort";
import { dropScopedExcept, readStored, removeStored, writeStored } from "@/lib/storage";
import type { DuplicateGroup } from "@/lib/reviewWorkbench";
import {
  api,
  type KeeperPolicyId,
  type PlanReviewState,
  type ReviewDecisionState,
  type ReviewedTags,
} from "@/services/api";
import type { PreviewResult } from "@/types/api";

const VIEW_KEY = "mediasort_review_view";
const LEGACY_MODE_KEY = "mediasort_review_mode";
const SORT_KEY = "mediasort_review_sort";
const REVIEW_STATE_PREFIX = "mediasort_review_state:";

export type ReviewPersistenceState = "saving" | "saved" | "error";

function decisionEntries(state: PlanReviewState | null): Array<[string, DuplicateDecision]> {
  if (state === null) return [];
  return state.decisions.map((decision) => [
    decision.group_id,
    decision.kind === "keep_all"
      ? { kind: "keep_all" }
      : { kind: "keeper", memberId: decision.member_id! },
  ]);
}

function decisionState([groupId, decision]: [string, DuplicateDecision]): ReviewDecisionState {
  return {
    group_id: groupId,
    kind: decision.kind,
    member_id: decision.kind === "keeper" ? decision.memberId : null,
  };
}

/**
 * Browsing what the run would build, or deciding between copies.
 *
 * Two renderings of one set of rows and one set of decisions, never two screens:
 * switching modes keeps selection, keeper choices and the browsing
 * position, because they are all held here. The list was already good — what it
 * could not be was a queue, and "decide twelve things" has no list shape.
 */
export type ReviewMode = "browse" | "resolve";

function stored<T extends string>(key: string, fallback: T, allowed: readonly T[]): T {
  const value = readStored(key);
  return value !== null && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

/**
 * A saved state in the exact key order and shape this hook produces, so a state
 * saved before a field existed is not mistaken for an unsaved change.
 */
function canonicalReviewState(state: PlanReviewState): PlanReviewState {
  return {
    schema_version: state.schema_version,
    config_fingerprint: state.config_fingerprint,
    decisions: state.decisions,
    selected_set_ids: state.selected_set_ids,
    mode: state.mode,
    queue_set_id: state.queue_set_id,
    detail_path: state.detail_path,
    viewer_path: state.viewer_path,
    search: state.search,
    tree_path: state.tree_path,
    tag_edits: state.tag_edits ?? [],
    view: state.view,
    sort: state.sort,
    keep_policy: state.keep_policy,
  };
}

/** Holds the last answers across plans; the owner clears it to start over. */
export interface ReviewCarry {
  current: CarriedReview | null;
}

/**
 * The Review screen's run state: what keeper was overridden, what is selected,
 * and what is being looked at.
 *
 * Decisions and browsing state persist with their plan. Global view and sort
 * preferences also seed a new plan.
 */
export function useReviewSurface(
  result: PreviewResult,
  stacks: DuplicateGroup[],
  defaultKeepPolicy: KeeperPolicyId,
  catalogReady = true,
  recoveredState: PlanReviewState | null = null,
  recoveredStateSaved = true,
  carry?: ReviewCarry,
  /** Told how the last save ended when the screen was left before it did. */
  onSavedAfterLeaving?: (state: PlanReviewState, error: string | null) => void,
) {
  const [initialState] = useState<PlanReviewState | null>(() =>
    recoveredState?.config_fingerprint === result.config_fingerprint ? recoveredState : null,
  );
  /**
   * A new plan opens on Browse.
   *
   * Arriving from Plan, the first question is "what would this run do", and
   * Browse is the screen that answers it: the whole plan, in its folders.
   * Resolve answers a narrower one — "which of these copies do I keep" — and
   * opening straight onto a decision queue asked for judgements about files
   * before the reader had seen any of them. A *recovered* plan still reopens
   * wherever it was left, because that is a session being resumed rather than
   * a plan being met.
   */
  const [mode, setModeState] = useState<ReviewMode>(() => initialState?.mode ?? "browse");
  /** Which set the queue is on. Null means "the first one still undecided". */
  const [queueSetId, setQueueSetId] = useState<string | null>(initialState?.queue_set_id ?? null);
  /** The file the detail view is open on, by source path. */
  const [detailPath, setDetailPath] = useState<string | null>(initialState?.detail_path ?? null);
  /** The file being examined full screen, which may be opened over the detail view. */
  const [viewerPath, setViewerPath] = useState<string | null>(initialState?.viewer_path ?? null);
  // Explicit keeper choices are persisted with the plan and sent with the run.
  const [decisions, setDecisions] = useState<Map<string, DuplicateDecision>>(
    () => new Map(decisionEntries(initialState)),
  );
  /** Set-level selection shared by Browse and Resolve. */
  const [selectedSetIds, setSelectedSetIds] = useState<Set<string>>(
    () => new Set(initialState?.selected_set_ids ?? []),
  );
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [lastToggled, setLastToggled] = useState<string | null>(null);
  const [search, setSearch] = useState(initialState?.search ?? "");
  const [treePath, setTreePath] = useState<string | null>(initialState?.tree_path ?? null);
  const [view, setViewState] = useState<ViewMode>(
    () => initialState?.view ?? stored<ViewMode>(VIEW_KEY, "list", ["list", "grid"]),
  );
  /** One order for both toolbars — see `lib/reviewSort`. */
  const [sort, setSortState] = useState<ReviewSort>(
    () => initialState?.sort ?? stored<ReviewSort>(SORT_KEY, "name", REVIEW_SORTS),
  );
  const [keepPolicy, setKeepPolicy] = useState<KeeperPolicyId>(
    initialState?.keep_policy ?? defaultKeepPolicy,
  );
  /** Review's content-tag edits by source; files not listed keep the proposal. */
  const [tagEdits, setTagEdits] = useState<Map<string, string[]>>(
    () => new Map((initialState?.tag_edits ?? []).map((edit) => [edit.source, edit.tags])),
  );
  const setAiTags = useCallback((source: string, tags: string[]) => {
    setTagEdits((current) => new Map(current).set(source, tags));
  }, []);
  const resetAiTags = useCallback((source: string) => {
    setTagEdits((current) => {
      if (!current.has(source)) return current;
      const next = new Map(current);
      next.delete(source);
      return next;
    });
  }, []);
  const reviewedTags = useMemo<ReviewedTags[]>(
    () =>
      [...tagEdits.entries()]
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([source, tags]) => ({ source, tags })),
    [tagEdits],
  );
  const [persistenceState, setPersistenceState] = useState<ReviewPersistenceState>("saving");
  const [persistenceError, setPersistenceError] = useState<string | null>(null);
  const desiredStateRef = useRef<{ fingerprint: string; state: PlanReviewState } | null>(null);
  const savedFingerprintRef = useRef<string | null>(
    initialState === null || !recoveredStateSaved
      ? null
      : JSON.stringify(canonicalReviewState(initialState)),
  );
  const savingRef = useRef(false);
  const mountedRef = useRef(true);
  const { mutateAsync: saveState } = useMutation({
    scope: { id: `review-state:${result.plan_id}` },
    mutationFn: (state: PlanReviewState) => api.savePlanReviewState(result.plan_id, state),
  });

  const savedAfterLeavingRef = useRef(onSavedAfterLeaving);
  savedAfterLeavingRef.current = onSavedAfterLeaving;
  useEffect(() => {
    // React StrictMode intentionally runs mount cleanup/setup twice in
    // development. Re-arm the guard on every setup; otherwise the first
    // cleanup leaves persistence permanently stuck in "saving".
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      // Finish the latest draft even if navigation unmounts its screen during
      // a save. The per-plan mutation scope orders it before a remounted
      // screen's writes; a late old response cannot overwrite a new choice.
      const desired = desiredStateRef.current;
      if (desired === null) return;
      const saved =
        desired.fingerprint === savedFingerprintRef.current
          ? Promise.resolve()
          : saveState(desired.state);
      // Nobody is left here to report it, and Execute waits for the answer.
      saved.then(
        () => savedAfterLeavingRef.current?.(desired.state, null),
        (cause: unknown) =>
          savedAfterLeavingRef.current?.(
            desired.state,
            cause instanceof Error ? cause.message : String(cause),
          ),
      );
    };
  }, [saveState]);

  // Delete the superseded browser-authoritative snapshot for this plan. The
  // backend envelope now owns decisions and view state; browser storage keeps
  // global preferences and one compact completed-plan pointer only.
  useEffect(() => {
    dropScopedExcept(REVIEW_STATE_PREFIX, null);
    removeStored(LEGACY_MODE_KEY);
  }, []);

  const durableState = useMemo<PlanReviewState>(
    () => ({
      schema_version: 1,
      config_fingerprint: result.config_fingerprint,
      decisions: [...decisions.entries()]
        .sort(([left], [right]) => left.localeCompare(right))
        .map(decisionState),
      selected_set_ids: [...selectedSetIds].sort(),
      mode,
      queue_set_id: queueSetId,
      detail_path: detailPath,
      viewer_path: viewerPath,
      search,
      tree_path: treePath,
      tag_edits: reviewedTags,
      view,
      sort,
      keep_policy: keepPolicy,
    }),
    [
      reviewedTags,
      decisions,
      detailPath,
      keepPolicy,
      mode,
      queueSetId,
      result.config_fingerprint,
      search,
      selectedSetIds,
      sort,
      treePath,
      view,
      viewerPath,
    ],
  );

  // Answers given for the plan before this one, applied once its sets are known.
  // Until then nothing is reported or remembered: an early "nothing decided"
  // would replace the very answers that are about to come back.
  const [pendingCarry, setPendingCarry] = useState<CarriedReview | null>(() =>
    initialState === null ? (carry?.current ?? null) : null,
  );

  /** Serialise and coalesce saves so a slower older response cannot win. */
  const flushPersistence = useCallback(() => {
    if (savingRef.current || desiredStateRef.current === null) return;
    savingRef.current = true;
    void (async () => {
      while (mountedRef.current) {
        const desired = desiredStateRef.current;
        if (desired === null || desired.fingerprint === savedFingerprintRef.current) break;
        setPersistenceState("saving");
        setPersistenceError(null);
        try {
          await saveState(desired.state);
        } catch (cause) {
          if (mountedRef.current) {
            setPersistenceState("error");
            setPersistenceError(cause instanceof Error ? cause.message : String(cause));
          }
          savingRef.current = false;
          return;
        }
        savedFingerprintRef.current = desired.fingerprint;
      }
      savingRef.current = false;
      if (mountedRef.current) setPersistenceState("saved");
    })();
  }, [saveState]);

  useEffect(() => {
    // The answers given before are still on their way back. Saving now would
    // store "nothing decided" for this plan and win after a restart.
    if (pendingCarry !== null) return;
    desiredStateRef.current = {
      fingerprint: JSON.stringify(durableState),
      state: durableState,
    };
    flushPersistence();
  }, [durableState, flushPersistence, pendingCarry]);

  const retryPersistence = useCallback(() => {
    setPersistenceState("saving");
    setPersistenceError(null);
    flushPersistence();
  }, [flushPersistence]);

  /**
   * Two readings of the same ranking.
   *
   * `recommendations` is what the rule says about every set, decided or not,
   * and is what the rows carry — so a set keeps showing which copy was
   * recommended after somebody accepts it. `proposals` is the subset nobody
   * has answered yet: it is what "accept all" writes and what the outstanding
   * count is measured against, so taking a recommendation still closes it.
   */
  const recommendations = useMemo(
    () => keeperRecommendations(stacks, keepPolicy),
    [keepPolicy, stacks],
  );
  const proposals = useMemo(
    () => keeperProposals(stacks, keepPolicy, decisions),
    [decisions, keepPolicy, stacks],
  );

  /** Compatibility view for the catalog tally: binding keeper choices only. */
  const keeperOverrides = useMemo(
    () =>
      new Map(
        [...decisions]
          .filter(
            (entry): entry is [string, Extract<DuplicateDecision, { kind: "keeper" }>] =>
              entry[1].kind === "keeper",
          )
          .map(([setId, decision]) => [setId, decision.memberId]),
      ),
    [decisions],
  );

  const setView = useCallback((next: ViewMode) => {
    setViewState(next);
    writeStored(VIEW_KEY, next);
  }, []);

  const setMode = useCallback((next: ReviewMode) => {
    setModeState(next);
  }, []);

  const setSort = useCallback((next: ReviewSort) => {
    setSortState(next);
    writeStored(SORT_KEY, next);
  }, []);

  const baseRows = useMemo(
    () => toReviewRows(result, stacks, decisions, recommendations),
    [decisions, recommendations, result, stacks],
  );

  const reviewedSets = useMemo(() => reviewedSetsFrom(baseRows, decisions), [decisions, baseRows]);
  const needsPlacements = baseRows.some((row) => row.destinationPending);
  const placements = useQuery({
    queryKey: ["reviewed-placements", result.plan_id, result.excluded_roots ?? [], reviewedSets],
    queryFn: () => api.planPlacements(result.plan_id, result.excluded_roots ?? [], reviewedSets),
    enabled: needsPlacements,
    retry: false,
  });
  const rows = useMemo(
    () => toReviewRows(result, stacks, decisions, recommendations, placements.data),
    [decisions, recommendations, result, stacks, placements.data],
  );

  const selectedRows = useMemo(
    () => rows.filter((row) => selected.has(row.source)),
    [rows, selected],
  );

  const liveSources = useMemo(() => new Set(rows.map((row) => row.source)), [rows]);

  useEffect(() => {
    setSelected((current) => {
      const valid = [...current].filter((source) => liveSources.has(source));
      return valid.length === current.size ? current : new Set(valid);
    });
    setDetailPath((current) => (current !== null && !liveSources.has(current) ? null : current));
    setViewerPath((current) => (current !== null && !liveSources.has(current) ? null : current));
  }, [liveSources]);

  /**
   * Select one file, or every file between it and the last one selected.
   *
   * The range runs over `order` — the sequence the pane is *showing* — rather
   * than over the whole plan. A range you cannot see is a range you did not
   * mean, and with the folder tree narrowing the pane, the plan's order and the
   * pane's order are rarely the same thing. The caller supplies it because the
   * caller is the only thing that knows what it drew.
   */
  const toggle = useCallback(
    (source: string, shiftKey: boolean, order: readonly string[] = []) => {
      setSelected((current) => {
        const next = new Set(current);
        if (shiftKey && lastToggled !== null) {
          const from = order.indexOf(lastToggled);
          const to = order.indexOf(source);
          if (from !== -1 && to !== -1) {
            const [start, end] = from < to ? [from, to] : [to, from];
            for (let index = start; index <= end; index += 1) next.add(order[index]);
            return next;
          }
        }
        if (next.has(source)) next.delete(source);
        else next.add(source);
        return next;
      });
      setLastToggled(source);
    },
    [lastToggled],
  );

  const selectAllVisible = useCallback(
    (order: readonly string[]) => {
      const selectable = new Set(
        rows.filter((row) => row.status !== "baseline").map((row) => row.source),
      );
      setSelected(new Set(order.filter((source) => selectable.has(source))));
    },
    [rows],
  );

  const clearSelection = useCallback(() => setSelected(new Set()), []);

  /**
   * Every set a decision can belong to, from both detections.
   *
   * Derived from the catalog groups and the plan rather than from `rows`, which
   * would depend on the overrides this guards and make the reconciliation
   * re-enter itself. Reading the catalog alone dropped every decision made on a
   * set only the dry run found, the moment it was made.
   */
  const liveSets = useMemo(() => {
    const sets = new Map<string, DecisionSet>();
    for (const group of stacks) {
      sets.set(group.group_id, {
        id: group.group_id,
        kind: group.kind,
        members: new Map(
          group.members
            .filter((member) => member.role !== "reference")
            .map((member) => [member.member_id, member.observed_path]),
        ),
        keepable: group.keepable_member_ids,
      });
    }
    for (const set of planDuplicateSets(result.items)) {
      sets.set(set.id, {
        id: set.id,
        kind: set.kind,
        members: new Map(set.memberPaths.map((path) => [path, path])),
        keepable: set.keepable,
      });
    }
    return sets;
  }, [result.items, stacks]);

  const protectedSetIds = useMemo(
    () =>
      new Set(
        stacks
          .filter((group) => group.members.some((member) => member.role === "reference"))
          .map((group) => group.group_id),
      ),
    [stacks],
  );

  // Reconcile against vanished groups: a re-preview that still holds the group
  // keeps the decision, and one that does not drops it rather than sending the
  // run a path it no longer has an action for.
  useEffect(() => {
    setDecisions((current) => {
      if (current.size === 0) return current;
      const valid = [...current].filter(([id, decision]) => {
        if (protectedSetIds.has(id)) return false;
        const set = liveSets.get(id);
        // Catalog sets arrive asynchronously. Preserve their durable choices
        // until that catalog has either loaded or failed visibly; plan-derived
        // ids can be checked immediately against the frozen preview.
        if (set === undefined) return !catalogReady && !id.startsWith("plan:");
        return decisionFits(set, decision);
      });
      return valid.length === current.size ? current : new Map(valid);
    });
    setSelectedSetIds((current) => {
      const valid = [...current].filter(
        (id) =>
          !protectedSetIds.has(id) &&
          (liveSets.has(id) || (!catalogReady && !id.startsWith("plan:"))),
      );
      return valid.length === current.size ? current : new Set(valid);
    });
    setQueueSetId((current) => {
      if (current === null) return current;
      return liveSets.has(current) || (!catalogReady && !current.startsWith("plan:"))
        ? current
        : null;
    });
  }, [catalogReady, liveSets, protectedSetIds]);

  const [carried, setCarried] = useState<{
    kept: number;
    reopened: number;
    tagsDropped: number;
  } | null>(null);
  const versions = useMemo(
    () =>
      new Map(
        result.items.map((item) => [
          item.source,
          JSON.stringify([
            item.file_size ?? null,
            item.file_modified ?? null,
            (item.companions ?? [])
              .map((companion) => [companion.source, companion.file_version ?? null].join("|"))
              .sort(),
          ]),
        ]),
      ),
    [result.items],
  );
  useEffect(() => {
    if (carry === undefined || !catalogReady) return;
    if (pendingCarry !== null) {
      const editable = new Map([...liveSets].filter(([id]) => !protectedSetIds.has(id)));
      const taggable = new Set(
        result.items.filter((item) => Array.isArray(item.ai_tags)).map((item) => item.source),
      );
      const restored = restoreReview(pendingCarry, editable, versions, taggable);
      if (pendingCarry.answers.size > 0 || restored.tagsDropped > 0) {
        setCarried({
          kept: restored.decisions.size,
          reopened: restored.reopened,
          tagsDropped: restored.tagsDropped,
        });
      }
      setDecisions(restored.decisions);
      setTagEdits(restored.tags);
      setPendingCarry(null);
      return;
    }
    carry.current = rememberReview(decisions, liveSets, versions, tagEdits);
  }, [
    carry,
    catalogReady,
    decisions,
    liveSets,
    pendingCarry,
    protectedSetIds,
    result.items,
    versions,
    tagEdits,
  ]);

  const chooseKeeper = useCallback(
    (groupId: string, memberId: string) => {
      if (protectedSetIds.has(groupId)) return;
      setDecisions((current) => withKeeper(current, liveSets, groupId, memberId));
    },
    [liveSets, protectedSetIds],
  );

  const chooseKeepers = useCallback(
    (choices: readonly { groupId: string; memberId: string }[]) => {
      const editable = choices.filter((choice) => !protectedSetIds.has(choice.groupId));
      setDecisions((current) => withKeepers(current, liveSets, editable));
    },
    [liveSets, protectedSetIds],
  );

  const markNotDuplicates = useCallback(
    (groupId: string) => {
      if (protectedSetIds.has(groupId)) return;
      setDecisions((current) => withKeepAll(current, liveSets, groupId));
    },
    [liveSets, protectedSetIds],
  );

  const markManyNotDuplicates = useCallback(
    (groupIds: readonly string[]) => {
      const editable = groupIds.filter((groupId) => !protectedSetIds.has(groupId));
      setDecisions((current) => withManyKeptWhole(current, liveSets, editable));
    },
    [liveSets, protectedSetIds],
  );

  const clearDecision = useCallback((groupId: string) => {
    setDecisions((current) => {
      if (!current.has(groupId)) return current;
      const next = new Map(current);
      next.delete(groupId);
      return next;
    });
  }, []);

  const clearDecisions = useCallback((groupIds: readonly string[]) => {
    setDecisions((current) => {
      const next = new Map(current);
      let changed = false;
      for (const groupId of groupIds) changed = next.delete(groupId) || changed;
      return changed ? next : current;
    });
  }, []);

  /** Take the rule's answer for every open set, or for the ones named. */
  const acceptProposals = useCallback(
    (setIds?: ReadonlySet<string>) => {
      chooseKeepers(
        [...proposals]
          .filter(([groupId]) => setIds?.has(groupId) ?? true)
          .map(([groupId, proposal]) => ({ groupId, memberId: proposal.memberId })),
      );
    },
    [chooseKeepers, proposals],
  );

  const toggleSetSelection = useCallback((groupId: string) => {
    setSelectedSetIds((current) => {
      const next = new Set(current);
      if (next.has(groupId)) next.delete(groupId);
      else next.add(groupId);
      return next;
    });
  }, []);

  const selectSets = useCallback((groupIds: readonly string[]) => {
    setSelectedSetIds(new Set(groupIds));
  }, []);

  const clearSetSelection = useCallback(() => setSelectedSetIds(new Set()), []);

  /** What the run is told, derived in a module that can be tested without a DOM. */
  const decidedSetIds = useMemo(() => new Set(decisions.keys()), [decisions]);

  return {
    durableState,
    mode,
    setMode,
    queueSetId,
    setQueueSetId,
    detailPath,
    setDetailPath,
    viewerPath,
    setViewerPath,
    rows,
    decisions,
    decidedSetIds,
    proposals,
    keeperOverrides,
    chooseKeeper,
    chooseKeepers,
    markNotDuplicates,
    markManyNotDuplicates,
    clearDecision,
    clearDecisions,
    acceptProposals,
    carried,
    /** False while answers from the plan before are still being applied. */
    settled: pendingCarry === null,
    reviewedSets,
    tagEdits,
    setAiTags,
    resetAiTags,
    reviewedTags,
    selectedSetIds,
    toggleSetSelection,
    selectSets,
    clearSetSelection,
    selected,
    selectedRows,
    toggle,
    selectAllVisible,
    clearSelection,
    search,
    setSearch,
    treePath,
    setTreePath,
    view,
    setView,
    sort,
    setSort,
    keepPolicy,
    setKeepPolicy,
    persistenceState: placements.isError
      ? ("error" as const)
      : needsPlacements && placements.isPending
        ? ("saving" as const)
        : persistenceState,
    persistenceError: placements.isError ? String(placements.error) : persistenceError,
    retryPersistence: () => {
      retryPersistence();
      if (needsPlacements) void placements.refetch();
    },
  };
}
