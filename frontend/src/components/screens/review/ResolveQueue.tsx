/**
 * The decision queue: one duplicate set at a time, and the copies inside it.
 *
 * Choosing a keeper used to take two gestures — activate a copy to draft it,
 * then press "Confirm selection" in a bar at the bottom of the pane. That bar
 * was the only place the set could actually be decided, so the decision lived
 * as far from the copies as the layout allowed, and fifteen sets cost thirty
 * presses. It also contradicted the surface's own contract: a keeper is chosen
 * *by activating the copy*, and there must be no separate command control that
 * acts on a set without naming the copy it would choose.
 *
 * So the three things a person does here — keep this one, compare it against
 * another, say these are not duplicates — are on the copies and immediately
 * under them, and every one of them is a single press. None of those is
 * confirmed, because none of them is irreversible: a decision states itself
 * where it was taken and can be cleared in one press from the same place.
 *
 * "Clear all decisions" is the one exception, and it is an exception for the
 * reason the others are not: undoing it means finding and re-deciding every
 * set by hand. One press, no dialog, and an afternoon of choices was gone.
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { FiArrowLeft, FiArrowRight } from "react-icons/fi";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import {
  AcceptRecommendationsDialog,
  SelectionDecisionsDialog,
} from "@/components/screens/review/BulkDecideDialog";
import { CopyRow } from "@/components/screens/review/CopyRow";
import { ResolveToolbar } from "@/components/screens/review/ResolveToolbar";
import { SetQueueList } from "@/components/screens/review/SetQueueList";
import { Button } from "@/components/ui/button";
import { Tooltip } from "@/components/ui/tooltip";
import { useFocusedLine } from "@/hooks/useFocusedLine";
import { useVirtualWindow } from "@/hooks/useVirtualWindow";
import { useI18n } from "@/i18n/I18nContext";
import { isDecidedState } from "@/lib/duplicateDecisions";
import { mediaKind } from "@/lib/mediaKind";
import { isOpenSet, type SetEntry } from "@/lib/reviewBrowse";
import { folderTail, type ReviewRow } from "@/lib/reviewRows";
import { sortRows, type ReviewSort } from "@/lib/reviewSort";
import type { KeeperPolicyId } from "@/types/api";

export interface CopyStrengths {
  /** "3024 × 4032", or null when it was never measured. */
  resolution: string | null;
  mostPixels: boolean;
  largest: boolean;
  newest: boolean;
}

/** The highest value, or null when one is unknown or all are equal: then nobody wins. */
function winning<T extends string | number>(values: readonly (T | null)[]): T | null {
  let highest: T | null = null;
  let differ = false;
  for (const value of values) {
    if (value === null) return null;
    differ ||= highest !== null && value !== highest;
    if (highest === null || value > highest) highest = value;
  }
  return differ ? highest : null;
}

/** Which measured facts each copy wins within its set. Never a verdict on quality. */
function strengthsIn(
  rows: readonly ReviewRow[],
  sizeOf: (row: ReviewRow) => { width: number; height: number } | null,
): (row: ReviewRow) => CopyStrengths {
  const area = (candidate: ReviewRow) => {
    const size = sizeOf(candidate);
    return size && size.width * size.height;
  };
  const pixels = winning(rows.map(area));
  const bytes = winning(rows.map((row) => row.sizeBytes));
  const date = winning(rows.map((row) => row.date));
  return (row) => {
    const own = sizeOf(row);
    return {
      resolution: own && `${own.width} × ${own.height}`,
      mostPixels: pixels !== null && area(row) === pixels,
      largest: bytes !== null && row.sizeBytes === bytes,
      newest: date !== null && row.date === date,
    };
  };
}

/**
 * The copy a row's Compare opens against.
 *
 * For a pair — which is most duplicate sets — that is simply the other copy,
 * so comparing two copies is one press from either of them. Beyond a pair it
 * is the copy currently in the running: the settled keeper, else the rule's
 * recommendation, else the first other copy. The comparison itself can then
 * walk the remaining members from inside the dialog.
 */
function comparePartner(entry: SetEntry, row: ReviewRow): ReviewRow | null {
  const others = entry.rows.filter((candidate) => candidate.source !== row.source);
  if (others.length === 0) return null;
  if (others.length === 1) return others[0];
  const running = entry.keeper ?? entry.proposedKeeper;
  return running !== null && running.source !== row.source ? running : others[0];
}

/** What has been decided about a set, in the shape Undo needs to restore it. */
interface Decided {
  keepAll: boolean;
  source: string;
}

function decidedAs(entry: SetEntry): Decided | null {
  if (entry.decisionKind === "keep_all") return { keepAll: true, source: "" };
  if (entry.decisionKind !== "keeper" || !entry.keeper) return null;
  return { keepAll: false, source: entry.keeper.source };
}

interface ResolveQueueProps {
  /** Measured pixel dimensions of a copy, or null when unknown. */
  sizeOf: (row: ReviewRow) => { width: number; height: number } | null;
  queue: SetEntry[];
  allSets: SetEntry[];
  current: SetEntry | null;
  index: number;
  onOpenSet: (setId: string) => void;
  onKeep: (setId: string, source: string) => void;
  onKeepMany?: (choices: readonly { setId: string; source: string }[]) => void;
  onKeepAll: (setId: string) => void;
  onKeepAllMany?: (setIds: readonly string[]) => void;
  onReset?: (setId: string) => void;
  onResetAll?: () => void;
  onResetMany?: (ids: readonly string[]) => void;
  /** Compare any two copies, from the pair of rows that named them. */
  onComparePair: (a: ReviewRow, b: ReviewRow) => void;
  onOpenDetail: (source: string) => void;
  /** Look at one copy full screen. */
  onEnlarge: (source: string) => void;
  onBackToBrowse: () => void;
  rule: KeeperPolicyId;
  onRule: (rule: KeeperPolicyId) => void;
  proposalCount: number;
  onAcceptAllProposals: () => void;
  selectedSetIds: ReadonlySet<string>;
  onToggleSetSelection: (setId: string) => void;
  onSelectSets: (setIds: readonly string[]) => void;
  onClearSetSelection: () => void;
  keepSourceByRule: (setId: string, rule: KeeperPolicyId) => string | null;
  individualOnly: { unrankable: number; unmeasured: number };
  /** Library root, stripped from destinations so rows show the tail. */
  destinationRoot: string;
  /** The screen-wide order, shared with Browse. */
  sort: ReviewSort;
  onSort: (sort: ReviewSort) => void;
  /** The list's own search and filters, drawn at its top. */
  filters?: ReactNode;
  /** Present while they hide sets; `queue` is then shorter than `allSets`. */
  onResetFilters?: () => void;
}

export function ResolveQueue({
  sizeOf,
  queue,
  allSets,
  current,
  index,
  onOpenSet,
  onKeep,
  onKeepMany,
  onKeepAll,
  onKeepAllMany,
  onReset,
  onResetAll,
  onResetMany,
  onComparePair,
  onOpenDetail,
  onEnlarge,
  onBackToBrowse,
  rule,
  onRule,
  proposalCount,
  onAcceptAllProposals,
  selectedSetIds,
  onToggleSetSelection,
  onSelectSets,
  onClearSetSelection,
  keepSourceByRule,
  individualOnly,
  destinationRoot,
  sort,
  onSort,
  filters,
  onResetFilters,
}: ResolveQueueProps) {
  const { t, tCount, locale } = useI18n();
  const containerRef = useRef<HTMLDivElement>(null);
  const [bulkScope, setBulkScope] = useState<"selection" | "recommendations" | null>(null);
  const [resetAllAsked, setResetAllAsked] = useState(false);
  /** The decision just taken from this pane, which one press takes back. */
  const [lastDecision, setLastDecision] = useState<{
    setId: string;
    text: string;
    /** What was decided: Undo is offered only while that is still so. */
    made: Decided;
    before: Decided | null;
  } | null>(null);

  const currentResolved =
    current !== null && (current.hasBaseline || isDecidedState(current.decisionState));
  /** "Not duplicates" keeps every copy; a keeper decision keeps exactly one. */
  const currentDistinct = current?.decisionKind === "keep_all";
  const soleKeeper =
    current !== null && (current.hasBaseline || current.decisionKind === "keeper")
      ? (current.keeper?.source ?? null)
      : null;

  // `queue` arrives in the panel's one order — the list, the position
  // indicator and the arrow keys all read it, so it is not re-sorted here.
  const orderedSets = queue;
  const { pinnedIndex, trackFocus } = useFocusedLine(
    useMemo(() => orderedSets.map((entry) => ({ key: entry.id })), [orderedSets]),
  );
  const setWindow = useVirtualWindow({
    pinnedIndex,
    count: orderedSets.length,
    estimateSize: 64,
    maxHeight: 512,
    overscan: 6,
    anchorKey: orderedSets[0]?.id ?? null,
  });

  // Opening a set from Browse also brings its row into the virtualized index.
  useEffect(() => {
    if (current === null || setWindow.scrollRef.current === null) return;
    const currentIndex = orderedSets.findIndex((entry) => entry.id === current.id);
    if (currentIndex < 0) return;
    const top = currentIndex * 64;
    const bottom = top + 64;
    const element = setWindow.scrollRef.current;
    const moveTo = (nextTop: number) => {
      if (typeof element.scrollTo === "function") element.scrollTo({ top: nextTop });
      else element.scrollTop = nextTop;
    };
    if (top < element.scrollTop) moveTo(top);
    else if (bottom > element.scrollTop + element.clientHeight) {
      moveTo(bottom - element.clientHeight);
    }
  }, [current, orderedSets, setWindow.scrollRef]);

  // Another set starts at its first copy, not where the last one was left.
  const copiesRef = useRef<HTMLDivElement>(null);
  const currentId = current?.id;
  useLayoutEffect(() => {
    if (copiesRef.current) copiesRef.current.scrollTop = 0;
  }, [currentId]);

  const selectableSetIds = useMemo(
    () => queue.filter((entry) => !entry.hasBaseline).map((entry) => entry.id),
    [queue],
  );
  const selectedSets = useMemo(
    // A set the filters hide is not acted on, ticked or not.
    () => queue.filter((entry) => selectedSetIds.has(entry.id) && !entry.hasBaseline),
    [queue, selectedSetIds],
  );

  const applyKeepers = useCallback(
    (choices: readonly { setId: string; source: string }[]) => {
      if (onKeepMany) onKeepMany(choices);
      else for (const choice of choices) onKeep(choice.setId, choice.source);
    },
    [onKeep, onKeepMany],
  );

  const applyKeepAll = useCallback(
    (setIds: readonly string[]) => {
      if (onKeepAllMany) onKeepAllMany(setIds);
      else for (const setId of setIds) onKeepAll(setId);
    },
    [onKeepAll, onKeepAllMany],
  );

  // Memoize the full-queue scan for bulk-action rerenders.
  const openSets = useMemo(() => queue.filter(isOpenSet), [queue]);
  const openCount = useMemo(() => allSets.filter(isOpenSet).length, [allSets]);
  const decidedCount = allSets.length - openCount;
  const resettable = queue.length - openSets.length;

  /**
   * The list stepping actually walks.
   *
   * Ticking sets is already how this screen says "these are the ones I mean" —
   * every bulk action reads exactly that selection. Stepping ignored it, so
   * picking six sets out of two hundred and then working through them meant
   * finding each one again by hand in the list. While a selection exists the
   * arrows, the keyboard and "next" all follow it; with none, they walk the
   * whole queue as before. It is the same two controls either way, which is
   * why the rail says which of the two is in force.
   */
  const scoped = selectedSets.length > 0;
  const navSets = scoped ? selectedSets : queue;
  const navIndex = current === null ? -1 : navSets.findIndex((entry) => entry.id === current.id);
  /* Out of scope — the reader opened a set that is not ticked. Going back is
     meaningless there, so only "forward into the selection" is offered. */
  const navPrevious = navIndex > 0 ? (navSets[navIndex - 1] ?? null) : null;
  const navNext = navIndex < 0 ? (navSets[0] ?? null) : (navSets[navIndex + 1] ?? null);

  // Find the next open set in one pass, wrapping once, within the scope.
  const nextOpen = useMemo(() => {
    const pool = scoped ? selectedSets : queue;
    const openInPool = pool.filter(isOpenSet);
    if (current === null) return openInPool[0];
    const from = pool.findIndex((entry) => entry.id === current.id);
    for (let i = from + 1; i < pool.length; i += 1) {
      if (isOpenSet(pool[i])) return pool[i];
    }
    return openInPool.find((entry) => entry.id !== current.id);
  }, [current, queue, scoped, selectedSets]);

  /**
   * Decide this set, then move to the next one still open.
   *
   * A queue that stays put after a decision makes every set cost two gestures
   * — decide, then navigate — and fifteen sets forty-five clicks. The set just
   * decided keeps its place in the list, so ← walks straight back to it, and
   * the last decision advances nowhere and lets the finished state show.
   */
  const decideAndAdvance = useCallback(
    (decide: () => void) => {
      const following = nextOpen;
      decide();
      if (following !== undefined && following.id !== current?.id) onOpenSet(following.id);
    },
    [current?.id, nextOpen, onOpenSet],
  );

  /**
   * Decide this set by keeping one copy — advancing only if it was still open.
   *
   * Correcting a set you have already decided is not the same act as deciding
   * one, and moving the queue on afterwards takes the reader away from the set
   * they came back to look at.
   */
  const keepCopy = useCallback(
    (source: string) => {
      if (current === null) return;
      // Choosing the kept copy again decides nothing, and must not cost Undo
      // the choice before it.
      const already = decidedAs(current);
      if (already !== null && !already.keepAll && already.source === source) return;
      const kept = current.rows.find((row) => row.source === source);
      setLastDecision({
        setId: current.id,
        made: { keepAll: false, source },
        before: decidedAs(current),
        text: t("review.resolve.keptFrom", {
          name: kept?.name ?? current.id,
          folder: kept ? folderTail(kept.folder) : "",
        }),
      });
      if (isOpenSet(current)) decideAndAdvance(() => onKeep(current.id, source));
      else onKeep(current.id, source);
    },
    [current, decideAndAdvance, onKeep, t],
  );

  // Any later decision about that set, here or in bulk, ends the offer for good:
  // coming back to the same copy by another way is a new decision.
  const stands =
    lastDecision !== null &&
    allSets.some(
      (entry) =>
        entry.id === lastDecision.setId &&
        JSON.stringify(decidedAs(entry)) === JSON.stringify(lastDecision.made),
    );
  const stoodRef = useRef<typeof lastDecision>(null);
  useEffect(() => {
    if (stands) stoodRef.current = lastDecision;
    else if (lastDecision !== null && stoodRef.current === lastDecision) setLastDecision(null);
  }, [lastDecision, stands]);
  const undoable =
    lastDecision !== null &&
    stands &&
    (lastDecision.setId === current?.id ? lastDecision.before !== null : !currentResolved)
      ? lastDecision
      : null;

  const strengths = useMemo(() => strengthsIn(current?.rows ?? [], sizeOf), [current, sizeOf]);
  const candidates = useMemo(
    () => (current === null ? [] : sortRows(current.rows, sort, locale)),
    [current, sort, locale],
  );

  const chooseByNumber = useCallback(
    (position: number): boolean => {
      const row = candidates[position];
      if (row === undefined || row.status === "baseline" || row.stack?.cannotKeep) return false;
      keepCopy(row.source);
      return true;
    },
    [candidates, keepCopy],
  );

  // Activating Resolve moves focus into the queue, the standard tab-to-panel
  // behaviour. Without it the shortcuts below — now scoped to focus-within —
  // would be dead until the user tabbed in, which is how a correct
  // accessibility fix turns into a usability regression.
  useEffect(() => {
    containerRef.current?.focus({ preventScroll: true });
  }, []);

  // Deciding by pointer removes the pressed button together with its set, and
  // the focus would fall out of the page. It belongs to the queue.
  useEffect(() => {
    if (document.activeElement !== document.body) return;
    containerRef.current?.focus({ preventScroll: true });
  }, [current?.id, undoable]);

  // WCAG 2.1.4 (Character Key Shortcuts, Level A): a shortcut bound to a single
  // unmodified character must be switchable off, remappable, or **active only
  // while the relevant component has focus**. This takes the third option.
  //
  // Widening the tag-exclusion list below would not have satisfied it. The
  // criterion is about *where focus is*, not about which element type happens
  // to swallow the key — and this queue commits keeper decisions, so a stray
  // `3` typed at a button elsewhere on the screen used to change which file the
  // next confirmation would keep.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const container = containerRef.current;
      if (container === null || !container.contains(document.activeElement)) return;

      const target = event.target as HTMLElement | null;
      if (
        target?.isContentEditable ||
        target?.tagName === "TEXTAREA" ||
        target?.tagName === "SELECT" ||
        (target?.tagName === "INPUT" &&
          !["button", "checkbox", "radio", "range", "submit"].includes(
            (target as HTMLInputElement).type,
          ))
      ) {
        return;
      }
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      // A held key repeats, and each decision opens the next set: one long press
      // would decide sets nobody has looked at.
      if (event.repeat && /^[1-9]$/.test(event.key)) return;
      // The same two steps the header's arrows take, so the keyboard and the
      // pointer cannot disagree about what "next set" means under a selection.
      if (event.key === "ArrowRight" && navNext !== null) {
        event.preventDefault();
        onOpenSet(navNext.id);
      } else if (event.key === "ArrowLeft" && navPrevious !== null) {
        event.preventDefault();
        onOpenSet(navPrevious.id);
      } else if (/^[1-9]$/.test(event.key) && chooseByNumber(Number(event.key) - 1)) {
        event.preventDefault();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [chooseByNumber, navNext, navPrevious, onOpenSet]);

  return (
    // `tabIndex={-1}` so the queue is a focus target in its own right: the
    // shortcuts above are scoped to focus-within, and a region the user cannot
    // focus is a region whose shortcuts they could never reach.
    <div
      ref={containerRef}
      data-review-queue
      tabIndex={-1}
      className="flex min-h-0 flex-1 flex-col outline-none"
      onKeyDownCapture={(event) => {
        // A held Enter presses the focused button again and again, and after a
        // decision that button already belongs to the next set.
        if (event.repeat && (event.key === "Enter" || event.key === " ")) event.preventDefault();
      }}
    >
      {/* Why a control that looks available is not. Referenced by the toolbar's
          disabled buttons, so the reason is read rather than merely implied by
          a paler colour. */}
      <p id="review-no-proposals" className="sr-only">
        {t("review.resolve.noProposals")}
      </p>
      <p id="review-nothing-decided" className="sr-only">
        {t("review.resolve.nothingDecided")}
      </p>
      <p id="review-nothing-open" className="sr-only">
        {t("review.resolve.nothingOpen")}
      </p>

      <ResolveToolbar
        rule={rule}
        onRule={onRule}
        decidedCount={decidedCount}
        totalSets={allSets.length}
        proposalCount={proposalCount}
        onAcceptAllProposals={() => setBulkScope("recommendations")}
        selectableSetIds={selectableSetIds}
        onSelectSets={onSelectSets}
        selectedSets={selectedSets}
        onClearDecisions={onResetMany}
        onOpenBulk={() => setBulkScope("selection")}
        onClearSelection={onClearSetSelection}
      />

      <AcceptRecommendationsDialog
        open={bulkScope === "recommendations"}
        allSets={allSets}
        openSets={openSets}
        rule={rule}
        ruleLabel={t(`config.keeper.${rule}`)}
        onRule={onRule}
        onAccept={onAcceptAllProposals}
        onClose={() => setBulkScope(null)}
      />
      {/* Finished, said across the top of the whole surface.
          Finishing is stated where the work was, not by replacing it: every set
          stays reachable afterwards, so a decision can still be read back or
          changed without hunting for the way in again. It used to sit inside
          the right-hand pane, above whichever set happened to be open, where it
          was both narrower than the thing it was reporting on and the first
          thing to scroll away — so the answer to "am I done?" was somewhere in
          a scroller rather than at the top of the screen. */}
      {openCount === 0 && allSets.length > 0 && (
        <p
          role="status"
          className="border-b border-border bg-card px-4 py-2 text-xs font-medium text-success"
        >
          {t("review.resolve.doneTitle")}
        </p>
      )}

      <SelectionDecisionsDialog
        open={bulkScope === "selection"}
        allSets={allSets}
        sets={selectedSets}
        rule={rule}
        ruleLabel={t(`config.keeper.${rule}`)}
        onRule={onRule}
        keepSourceByRule={keepSourceByRule}
        onKeepMany={applyKeepers}
        onKeepAllMany={applyKeepAll}
        onClose={() => setBulkScope(null)}
      />

      {/* The count is the point of the question: "clear all decisions" does not
          say whether that is one choice or ninety. */}
      <ConfirmDialog
        open={resetAllAsked}
        title={t("review.resolve.resetAll.title")}
        description={tCount("review.resolve.resetAll.description", resettable)}
        confirmLabel={t("review.resolve.resetAll.confirm")}
        cancelLabel={t("common.cancel")}
        variant="default"
        onClose={() => setResetAllAsked(false)}
        onConfirm={() => {
          setResetAllAsked(false);
          onResetAll?.();
        }}
      />

      {/* On a wide screen the workspace is bounded by the viewport and each
          pane scrolls inside it, so the decision controls are never left under
          the pinned footer and the list never scrolls the page out from under
          the set being read. Narrow screens keep the natural flow, where one
          column and one scroll are the right answer.

          The rail is 18.5rem rather than 17: each row now carries a selection
          checkbox as well as its stack, name and figures, and at the old width
          the last of those figures — "proposal waiting", the row's own state —
          was the one that got truncated away. */}
      <div className="grid min-h-0 min-w-0 flex-1 md:grid-rows-[minmax(0,1fr)] md:grid-cols-[13rem_minmax(0,1fr)] lg:grid-cols-[16rem_minmax(0,1fr)]">
        <SetQueueList
          sets={orderedSets}
          filters={filters}
          currentId={current?.id ?? null}
          decidedCount={resettable}
          selectedSetIds={selectedSetIds}
          onToggleSetSelection={onToggleSetSelection}
          onOpenSet={onOpenSet}
          sort={sort}
          onSort={onSort}
          onResetAll={onResetAll === undefined ? undefined : () => setResetAllAsked(true)}
          hasNextOpen={nextOpen !== undefined}
          onNextOpen={() => {
            if (nextOpen !== undefined) onOpenSet(nextOpen.id);
          }}
          scopedCount={scoped ? selectedSets.length : 0}
          onClearScope={onClearSetSelection}
          window={setWindow}
          trackFocus={trackFocus}
        />

        {/* `scroll-pb-*` matches the pinned decision footer: without it the
            browser scrolls a focused copy to the bottom edge, where that
            footer covers it (WCAG 2.4.11). Same reason `main` carries
            `scroll-pb-actionzone`. */}
        <div
          ref={copiesRef}
          className="min-w-0 md:overflow-y-auto md:scroll-pb-28 md:[container-type:size]"
        >
          {current === null ? (
            <div className="grid min-h-80 place-items-center p-3 text-center">
              <div>
                <p className="text-sm font-semibold text-foreground">
                  {t(onResetFilters ? "review.resolve.filterEmpty" : "review.resolve.emptyTitle")}
                </p>
                {onResetFilters ? (
                  <Button size="sm" variant="outline" className="mt-4" onClick={onResetFilters}>
                    {t("filter.reset")}
                  </Button>
                ) : (
                  <>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {t("review.resolve.doneHelp")}
                    </p>
                    <Button size="sm" variant="outline" className="mt-4" onClick={onBackToBrowse}>
                      <FiArrowLeft className="h-3.5 w-3.5" aria-hidden />
                      {t("review.resolve.backToBrowse")}
                    </Button>
                  </>
                )}
              </div>
            </div>
          ) : (
            <div className="flex min-h-full flex-col">
              <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border bg-card px-4 py-2 md:sticky md:top-0 md:z-10">
                <div className="min-w-0 basis-full sm:flex-1 sm:basis-auto">
                  <h2
                    id="review-queue-position"
                    className="truncate text-sm font-semibold text-foreground"
                  >
                    {current.setKind === "exact"
                      ? t("review.resolve.exactTitle", { count: current.rows.length })
                      : current.setKind === "similar" && current.similarity !== null
                        ? t(
                            current.rows.some((row) => mediaKind(row.source) === "video")
                              ? "review.resolve.similarVideosTitle"
                              : "review.resolve.similarTitle",
                            { count: current.rows.length, percent: current.similarity },
                          )
                        : t(`review.stack.kind.${current.setKind}`)}
                  </h2>
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={current.rows.length < 2}
                  onClick={() => {
                    const first = current.keeper ?? candidates[0];
                    const partner = first ? comparePartner(current, first) : null;
                    if (first && partner) onComparePair(first, partner);
                  }}
                >
                  {t("review.resolve.compareClosely")}
                </Button>
                <span className="text-xs tabular-nums text-muted-foreground">
                  {navIndex >= 0
                    ? t("review.resolve.positionShort", {
                        index: navIndex + 1,
                        total: navSets.length,
                      })
                    : t("review.resolve.positionShort", { index: index + 1, total: queue.length })}
                </span>
                <div className="flex">
                  <Tooltip label={t("review.resolve.previous")}>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={navPrevious === null}
                      onClick={() => navPrevious && onOpenSet(navPrevious.id)}
                      aria-label={t("review.resolve.previous")}
                    >
                      <FiArrowLeft className="h-4 w-4" aria-hidden />
                    </Button>
                  </Tooltip>
                  <Tooltip label={t("review.resolve.next")}>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={navNext === null}
                      onClick={() => navNext && onOpenSet(navNext.id)}
                      aria-label={t("review.resolve.next")}
                    >
                      <FiArrowRight className="h-4 w-4" aria-hidden />
                    </Button>
                  </Tooltip>
                </div>
              </header>

              <div className="flex-1 p-4">
                <ul className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,15rem),1fr))] gap-4">
                  {candidates.map((row, position) => (
                    <li key={row.source} className="min-w-0 max-w-2xl">
                      <CopyRow
                        row={row}
                        // The number on the button is the key that presses it.
                        position={position}
                        kept={currentDistinct || soleKeeper === row.source}
                        setAside={currentResolved && !currentDistinct && soleKeeper !== row.source}
                        keepDisabled={soleKeeper === row.source}
                        isProposed={!currentResolved && row.stack?.isProposedKeeper === true}
                        reason={
                          current.proposalRationale
                            ? t(current.proposalRationale.winningRung.key)
                            : null
                        }
                        strengths={strengths(row)}
                        onKeep={() => keepCopy(row.source)}
                        onEnlarge={() => onEnlarge(row.source)}
                        onOpenDetail={() => onOpenDetail(row.source)}
                        destinationRoot={destinationRoot}
                        locale={locale}
                      />
                    </li>
                  ))}
                </ul>

                {!currentResolved && current.proposalRationale?.limitation && (
                  <p className="mt-3 text-xs text-muted-foreground">
                    {t(current.proposalRationale.limitation.key)}
                  </p>
                )}

                {(individualOnly.unrankable > 0 || individualOnly.unmeasured > 0) && (
                  <div className="mt-2 space-y-1 text-3xs text-muted-foreground">
                    {individualOnly.unrankable > 0 && (
                      <p>{tCount("review.resolve.individualOnly", individualOnly.unrankable)}</p>
                    )}
                    {individualOnly.unmeasured > 0 && (
                      <p>{tCount("review.resolve.unmeasuredOnly", individualOnly.unmeasured)}</p>
                    )}
                  </div>
                )}
              </div>

              <div className="flex min-h-14 flex-wrap items-center gap-2 border-t border-border bg-card px-4 py-2 md:sticky md:bottom-0 md:z-10">
                <p className="mr-auto min-w-0 text-xs text-muted-foreground" aria-live="polite">
                  {undoable !== null ? (
                    <span className="flex items-center gap-2">
                      <span className="truncate">{undoable.text}</span>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="text-primary"
                        onClick={() => {
                          const { setId, before } = undoable;
                          if (before === null) onReset?.(setId);
                          else if (before.keepAll) onKeepAll(setId);
                          else onKeep(setId, before.source);
                          onOpenSet(undoable.setId);
                          setLastDecision(null);
                        }}
                      >
                        {t("common.undo")}
                      </Button>
                    </span>
                  ) : current.hasBaseline ? (
                    t("review.resolve.baselineWins")
                  ) : current.decisionKind === "keep_all" ? (
                    t("review.resolve.resolvedAll")
                  ) : currentResolved ? (
                    t("review.resolve.resolvedKeeping", {
                      name: current.keeper?.name ?? current.id,
                    })
                  ) : (
                    t("review.resolve.keyboardHelp")
                  )}
                </p>
                {!current.hasBaseline && (
                  <>
                    {currentResolved && (
                      <Button size="sm" variant="ghost" onClick={() => onReset?.(current.id)}>
                        {t("review.resolve.resetOne")}
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={current.decisionKind === "keep_all"}
                      aria-describedby={
                        current.decisionKind === "keep_all"
                          ? "review-already-not-duplicates"
                          : undefined
                      }
                      onClick={() => {
                        setLastDecision({
                          setId: current.id,
                          text: t("review.resolve.keptAll"),
                          made: { keepAll: true, source: "" },
                          before: decidedAs(current),
                        });
                        if (isOpenSet(current)) decideAndAdvance(() => onKeepAll(current.id));
                        else onKeepAll(current.id);
                      }}
                    >
                      {t("review.resolve.keepAll")}
                    </Button>
                  </>
                )}
                {currentResolved && nextOpen !== undefined && (
                  <Button size="sm" onClick={() => onOpenSet(nextOpen.id)}>
                    {t("review.resolve.nextOpen")}
                  </Button>
                )}
                <p id="review-already-not-duplicates" className="sr-only">
                  {t("review.resolve.resolvedAllHelp")}
                </p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
