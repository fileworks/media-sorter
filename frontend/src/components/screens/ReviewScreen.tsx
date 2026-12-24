/** Review the dry run and resolve duplicates before execution. */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FiAlertTriangle, FiChevronRight } from "react-icons/fi";

import { MediaViewer } from "@/components/screens/review/MediaViewer";
import { DestinationTree } from "@/components/screens/review/DestinationTree";
import { CompareModal } from "@/components/screens/review/CompareModal";
import { BrowseDecisionBar } from "@/components/screens/review/BrowseDecisionBar";
import { BrowsePane } from "@/components/screens/review/BrowsePane";
import { DetailView } from "@/components/screens/review/DetailView";
import { ResolveQueue } from "@/components/screens/review/ResolveQueue";
import {
  PaneFilters,
  RecalculateDialog,
  SetFilters,
} from "@/components/screens/review/ReviewFilters";
import { ReviewToolbar } from "@/components/screens/review/ReviewToolbar";
import { UnscannedPaths } from "@/components/screens/review/UnscannedPaths";
import { ScreenHeader } from "@/components/screens/ScreenHeader";
import { StateView } from "@/components/StateView";
import { Button } from "@/components/ui/button";
import { useToast } from "@/context/toast-context";
import { useDelayedFlag } from "@/hooks/useDelayedFlag";
import { useReviewGroups } from "@/hooks/useReviewGroups";
import { useReviewSurface, type ReviewCarry, type ReviewMode } from "@/hooks/useReviewSurface";
import { useI18n } from "@/i18n/I18nContext";
import { extractErrorMessage } from "@/lib/errorUtils";
import { isUndecidedState } from "@/lib/duplicateDecisions";
import { cn } from "@/lib/utils";
import { answerContest, showInContest, startContest, type CopyContest } from "@/lib/copyContest";
import {
  browseEntries,
  browseTree,
  duplicateSetEntries,
  entriesIn,
  isOpenSet,
  folderGroups,
  folderTrail,
  reviewStats,
  staysDivisionFor,
  STAYS_PATH,
  type SetEntry,
} from "@/lib/reviewBrowse";
import {
  filterEntries,
  filterSets,
  type MediaFilter,
  type SetKind,
  type SetState,
  type ShowFilter,
} from "@/lib/reviewFilters";
import { sortEntries, sortRows, sortSets } from "@/lib/reviewSort";
import { formatBytes } from "@/lib/formatters";
import { editableAiTags } from "@/lib/reviewTags";
import {
  catalogGroupsForRun,
  comparePair,
  planDuplicateSets,
  rowMemberships,
  sharedSetId,
  selectionActions,
  type ReviewRow,
} from "@/lib/reviewRows";

const REVIEW_FOLDER_LABEL_KEYS: Readonly<Record<string, string>> = {
  _undated: "review.folder.undated",
  _corrupted: "review.folder.corrupted",
  _junk: "review.folder.junk",
  _copies: "review.folder.copies",
};
import {
  comparableFromMember,
  comparableFromRow,
  dimensions,
  keeperByPolicy as applyKeeperPolicy,
  memberLetter,
  type ComparableFile,
  type DuplicateGroup,
  type GroupKind,
  type GroupMember,
} from "@/lib/reviewWorkbench";
import type { PlanPersistenceState } from "@/hooks/usePreview";
import type { PlanReviewState, ReviewedTags } from "@/services/api";
import type { Config, PreviewResult } from "@/types/api";

interface ReviewScreenProps {
  result: PreviewResult;
  config: Config;
  /** Open Configure at the setting that produced an outcome. */
  onOpenSetting: (anchorId: string) => void;
  onRerunPreview: () => void;
  onOpenSources?: () => void;
  /** `reset` drops the decisions made so far instead of carrying them over. */
  onRecalculate?: (reset: boolean) => void;
  /** Keeps those decisions while the plan they were made on is replaced. */
  carry?: ReviewCarry;
  recoveredState?: PlanReviewState | null;
  recoveredStateSaved?: boolean;
  planPersistenceState?: PlanPersistenceState;
  planPersistenceError?: string | null;
  onRetryPlanPersistence?: () => void;
  /** What the run would do with the decisions so far; the plan's own until it is known. */
  impact?: PreviewResult["impact"];
  /** How the last save ended when this screen was left before it did. */
  onReviewSaved?: (state: PlanReviewState, error: string | null) => void;
  /** Run-scoped decisions, lifted so Execute can send them with the run. */
  onDecisionsChange?: (decisions: {
    reviewedSets: { keep: string; demote: string[]; keep_all?: boolean }[];
    reviewedTags: ReviewedTags[];
    outstandingSets: number;
    proposedSets: number;
    undecidedSets: number;
    persistenceState: "saving" | "saved" | "error";
    persistenceError: string | null;
    reviewState: PlanReviewState;
  }) => void;
}

interface Comparison {
  /** Every copy the comparison can draw from, in the set's own order. */
  members: ComparableFile[];
  /** Which two are on screen once there are more than two. */
  contest: CopyContest | null;
  setId: string | null;
  recommendedId: string | null;
  decisionLocked: boolean;
}

export function ReviewScreen({
  result,
  config,
  onOpenSetting,
  onRerunPreview,
  onOpenSources,
  onRecalculate,
  carry,
  recoveredState = null,
  recoveredStateSaved = true,
  planPersistenceState = "saved",
  planPersistenceError = null,
  onRetryPlanPersistence,
  impact,
  onReviewSaved,
  onDecisionsChange,
}: ReviewScreenProps) {
  const { t, tCount, locale } = useI18n();
  const [comparing, setComparing] = useState<Comparison | null>(null);
  const [compareRefusal, setCompareRefusal] = useState<string | null>(null);
  const [expandedSets, setExpandedSets] = useState<ReadonlySet<string>>(new Set());
  const [treeSearch, setTreeSearch] = useState("");
  const [askRecalculate, setAskRecalculate] = useState(false);

  const inScope = useMemo(() => new Set(result.items.map((item) => item.source)), [result.items]);
  // Plan-derived sets remain available while catalog rows load.
  const planSets = useMemo(() => planDuplicateSets(result.items), [result.items]);
  const [decidedSetIds, setDecidedSetIds] = useState<ReadonlySet<string>>(new Set());
  const kinds = useMemo(() => {
    const wanted: GroupKind[] = [];
    if (config.remove_duplicates && config.duplicate_exact_enabled) wanted.push("exact");
    if (config.remove_duplicates && config.duplicate_perceptual_enabled) wanted.push("similar");
    if (config.burst_detection_enabled) wanted.push("burst");
    return wanted;
  }, [
    config.burst_detection_enabled,
    config.duplicate_exact_enabled,
    config.duplicate_perceptual_enabled,
    config.remove_duplicates,
  ]);
  const groups = useReviewGroups(inScope, decidedSetIds, {
    kinds,
    planId: result.plan_id,
    planSets,
  });
  // Actionable groups contain at least two members from this run.
  const scopedGroups = useMemo(
    () => catalogGroupsForRun(result.items, groups.groups),
    [groups.groups, result.items],
  );
  const surface = useReviewSurface(
    result,
    scopedGroups,
    config.duplicate_keeper_policy,
    !groups.isLoading && !groups.isError,
    recoveredState,
    recoveredStateSaved,
    carry,
    onReviewSaved,
  );
  const [media, setMedia] = useState<MediaFilter>("all");
  const [show, setShow] = useState<ShowFilter>("all");
  const [setSearchText, setSetSearchText] = useState("");
  const [setState, setSetState] = useState<SetState>("all");
  const [setKind, setSetKind] = useState<SetKind>("all");

  // Say what a new calculation did to earlier answers, once.
  const { toast } = useToast();
  const { carried } = surface;
  useEffect(() => {
    if (carried === null) return;
    toast(
      [
        carried.kept > 0 ? tCount("review.carried.kept", carried.kept) : null,
        carried.reopened > 0 ? tCount("review.carried.reopened", carried.reopened) : null,
        carried.tagsDropped > 0 ? tCount("review.carried.tagsDropped", carried.tagsDropped) : null,
      ]
        .filter(Boolean)
        .join(" "),
      carried.reopened + carried.tagsDropped > 0 ? "warning" : "success",
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per calculation
  }, [carried]);

  useEffect(() => setDecidedSetIds(surface.decidedSetIds), [surface.decidedSetIds]);

  /** What this plan does, in one line, instead of a separate summary screen. */
  const issueCount = Math.max(result.issues?.length ?? 0, result.stats.issue_count ?? 0);
  // The last known figures stay while a new decision is being worked out.
  const impactRef = useRef(result.impact);
  if (impact !== undefined) impactRef.current = impact;
  const {
    copy_count: copies,
    move_count: moves,
    quarantine_count: setAside,
    quarantine_bytes: setAsideBytes,
    required_bytes: requiredBytes,
  } = impactRef.current;
  const summary = [
    copies > 0
      ? tCount("review.summary.copy", copies, {
          count: copies.toLocaleString(locale),
          size: formatBytes(requiredBytes - setAsideBytes, { locale }),
        })
      : null,
    moves > 0
      ? tCount("review.summary.move", moves, { count: moves.toLocaleString(locale) })
      : null,
    setAside > 0
      ? tCount("review.summary.setAside", setAside, { count: setAside.toLocaleString(locale) })
      : null,
    issueCount > 0 ? tCount("review.summary.issues", issueCount) : null,
    t("review.subtitle"),
  ]
    .filter((part) => part !== null)
    .join(" · ");

  const slowSave = useDelayedFlag(
    planPersistenceState === "saving" || surface.persistenceState === "saving",
  );

  // Strip the machine-specific destination root from the planned tree.
  const liveEntries = useMemo(
    () => browseEntries(surface.rows, config.target_directory),
    [config.target_directory, surface.rows],
  );
  // One stable set order for Browse, the queue, and comparison navigation.
  const allSets = useMemo(
    () =>
      sortSets(duplicateSetEntries(surface.rows, config.target_directory), surface.sort, locale),
    [config.target_directory, locale, surface.rows, surface.sort],
  );
  const entries = liveEntries;
  useEffect(() => {
    // A confirmed choice can empty the selected branch. Once its destinations
    // resolve, show the whole result rather than a stale suggestion folder.
    if (
      surface.mode !== "browse" ||
      !surface.treePath ||
      groups.isLoading ||
      groups.isError ||
      surface.rows.some((row) => row.destinationPending)
    )
      return;
    if (entriesIn(liveEntries, surface.treePath).length === 0) surface.setTreePath(null);
  }, [groups.isError, groups.isLoading, liveEntries, surface]);
  const stats = useMemo(() => reviewStats(surface.rows, liveEntries), [liveEntries, surface.rows]);
  // Only Browse draws the tree; queue decisions need not rebuild a hidden tree.
  const tree = useMemo(
    () =>
      surface.mode === "browse"
        ? browseTree(entries, t("review.tree.root"))
        : browseTree([], t("review.tree.root")),
    [entries, surface.mode, t],
  );
  // Start where the work is: a fresh plan with open sets opens on them. A plan
  // the reader has been in before keeps the tab they left.
  const landed = useRef(recoveredState !== null);
  const { setMode, settled } = surface;
  useEffect(() => {
    if (landed.current || groups.isLoading || groups.isError || !settled) return;
    landed.current = true;
    if (stats.outstanding > 0) setMode("resolve");
  }, [groups.isError, groups.isLoading, setMode, settled, stats.outstanding]);

  // Do not expose a transient zero while catalog-backed decisions load.
  useEffect(() => {
    if (groups.isLoading || groups.isError || !surface.settled) return;
    onDecisionsChange?.({
      reviewedSets: surface.reviewedSets,
      reviewedTags: surface.reviewedTags,
      outstandingSets: stats.outstanding,
      proposedSets: stats.proposed,
      undecidedSets: stats.undecided,
      persistenceState: surface.persistenceState,
      persistenceError: surface.persistenceError,
      reviewState: surface.durableState,
    });
  }, [
    groups.isError,
    groups.isLoading,
    onDecisionsChange,
    stats.outstanding,
    stats.proposed,
    stats.undecided,
    surface.persistenceError,
    surface.persistenceState,
    surface.reviewedSets,
    surface.reviewedTags,
    surface.durableState,
    surface.settled,
  ]);
  // Every set the panel lists, in the order it lists them: "Set 3 of 15" names
  // the third row, and the total stops shrinking under the reader as decisions
  // land. Which sets are still open is a separate question, answered by the
  // open count and by "Next open".
  // The filters narrow the list and everything that walks or acts on it.
  const setsFiltered = setSearchText.trim() !== "" || setState !== "all" || setKind !== "all";
  const queue = useMemo(
    () => filterSets(allSets, { search: setSearchText, state: setState, kind: setKind }),
    [allSets, setKind, setSearchText, setState],
  );
  const resetSetFilters = useCallback(() => {
    setSetSearchText("");
    setSetState("all");
    setSetKind("all");
  }, []);
  const openProposals = useMemo(
    () =>
      new Set(queue.filter((entry) => surface.proposals.has(entry.id)).map((entry) => entry.id)),
    [queue, surface.proposals],
  );

  const paneFiltered = surface.search.trim() !== "" || media !== "all" || show !== "all";
  const paneEntries = useMemo(
    () =>
      filterEntries(entriesIn(entries, surface.treePath), { search: surface.search, media, show }),
    [entries, media, show, surface.search, surface.treePath],
  );
  const { setSearch: setPaneSearch } = surface;
  const resetPaneFilters = useCallback(() => {
    setPaneSearch("");
    setMedia("all");
    setShow("all");
  }, [setPaneSearch]);

  /**
   * Visible order for range selection and folder-scoped detail navigation.
   *
   * Both views draw the same entries in the same order — Grid tiles them and
   * List lines them up — so this no longer branches on which one is showing.
   * It used to, because Grid reduced every subfolder to a tile you had to
   * click into; a Ctrl/Cmd+A therefore selected a different set of files
   * depending on a toggle that was supposed to be about appearance.
   */
  const paneOrder = useMemo(
    () =>
      folderGroups(paneEntries, surface.treePath).flatMap((group) =>
        sortEntries(group.entries, surface.sort, locale).flatMap((entry) => {
          if (entry.kind === "file") return [entry.row.source];
          // A collapsed set exposes only its set-level checkbox, never an
          // individual file checkbox. Ctrl/Cmd+A must follow that exact UI.
          return expandedSets.has(entry.id)
            ? sortRows(entry.rows, surface.sort, locale).map((row) => row.source)
            : [];
        }),
      ),
    [expandedSets, locale, paneEntries, surface.sort, surface.treePath],
  );

  /** Top-level duplicate sets whose selection controls are actually visible. */
  const paneSetOrder = useMemo(
    () =>
      folderGroups(paneEntries, surface.treePath).flatMap((group) =>
        sortEntries(group.entries, surface.sort, locale).flatMap((entry) =>
          entry.kind === "set" && !entry.hasBaseline ? [entry.id] : [],
        ),
      ),
    [locale, paneEntries, surface.sort, surface.treePath],
  );

  const memberIdBySetSource = useMemo(
    () =>
      new Map(
        surface.rows.flatMap((row) =>
          rowMemberships(row)
            .filter((stack) => !stack.cannotKeep)
            .map((stack) => [`${stack.id}\0${row.source}`, stack.memberId] as const),
        ),
      ),
    [surface.rows],
  );

  const chooseKeeperBySource = useCallback(
    (setId: string, source: string) => {
      const memberId = memberIdBySetSource.get(`${setId}\0${source}`);
      if (memberId) {
        surface.chooseKeeper(setId, memberId);
      }
    },
    [memberIdBySetSource, surface],
  );

  /** The bulk form of the same choice, resolved through one member lookup. */
  const keepManyBySource = useCallback(
    (choices: readonly { setId: string; source: string }[]) => {
      surface.chooseKeepers(
        choices.flatMap((choice) => {
          const memberId = memberIdBySetSource.get(`${choice.setId}\0${choice.source}`);
          return memberId ? [{ groupId: choice.setId, memberId }] : [];
        }),
      );
    },
    [memberIdBySetSource, surface],
  );

  const groupsById = useMemo(
    () => new Map(scopedGroups.map((group) => [group.group_id, group])),
    [scopedGroups],
  );
  const groupFor = useCallback(
    (setId: string): DuplicateGroup | undefined => groupsById.get(setId),
    [groupsById],
  );
  // Indexed once per set: a set can hold hundreds of copies, each looked up by path.
  const memberFor = useMemo(() => {
    const indexed = new Map<string, Map<string, GroupMember>>();
    return (setId: string, source: string): GroupMember | undefined => {
      let members = indexed.get(setId);
      if (members === undefined) {
        members = new Map(
          groupsById.get(setId)?.members.map((member) => [member.observed_path, member]),
        );
        indexed.set(setId, members);
      }
      return members.get(source);
    };
  }, [groupsById]);

  /** Apply bulk rules only to sets with measured catalog facts. */
  const keepSourceByRule = useCallback(
    (setId: string, policy: import("@/services/api").KeeperPolicyId): string | null => {
      const group = groupFor(setId);
      if (group === undefined) return null;
      const memberId = applyKeeperPolicy(group, policy);
      return group.members.find((member) => member.member_id === memberId)?.observed_path ?? null;
    },
    [groupFor],
  );

  /** The sets still waiting on somebody, shared by both surfaces. */
  const openSets = useMemo(() => allSets.filter(isOpenSet), [allSets]);

  /**
   * What Browse's filters leave, in every folder: a file they hide is not acted
   * on, while a file in another folder may still be compared with this one.
   */
  const unfiltered = useMemo(
    () =>
      new Set(
        filterEntries(entries, { search: surface.search, media, show }).flatMap((entry) =>
          (entry.kind === "file" ? [entry.row] : entry.rows).map((row) => row.source),
        ),
      ),
    [entries, media, show, surface.search],
  );
  const selectedSets = useMemo(
    () =>
      allSets.filter(
        (entry) =>
          surface.selectedSetIds.has(entry.id) &&
          !entry.hasBaseline &&
          entry.rows.some((row) => unfiltered.has(row.source)),
      ),
    [allSets, surface.selectedSetIds, unfiltered],
  );
  const selectedRows = useMemo(
    () => surface.selectedRows.filter((row) => unfiltered.has(row.source)),
    [surface.selectedRows, unfiltered],
  );

  /** Sets the rule cannot decide, split by the reason it cannot. */
  const individualOnly = useMemo(() => {
    const rest = queue.filter((entry) => isUndecidedState(entry.decisionState));
    return {
      unrankable: rest.filter((entry) => entry.origin === "catalog").length,
      unmeasured: rest.filter((entry) => entry.origin === "plan").length,
    };
  }, [queue]);

  /** "These are not duplicates": every copy is kept and placed on its own. */
  const keepAll = useCallback(
    (setId: string) => {
      surface.markNotDuplicates(setId);
    },
    [surface],
  );

  const comparableFor = useCallback(
    (row: ReviewRow): ComparableFile => {
      const member = row.stack ? memberFor(row.stack.id, row.source) : undefined;
      return member
        ? {
            ...comparableFromMember(member, row.dateSource),
            companionCount: row.companionCount,
            unitId: row.unitId,
            unitPrimary: row.unitId ? row.unitPrimary : null,
            companions: row.companions,
            unitWarnings: row.unitWarnings,
            destination: row.destination,
            plannedStatus: row.status,
            coveredBy: row.coveredBy,
            coveredPath: row.coveredPath,
            cannotKeep: row.stack?.cannotKeep,
          }
        : { ...comparableFromRow(row), cannotKeep: row.stack?.cannotKeep };
    },
    [memberFor],
  );

  const sizeOf = useCallback((row: ReviewRow) => dimensions(comparableFor(row)), [comparableFor]);

  /**
   * Two copies stand side by side; three or more meet the best one in turn.
   *
   * The members are put in the screen's sort order first, because that order is
   * what the letters name. Taking them in the catalogue's own member order
   * instead let the two disagree: the queue lists a set's copies through
   * `sortRows`, so in a set whose third row on screen was the catalogue's first,
   * comparing it opened on "A" while walking to it with Next pair called the
   * same file "C". A letter has to mean the same copy in every surface that
   * shows one.
   */
  const openCompare = useCallback(
    (rows: [ReviewRow, ReviewRow] | null) => {
      if (rows === null) return;
      const [left, right] = rows;
      const sharedSet = sharedSetId(left, right);
      const sharedEntry =
        sharedSet === null ? undefined : allSets.find((entry) => entry.id === sharedSet);
      const proposedRow = sharedEntry?.proposedKeeper ?? null;
      const proposedFile = proposedRow === null ? null : comparableFor(proposedRow);
      const members = sharedEntry
        ? sortRows(sharedEntry.rows, surface.sort, locale).map((row) => comparableFor(row))
        : [comparableFor(left), comparableFor(right)];
      const confirmedRow =
        sharedEntry?.hasBaseline === true || sharedEntry?.decisionKind === "keeper"
          ? sharedEntry.keeper
          : null;
      setCompareRefusal(null);
      setComparing({
        members,
        contest:
          members.length > 2
            ? startContest(
                [left.source, right.source],
                confirmedRow?.source ?? proposedRow?.source ?? null,
              )
            : null,
        setId: sharedSet,
        recommendedId: proposedFile?.id ?? null,
        decisionLocked: sharedEntry?.hasBaseline === true,
      });
    },
    [allSets, comparableFor, locale, surface.sort],
  );

  /** Compare a set's members independently of the current filter. */
  const compareSet = useCallback(
    (entry: SetEntry) => {
      const complete = allSets.find((set) => set.id === entry.id) ?? entry;
      const comparable = complete.rows.filter((row) => row.status !== "baseline");
      const first = complete.keeper ?? complete.proposedKeeper ?? comparable[0] ?? complete.rows[0];
      const second = complete.rows.find((row) => row.source !== first?.source);
      if (first === undefined || second === undefined) {
        setCompareRefusal(t("review.compare.noPartner"));
        return;
      }
      openCompare([first, second]);
    },
    [allSets, openCompare, t],
  );

  const updateContest = (
    change: (contest: CopyContest, members: readonly string[]) => CopyContest,
  ) =>
    setComparing((current) =>
      current?.contest
        ? {
            ...current,
            contest: change(
              current.contest,
              current.members.map((member) => member.path),
            ),
          }
        : current,
    );

  /** The two copies on screen, and what each is called within its set. */
  const comparedPair = useMemo(() => {
    if (comparing === null) return null;
    // Keep the order and letters stable, but resolve outcomes from the
    // current rows. A keeper decision must also update an already-open dialog.
    // A file can be in two sets, so the open set's own rows come first: they
    // say what this file may become *here*.
    const openSet = allSets.find((entry) => entry.id === comparing.setId);
    const currentRows = new Map(
      [...surface.rows, ...(openSet?.rows ?? [])].map((row) => [row.source, row]),
    );
    const members = comparing.members.map((member) => {
      const row = currentRows.get(member.path);
      return row ? comparableFor(row) : member;
    });
    const lettered = members.map((file, index) => ({ file, letter: memberLetter(index) }));
    const at = (path: string | undefined, fallback: number) =>
      lettered.find(({ file }) => file.path === path) ?? lettered[fallback];
    const left = at(comparing.contest?.best, 0);
    const right = at(comparing.contest?.challenger, 1);
    return {
      a: left.file,
      b: right.file,
      letterA: left.letter,
      letterB: right.letter,
      members: lettered,
    };
  }, [allSets, comparing, comparableFor, surface.rows]);
  /** What the plan really holds for the open set, not what was last asked for. */
  const comparedKeeperId = useMemo(() => {
    if (comparing === null) return null;
    const openSet = allSets.find((entry) => entry.id === comparing.setId);
    const kept = openSet?.hasBaseline || openSet?.decisionKind === "keeper" ? openSet.keeper : null;
    return kept ? comparableFor(kept).id : null;
  }, [allSets, comparing, comparableFor]);

  const comparisonNavigation = useMemo(() => {
    if (comparing?.setId === null || comparing?.setId === undefined) {
      return { previous: null, next: null };
    }
    // From the duplicate list, walk what the list shows; the open set stays in
    // even when answering it has just filtered it out.
    const listed = surface.mode === "resolve" ? new Set(queue.map((entry) => entry.id)) : null;
    const comparableSets = allSets.filter(
      (entry) =>
        entry.rows.length >= 2 &&
        (listed === null || listed.has(entry.id) || entry.id === comparing.setId),
    );
    const index = comparableSets.findIndex((entry) => entry.id === comparing.setId);
    return {
      previous: index > 0 ? comparableSets[index - 1] : null,
      next: index >= 0 && index < comparableSets.length - 1 ? comparableSets[index + 1] : null,
    };
  }, [allSets, comparing, queue, surface.mode]);

  const queueIndex = useMemo(() => {
    if (surface.queueSetId === null) return 0;
    const found = queue.findIndex((entry) => entry.id === surface.queueSetId);
    return found === -1 ? 0 : found;
  }, [queue, surface.queueSetId]);
  const currentSet = queue[queueIndex] ?? null;

  const openResolveAt = useCallback(
    (setId: string | null) => {
      // A set asked for by name is shown, whatever the list was narrowed to.
      if (setId !== null && !queue.some((entry) => entry.id === setId)) resetSetFilters();
      surface.setQueueSetId(setId);
      surface.setMode("resolve");
    },
    [queue, resetSetFilters, surface],
  );

  const [openedSetId, setOpenedSetId] = useState<string | null>(null);
  const { setDetailPath, setViewerPath } = surface;
  const detailRow = useMemo(
    () => surface.rows.find((row) => row.source === surface.detailPath) ?? null,
    [surface.detailPath, surface.rows],
  );
  /**
   * The set an open file belongs to. A file can be in an exact and a similar set;
   * the one it was opened from wins, so "Keep this one" answers the set on screen.
   */
  const setOf = useCallback(
    (row: ReviewRow | null): SetEntry | null => {
      if (row === null) return null;
      const holds = (id: string | null) =>
        allSets.find((entry) => entry.id === id && entry.rows.some((r) => r.source === row.source));
      const listed = row.stack?.decisionKind === "keep_all" ? null : (row.stack?.id ?? null);
      return holds(openedSetId) ?? holds(listed) ?? null;
    },
    [allSets, openedSetId],
  );
  const openDetail = useCallback(
    (source: string, setId: string | null = null) => {
      setOpenedSetId(setId);
      setDetailPath(source);
    },
    [setDetailPath],
  );
  const openViewer = useCallback(
    (source: string, setId: string | null = null) => {
      setOpenedSetId(setId);
      setViewerPath(source);
    },
    [setViewerPath],
  );
  const detailSet = useMemo(() => setOf(detailRow), [detailRow, setOf]);
  /**
   * Navigate within the duplicate set, or within the visible folder otherwise.
   *
   * Sorted, like every other list of a set's copies: "copy 2 of 3" has to count
   * the same order the reader just clicked in, and `paneOrder` on the other
   * branch is already sorted.
   */
  const detailScope = useMemo(
    () =>
      detailSet
        ? sortRows(detailSet.rows, surface.sort, locale).map((row) => row.source)
        : paneOrder,
    [detailSet, locale, paneOrder, surface.sort],
  );
  const detailIndex = detailRow === null ? -1 : detailScope.indexOf(detailRow.source);
  const goToDetail = useCallback(
    (index: number) => surface.setDetailPath(detailScope[index] ?? null),
    [detailScope, surface],
  );

  const viewerRow = useMemo(
    () => surface.rows.find((row) => row.source === surface.viewerPath) ?? null,
    [surface.rows, surface.viewerPath],
  );
  const viewerScope = useMemo(() => {
    if (viewerRow === null) return [];
    const set = setOf(viewerRow);
    return set ? sortRows(set.rows, surface.sort, locale).map((row) => row.source) : paneOrder;
  }, [locale, paneOrder, setOf, surface.sort, viewerRow]);
  const viewerIndex = viewerRow === null ? -1 : viewerScope.indexOf(viewerRow.source);
  const goToViewer = useCallback(
    (index: number) => surface.setViewerPath(viewerScope[index] ?? null),
    [surface, viewerScope],
  );

  const actions = selectionActions(selectedRows);

  /** A folder as a person would say it, including the synthetic branches. */
  const folderNameFor = useCallback(
    (path: string, name: string) => {
      if (path === STAYS_PATH) return t("review.browse.stays");
      const division = staysDivisionFor(path);
      if (division !== null) return t(`review.browse.stays.${division}`);
      const key = REVIEW_FOLDER_LABEL_KEYS[name];
      return key === undefined ? name : t(key);
    },
    [t],
  );

  const scopeLabel =
    surface.treePath === null || surface.treePath === ""
      ? tCount("review.browse.scopeAll", paneEntries.length, {
          count: paneEntries.length.toLocaleString(locale),
        })
      : tCount("review.browse.scopeFolder", paneEntries.length, {
          folder: folderLabel(surface.treePath, t),
          count: paneEntries.length.toLocaleString(locale),
        });

  // Destructure stable dependencies; `surface` is a new object each render.
  const {
    clearSelection,
    clearSetSelection,
    selectAllVisible,
    selectSets,
    selected,
    selectedSetIds,
  } = surface;
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (surface.mode !== "browse" || event.defaultPrevented) return;
      const target = event.target as HTMLElement | null;
      if (target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)) return;
      // The modal stack owns Escape while a dialog is open.
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      if (event.key === "Escape") {
        if (expandedSets.size > 0) {
          event.preventDefault();
          const ordered = [...expandedSets];
          const last = ordered[ordered.length - 1];
          if (last !== undefined) {
            setExpandedSets((current) => {
              const next = new Set(current);
              next.delete(last);
              return next;
            });
          }
          return;
        }
        if (selected.size > 0 || selectedSetIds.size > 0) {
          event.preventDefault();
          clearSelection();
          clearSetSelection();
          return;
        }
        if (paneFiltered || treeSearch !== "") {
          event.preventDefault();
          resetPaneFilters();
          setTreeSearch("");
        }
        return;
      }
      if (event.key === "a" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        selectAllVisible(paneOrder);
        selectSets(paneSetOrder);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    clearSelection,
    clearSetSelection,
    expandedSets,
    paneFiltered,
    paneOrder,
    paneSetOrder,
    resetPaneFilters,
    selectAllVisible,
    selectSets,
    selected,
    selectedSetIds,
    surface.mode,
    treeSearch,
  ]);

  // Catalog-backed membership must settle before counts are authoritative.
  if (groups.isLoading) {
    return (
      <div className="space-y-5">
        <ScreenHeader title={t("review.title")} subtitle={t("review.subtitle")} />
        <StateView
          variant="loading"
          title={t("review.catalog.loading")}
          detail={t("review.catalog.loadingHelp")}
        />
      </div>
    );
  }

  if (groups.isError) {
    const failure = extractErrorMessage(groups.error, t("review.stacksFailed"));
    return (
      <div className="space-y-5">
        <ScreenHeader title={t("review.title")} subtitle={t("review.subtitle")} />
        <StateView
          variant="error"
          title={failure.message}
          detail={t("review.stacksFailedHelp")}
          code={failure.code}
          onRetry={groups.refetch}
        />
      </div>
    );
  }

  return (
    <div className="fill-screen flex flex-col gap-3">
      {/* One line: what this is, what it would do, and the way to redo it. */}
      <header className="-mb-1 flex items-center gap-3">
        <h1
          id="current-stage-heading"
          className="shrink-0 text-base font-semibold leading-tight text-foreground"
        >
          {t("review.title")}
        </h1>
        <p className="min-w-0 flex-1 truncate text-xs text-muted-foreground" title={summary}>
          {summary}
        </p>
        {onRecalculate && (
          <Button
            variant="outline"
            size="sm"
            className="shrink-0"
            onClick={() => {
              if (surface.decisions.size > 0 || surface.tagEdits.size > 0) setAskRecalculate(true);
              else onRecalculate(false);
            }}
          >
            {t("plan.recalculate")}
          </Button>
        )}
      </header>

      <RecalculateDialog
        open={askRecalculate}
        decided={surface.decisions.size}
        onClose={() => setAskRecalculate(false)}
        onConfirm={(reset) => {
          setAskRecalculate(false);
          onRecalculate?.(reset);
        }}
      />

      {(planPersistenceState === "error" || surface.persistenceState === "error") && (
        <StateView
          variant="error"
          compact
          title={t("review.persistence.title")}
          detail={
            planPersistenceError ?? surface.persistenceError ?? t("review.persistence.saveFailed")
          }
          onRetry={
            planPersistenceState === "error" ? onRetryPlanPersistence : surface.retryPersistence
          }
        />
      )}

      {/* A save that is genuinely taking time, and only that one.
          Every durable change writes to the backend, and "which dialog is open"
          is one of them — so opening a detail or compare dialog started a save
          that finished within a frame or two, and this line appeared and
          vanished in that time, shoving the whole workbench down and back up
          and briefly giving the page a scrollbar. `useDelayedFlag` waits for
          the save to be worth mentioning; the row is reserved either way, so
          saying it never moves anything. */}
      {slowSave && (
        <p role="status" className="text-xs text-muted-foreground">
          {t("review.persistence.saving")}
        </p>
      )}

      {compareRefusal !== null && (
        <StateView
          variant="info"
          compact
          title={compareRefusal}
          action={
            <Button variant="ghost" size="sm" onClick={() => setCompareRefusal(null)}>
              {t("common.dismiss")}
            </Button>
          }
        />
      )}

      <UnscannedPaths result={result} />

      <section className="fill-pane overflow-hidden rounded-window border border-border bg-card">
        <div className="flex h-10 shrink-0 items-end border-b border-border px-3">
          <div
            className="flex h-10 shrink-0 items-end gap-1"
            role="tablist"
            aria-label={t("review.mode")}
          >
            {(
              [
                ["browse", t("review.mode.browse")],
                ["resolve", t("review.mode.resolve")],
              ] as const
            ).map(([mode, label]) => {
              const selected = surface.mode === mode;
              return (
                <button
                  key={mode}
                  id={`review-tab-${mode}`}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  aria-controls="review-workbench-panel"
                  tabIndex={selected ? 0 : -1}
                  onClick={() => {
                    // Opening the queue moves the focus into it; pressing its tab
                    // once more has to do the same, or the number keys go quiet.
                    if (selected) {
                      document
                        .querySelector<HTMLElement>("[data-review-queue]")
                        ?.focus({ preventScroll: true });
                    } else surface.setMode(mode as ReviewMode);
                  }}
                  onKeyDown={(event) => {
                    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
                    event.preventDefault();
                    const nextMode: ReviewMode = mode === "browse" ? "resolve" : "browse";
                    surface.setMode(nextMode);
                    window.requestAnimationFrame(() => {
                      document.getElementById(`review-tab-${nextMode}`)?.focus();
                    });
                  }}
                  className={cn(
                    "relative flex h-[39px] items-center gap-2 px-3 text-xs font-semibold transition-colors",
                    "after:absolute after:inset-x-2 after:bottom-[-1px] after:h-0.5 after:bg-transparent",
                    "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    selected
                      ? "text-foreground after:bg-primary"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {label}
                  {mode === "resolve" && (
                    <span
                      className={cn(
                        "min-w-5 rounded-control px-2 py-0.5 text-center text-3xs font-semibold tabular-nums",
                        stats.outstanding > 0
                          ? "bg-tint-warning text-warning"
                          : "bg-tint-success text-success",
                      )}
                    >
                      {stats.outstanding > 0
                        ? t("review.mode.open", { count: stats.outstanding })
                        : t("review.mode.allDecided")}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>

        <div
          id="review-workbench-panel"
          role="tabpanel"
          aria-labelledby={`review-tab-${surface.mode}`}
          className="flex min-h-0 flex-1 flex-col bg-background"
        >
          {groups.partialIndex && (
            <StateView
              variant="partial"
              compact
              title={t("review.partialIndex.title")}
              detail={t("review.partialIndex.detail")}
            />
          )}
          {groups.truncated && (
            <p
              role="status"
              className="flex items-start gap-2 border-b border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning"
            >
              <FiAlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              <span>
                <span className="font-medium">
                  {t("review.truncated.title", { count: groups.groups.length })}
                </span>{" "}
                {t("review.truncated.detail")}
              </span>
            </p>
          )}
          {surface.rows.length === 0 ? (
            <StateView
              variant="empty"
              title={t("review.nothingScanned")}
              detail={t("review.nothingScannedHelp")}
              action={
                <Button size="sm" onClick={onRerunPreview}>
                  {t("preview.action")}
                </Button>
              }
            />
          ) : surface.mode === "resolve" ? (
            <ResolveQueue
              sizeOf={sizeOf}
              queue={queue}
              allSets={allSets}
              current={currentSet}
              index={queueIndex}
              onOpenSet={(setId) => surface.setQueueSetId(setId)}
              onKeep={chooseKeeperBySource}
              onKeepMany={keepManyBySource}
              onKeepAll={keepAll}
              onKeepAllMany={surface.markManyNotDuplicates}
              onReset={surface.clearDecision}
              onResetMany={surface.clearDecisions}
              onResetAll={() =>
                surface.clearDecisions(
                  queue.filter((entry) => !entry.hasBaseline).map((entry) => entry.id),
                )
              }
              onComparePair={(a, b) => openCompare([a, b])}
              onOpenDetail={(source) => openDetail(source, currentSet?.id)}
              onEnlarge={(source) => openViewer(source, currentSet?.id)}
              onBackToBrowse={() => surface.setMode("browse")}
              rule={surface.keepPolicy}
              onRule={surface.setKeepPolicy}
              proposalCount={openProposals.size}
              onAcceptAllProposals={() => surface.acceptProposals(openProposals)}
              selectedSetIds={surface.selectedSetIds}
              onToggleSetSelection={surface.toggleSetSelection}
              onSelectSets={surface.selectSets}
              onClearSetSelection={surface.clearSetSelection}
              keepSourceByRule={keepSourceByRule}
              individualOnly={individualOnly}
              destinationRoot={config.target_directory}
              sort={surface.sort}
              onSort={surface.setSort}
              onResetFilters={setsFiltered ? resetSetFilters : undefined}
              filters={
                <SetFilters
                  search={setSearchText}
                  onSearch={setSetSearchText}
                  state={setState}
                  onState={setSetState}
                  kind={setKind}
                  onKind={setSetKind}
                  shown={queue.length}
                  total={allSets.length}
                  onReset={setsFiltered ? resetSetFilters : undefined}
                />
              }
            />
          ) : (
            <div className="grid min-h-0 min-w-0 flex-1 md:grid-cols-[13rem_minmax(0,1fr)] md:grid-rows-[minmax(0,1fr)] lg:grid-cols-[17rem_minmax(0,1fr)]">
              <div className="min-h-0 min-w-0 border-b border-border bg-card md:border-b-0 md:border-r">
                <DestinationTree
                  root={tree}
                  destinationRoot={config.target_directory}
                  selectedPath={surface.treePath}
                  onSelect={surface.setTreePath}
                  outOfScopeSets={groups.tally?.outOfScope ?? 0}
                  onOpenSources={onOpenSources}
                  revealOutOfScope={
                    (result.excluded_root_ids?.length ?? 0) > 0 ||
                    (result.excluded_roots?.length ?? 0) > 0
                  }
                  query={treeSearch}
                  onQueryChange={setTreeSearch}
                  embedded
                />
              </div>

              <div className="flex min-h-0 min-w-0 flex-col">
                {/* Breadcrumbs and tree selection share one path. */}
                <div className="flex min-h-[3.25rem] shrink-0 flex-wrap items-center gap-2 border-b border-border bg-card px-3 py-2">
                  {/* Its own line below `sm`. The trail asked for 12rem and
                      the toolbar beside it for a search field and two selects
                      that will not shrink; on a 360px window the two claims
                      exceeded the row and the sort control came down on top
                      of the trail's first crumb. */}
                  <nav
                    aria-label={t("review.browse.trail")}
                    className="flex min-w-0 basis-full items-center gap-1 overflow-hidden text-xs lg:min-w-[8rem] lg:flex-1 lg:basis-0"
                  >
                    <button
                      type="button"
                      onClick={() => surface.setTreePath(null)}
                      className="inline-flex min-h-6 shrink-0 items-center rounded-control px-1 py-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {t("review.tree.root")}
                    </button>
                    {surface.treePath !== null &&
                      surface.treePath !== "" &&
                      folderTrail(surface.treePath).map((step, index, all) => (
                        <span key={step.path} className="flex min-w-0 items-center gap-1">
                          <FiChevronRight className="h-3 w-3 shrink-0 text-faint" aria-hidden />
                          {index === all.length - 1 ? (
                            <span
                              aria-current="location"
                              className="truncate px-1 py-0.5 font-semibold text-foreground"
                            >
                              {folderNameFor(step.path, step.name)}
                            </span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => surface.setTreePath(step.path)}
                              className="inline-flex min-h-6 items-center truncate rounded-control px-1 py-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            >
                              {folderNameFor(step.path, step.name)}
                            </button>
                          )}
                        </span>
                      ))}
                  </nav>
                  <ReviewToolbar
                    search={surface.search}
                    onSearch={surface.setSearch}
                    filters={
                      <PaneFilters
                        media={media}
                        onMedia={setMedia}
                        show={show}
                        onShow={setShow}
                        onReset={paneFiltered ? resetPaneFilters : undefined}
                      />
                    }
                    view={surface.view}
                    onView={surface.setView}
                    sort={surface.sort}
                    onSort={surface.setSort}
                    scopeLabel={scopeLabel}
                    selectedCount={selectedRows.length}
                    onClearSelection={surface.clearSelection}
                    selectionActions={[
                      {
                        label: t("review.keepOnlyThis"),
                        enabled: actions.canKeepOnlyThis,
                        reason: actions.reasons.keepOnlyThis
                          ? t(`review.selection.reason.${actions.reasons.keepOnlyThis}`)
                          : undefined,
                        onClick: () => {
                          const row = selectedRows[0];
                          if (row?.stack) chooseKeeperBySource(row.stack.id, row.source);
                        },
                      },
                      {
                        label: t("review.compare"),
                        enabled: actions.canCompare,
                        reason: actions.reasons.compare
                          ? t(`review.selection.reason.${actions.reasons.compare}`)
                          : undefined,
                        onClick: () => openCompare(comparePair(selectedRows)),
                      },
                    ]}
                  />
                </div>

                <div className="flex min-h-0 flex-1 flex-col">
                  <BrowseDecisionBar
                    allSets={allSets}
                    openSets={openSets}
                    proposalCount={surface.proposals.size}
                    undecidedCount={stats.undecided}
                    rule={surface.keepPolicy}
                    ruleLabel={t(`config.keeper.${surface.keepPolicy}`)}
                    onRule={surface.setKeepPolicy}
                    onAcceptAll={() => {
                      surface.acceptProposals();
                    }}
                    selectedSets={selectedSets}
                    keepSourceByRule={keepSourceByRule}
                    onKeepMany={keepManyBySource}
                    onKeepAllMany={(ids) => {
                      surface.markManyNotDuplicates(ids);
                    }}
                    onReviewSelected={() => openResolveAt(selectedSets[0]?.id ?? null)}
                    onReviewSets={() => openResolveAt(null)}
                    onClearSelection={surface.clearSetSelection}
                    onClearDecisions={surface.clearDecisions}
                  />

                  {paneEntries.length === 0 ? (
                    <StateView
                      variant="empty"
                      title={t(
                        paneFiltered ? "review.browse.filterEmpty" : "review.browse.folderEmpty",
                      )}
                      action={
                        paneFiltered ? (
                          <Button variant="outline" size="sm" onClick={resetPaneFilters}>
                            {t("filter.reset")}
                          </Button>
                        ) : undefined
                      }
                    />
                  ) : (
                    <BrowsePane
                      entries={paneEntries}
                      view={surface.view}
                      selectedPath={surface.treePath}
                      onSelectPath={surface.setTreePath}
                      folderLabel={folderNameFor}
                      selected={surface.selected}
                      selectedSetIds={surface.selectedSetIds}
                      expandedSets={expandedSets}
                      onToggleSet={(setId) =>
                        setExpandedSets((current) => {
                          const next = new Set(current);
                          if (next.has(setId)) next.delete(setId);
                          else next.add(setId);
                          return next;
                        })
                      }
                      onToggleSetSelection={surface.toggleSetSelection}
                      onToggle={(source, shiftKey) => surface.toggle(source, shiftKey, paneOrder)}
                      sort={surface.sort}
                      onOpenDetail={openDetail}
                      onEnlarge={openViewer}
                      onResolveSet={openResolveAt}
                      onKeep={chooseKeeperBySource}
                      onKeepAll={keepAll}
                      onCompare={compareSet}
                      destinationRoot={config.target_directory}
                    />
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      </section>

      {detailRow && (
        <DetailView
          row={detailRow}
          set={detailSet}
          aiTags={editableAiTags(detailRow, surface.tagEdits)}
          aiTagsEdited={surface.tagEdits.has(detailRow.source)}
          onAiTagsChange={(tags) => surface.setAiTags(detailRow.source, tags)}
          onAiTagsReset={() => surface.resetAiTags(detailRow.source)}
          scope={
            detailSet !== null
              ? { kind: "set", index: detailIndex, total: detailScope.length }
              : { kind: "folder", index: detailIndex, total: detailScope.length }
          }
          onEnlarge={() => surface.setViewerPath(detailRow.source)}
          onPrevious={detailIndex > 0 ? () => goToDetail(detailIndex - 1) : null}
          onNext={
            detailIndex >= 0 && detailIndex < detailScope.length - 1
              ? () => goToDetail(detailIndex + 1)
              : null
          }
          onKeepThis={
            detailSet !== null &&
            !detailSet.hasBaseline &&
            detailSet.rows.find((row) => row.source === detailRow.source)?.stack?.cannotKeep !==
              true &&
            detailRow.status !== "baseline"
              ? () => {
                  chooseKeeperBySource(detailSet.id, detailRow.source);
                  surface.setDetailPath(null);
                }
              : null
          }
          onOpenInResolve={
            detailSet !== null
              ? () => {
                  surface.setDetailPath(null);
                  openResolveAt(detailSet.id);
                }
              : null
          }
          onOpenSetting={onOpenSetting}
          onRerunPreview={onRerunPreview}
          onClose={() => surface.setDetailPath(null)}
        />
      )}

      {comparing && comparedPair && (
        <CompareModal
          a={comparedPair.a}
          b={comparedPair.b}
          keeperId={comparedKeeperId}
          setId={comparing.setId}
          setMemberCount={comparing.members.length}
          recommendedId={comparing.recommendedId}
          decisionLocked={comparing.decisionLocked}
          onClose={() => setComparing(null)}
          saving={surface.persistenceState === "saving"}
          saveError={surface.persistenceError}
          onRetrySave={surface.retryPersistence}
          onKeep={(memberId) => {
            const path = comparedPair.members.find(({ file }) => file.id === memberId)?.file.path;
            if (comparing.setId && path) chooseKeeperBySource(comparing.setId, path);
          }}
          onKeepBoth={() => {
            if (comparing.setId) keepAll(comparing.setId);
          }}
          onOpenDetail={(path) => {
            setComparing(null);
            openDetail(path, comparing.setId);
          }}
          onEnlarge={(path) => openViewer(path, comparing.setId)}
          onPreviousSet={
            comparisonNavigation.previous ? () => compareSet(comparisonNavigation.previous!) : null
          }
          onNextSet={
            comparisonNavigation.next ? () => compareSet(comparisonNavigation.next!) : null
          }
          letterA={comparedPair.letterA}
          letterB={comparedPair.letterB}
          contest={
            comparing.contest
              ? {
                  members: comparedPair.members,
                  compared: comparing.contest.compared,
                  onBetter: (path) =>
                    updateContest((contest, members) => answerContest(contest, members, path)),
                  onShow: (path) => updateContest((contest) => showInContest(contest, path)),
                }
              : null
          }
        />
      )}

      {/* The modal stack returns focus to the viewer's source dialog. */}
      {viewerRow && (
        <MediaViewer
          path={viewerRow.source}
          name={viewerRow.name}
          destination={viewerRow.destination}
          position={viewerIndex === -1 ? null : { index: viewerIndex, total: viewerScope.length }}
          onPrevious={viewerIndex > 0 ? () => goToViewer(viewerIndex - 1) : null}
          onNext={
            viewerIndex >= 0 && viewerIndex < viewerScope.length - 1
              ? () => goToViewer(viewerIndex + 1)
              : null
          }
          onClose={() => surface.setViewerPath(null)}
        />
      )}
    </div>
  );
}

/** A tree path as a person would say it, including the synthetic branches. */
function folderLabel(path: string, t: ReturnType<typeof useI18n>["t"]): string {
  if (path === STAYS_PATH) return t("review.browse.stays");
  const division = staysDivisionFor(path);
  return division === null ? path : t(`review.browse.stays.${division}`);
}
