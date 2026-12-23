/** Browse planned folders and resolve duplicate sets in place. */

import { useMemo, useState, type FocusEvent } from "react";
import {
  FiChevronDown,
  FiChevronRight,
  FiCornerDownRight,
  FiFolder,
  FiLayers,
  FiLock,
} from "react-icons/fi";

import { StackVisual } from "@/components/screens/review/StackVisual";
import { Button } from "@/components/ui/button";
import { Thumbnail } from "@/components/ui/thumbnail";
import { Tooltip } from "@/components/ui/tooltip";
import { useGridColumns } from "@/hooks/useGridColumns";
import { useVirtualWindow } from "@/hooks/useVirtualWindow";
import { useViewportBudget } from "@/hooks/useViewportBudget";
import { useI18n } from "@/i18n/I18nContext";
import { MIN_TARGET_24 } from "@/lib/a11y";
import { formatDate } from "@/lib/dateFormatters";
import { formatBytes } from "@/lib/formatters";
import { companionRoleLabel, companionStatusLabel, plannedStatusLabel } from "@/lib/evidenceLabels";
import { formatMetadataSource } from "@/lib/metadataSource";
import { isDecidedState, isProposedState, isUndecidedState } from "@/lib/duplicateDecisions";
import { cn } from "@/lib/utils";
import {
  folderGroups,
  type BrowseEntry,
  type FolderGroup,
  type SetEntry,
} from "@/lib/reviewBrowse";
import { sortEntries, sortRows, type ReviewSort } from "@/lib/reviewSort";
import { relativeDestination, type ReviewRow } from "@/lib/reviewRows";
import { mediaUnitExplanation, mediaUnitLabel } from "@/lib/mediaUnitLabels";

export type ViewMode = "grid" | "list";

const ROW_HEIGHT = 56;
/** A row of tiles at a common window width; the real height is measured. */
const TILE_ROW_HEIGHT = 200;
const LIST_CHROME = 360;
const LIST_MIN_HEIGHT = 260;

/** One line in the list: a subfolder heading, a file, a set, or a set opened. */
type Line =
  | { kind: "group"; key: string; group: FolderGroup; label: string }
  | { kind: "file"; key: string; row: ReviewRow }
  | { kind: "set"; key: string; entry: SetEntry }
  | { kind: "setBody"; key: string; entry: SetEntry };

function flatten(
  groups: readonly FolderGroup[],
  expanded: ReadonlySet<string>,
  label: (group: FolderGroup) => string,
): Line[] {
  const lines: Line[] = [];
  for (const group of groups) {
    lines.push({ kind: "group", key: `group:${group.path}`, group, label: label(group) });
    for (const entry of group.entries) {
      if (entry.kind === "file") {
        lines.push({ kind: "file", key: entry.key, row: entry.row });
        continue;
      }
      lines.push({ kind: "set", key: entry.key, entry });
      if (expanded.has(entry.id)) {
        lines.push({ kind: "setBody", key: `${entry.key}:body`, entry });
      }
    }
  }
  return lines;
}

/** One line in the grid: a folder heading, a row of tiles, or a whole set. */
type GridLine = { key: string; group: FolderGroup; last: boolean } & (
  { kind: "group" } | { kind: "tiles"; rows: ReviewRow[] } | { kind: "set"; entry: SetEntry }
);

/** Cut each folder into rows of tiles, so the grid can be windowed like the list. */
function gridLines(groups: readonly FolderGroup[], columns: number): GridLine[] {
  const lines: GridLine[] = [];
  // Tile rows change height with the column count, so it is part of their identity.
  const prefix = `grid:${columns}:`;
  for (const group of groups) {
    const shared = { group, last: false };
    lines.push({ ...shared, kind: "group", key: `${prefix}group:${group.path}` });
    let row: ReviewRow[] | null = null;
    for (const entry of group.entries) {
      if (entry.kind === "set") {
        row = null;
        lines.push({ ...shared, kind: "set", key: prefix + entry.key, entry });
      } else if (row !== null && row.length < columns) {
        row.push(entry.row);
      } else {
        row = [entry.row];
        lines.push({ ...shared, kind: "tiles", key: prefix + entry.key, rows: row });
      }
    }
    lines[lines.length - 1].last = true;
  }
  return lines;
}

interface BrowsePaneProps {
  entries: BrowseEntry[];
  view: ViewMode;
  /** The folder being shown, which the tree and the breadcrumb also read. */
  selectedPath: string | null;
  onSelectPath: (path: string | null) => void;
  /** How a synthetic folder ("stays where it is") is named. */
  folderLabel: (path: string, name: string) => string;
  selected: ReadonlySet<string>;
  /** Set-level selection shared with Resolve's bulk actions. */
  selectedSetIds: ReadonlySet<string>;
  expandedSets: ReadonlySet<string>;
  onToggleSet: (setId: string) => void;
  onToggleSetSelection: (setId: string) => void;
  onToggle: (source: string, shiftKey: boolean) => void;
  /** The order chosen in the toolbar, applied inside each folder group. */
  sort: ReviewSort;
  onOpenDetail: (source: string) => void;
  onEnlarge: (source: string) => void;
  onResolveSet: (setId: string) => void;
  /** Deciding a set without leaving the folder it was found in. */
  onKeep: (setId: string, source: string) => void;
  onKeepAll: (setId: string) => void;
  onCompare: (entry: SetEntry) => void;
  /** Library root, stripped from planned destinations so rows show the tail. */
  destinationRoot: string;
  /** Remove a second border when the pane already sits inside Review's shell. */
  embedded?: boolean;
}

export function BrowsePane({
  entries,
  view,
  selectedPath,
  onSelectPath,
  folderLabel,
  selected,
  selectedSetIds,
  expandedSets,
  onToggleSet,
  onToggleSetSelection,
  onToggle,
  sort,
  onOpenDetail,
  onEnlarge,
  onResolveSet,
  onKeep,
  onKeepAll,
  onCompare,
  destinationRoot,
  embedded = false,
}: BrowsePaneProps) {
  const { t, locale } = useI18n();
  // Sort within destination groups without reordering the hierarchy.
  const groups = useMemo(
    () =>
      folderGroups(entries, selectedPath).map((group) => ({
        ...group,
        entries: sortEntries(group.entries, sort, locale),
      })),
    [entries, locale, selectedPath, sort],
  );
  const label = useMemo(
    () => (group: FolderGroup) =>
      group.direct ? t("review.browse.landsHere") : folderLabel(group.path, group.name),
    [folderLabel, t],
  );
  const grid = view === "grid";
  const columns = useGridColumns();
  const lines = useMemo(
    () => (grid ? [] : flatten(groups, expandedSets, label)),
    [expandedSets, grid, groups, label],
  );
  const tileLines = useMemo(
    () => (grid ? gridLines(groups, columns) : []),
    [columns, grid, groups],
  );
  const windowed: readonly { key: string }[] = grid ? tileLines : lines;
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const focusedIndex = useMemo(
    () => (focusedKey === null ? -1 : windowed.findIndex((line) => line.key === focusedKey)),
    [focusedKey, windowed],
  );
  const maxHeight = useViewportBudget({ reserved: LIST_CHROME, min: LIST_MIN_HEIGHT });

  const windowing = useVirtualWindow({
    count: windowed.length,
    estimateSize: grid ? TILE_ROW_HEIGHT : ROW_HEIGHT,
    maxHeight,
    overscan: grid ? 3 : 10,
    anchorKey: windowed[0]?.key ?? null,
    pinnedIndex: focusedIndex === -1 ? null : focusedIndex,
    // Heights are stored against the line's own key. Expanding a set inserts a
    // line and shifts every index below it; keyed by index that invalidated
    // every measured height at once, so the list re-laid itself out on the
    // estimate and snapped back a frame later — which is the jump.
    keyForIndex: (index) => windowed[index]?.key ?? String(index),
  });

  /** Keep the line that holds focus rendered while it is scrolled out of view. */
  const trackFocus = {
    onFocus: (event: FocusEvent<HTMLDivElement>) => {
      const line = (event.target as HTMLElement).closest<HTMLElement>("[data-virtual-index]");
      setFocusedKey(windowed[Number(line?.dataset.virtualIndex)]?.key ?? null);
    },
    onBlur: (event: FocusEvent<HTMLDivElement>) => {
      if (!event.currentTarget.contains(event.relatedTarget)) setFocusedKey(null);
    },
  };

  if (grid) {
    return (
      <div
        ref={windowing.scrollRef}
        onScroll={windowing.onScroll}
        {...trackFocus}
        className={cn("overflow-y-auto", !embedded && "rounded-window border border-border")}
        style={{ maxHeight }}
        role="group"
        aria-label={t("review.items")}
      >
        <div style={{ height: windowing.totalSize, position: "relative" }}>
          {windowing.virtualItems.map((virtual) => {
            const line = tileLines[virtual.index];
            if (line === undefined) return null;
            const { group } = line;
            return (
              <div
                key={line.key}
                data-virtual-index={virtual.index}
                ref={windowing.measureElement}
                className={cn(line.last && "border-b border-border")}
                style={{
                  position: "absolute",
                  top: 0,
                  left: 0,
                  right: 0,
                  transform: `translateY(${virtual.start}px)`,
                }}
              >
                {line.kind === "group" ? (
                  group.direct ? (
                    <h3 className="flex items-center gap-2 border-b border-success/40 bg-tint-success px-3 py-2 text-3xs font-semibold uppercase tracking-[0.08em] text-success">
                      <FiCornerDownRight className="h-3 w-3" aria-hidden />
                      {t("review.browse.landsHere")}
                    </h3>
                  ) : (
                    <FolderTile
                      group={group}
                      label={label(group)}
                      onOpen={() => onSelectPath(group.path)}
                      locale={locale}
                    />
                  )
                ) : line.kind === "tiles" ? (
                  // Every group draws its contents, subfolders included, so the
                  // toggle changes how the plan is drawn and not what is in it.
                  <ul
                    className={cn("grid gap-2 px-2 pt-2", line.last && "pb-2")}
                    style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
                  >
                    {line.rows.map((row) => (
                      <li key={row.source}>
                        <GridTile
                          row={row}
                          selected={selected.has(row.source)}
                          onToggle={(shiftKey) => onToggle(row.source, shiftKey)}
                          onOpenDetail={() => onOpenDetail(row.source)}
                          onEnlarge={() => onEnlarge(row.source)}
                        />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className={cn("px-2 pt-2", line.last && "pb-2")}>
                    <SetBlock
                      entry={line.entry}
                      expanded={expandedSets.has(line.entry.id)}
                      selected={selected}
                      sort={sort}
                      setSelected={selectedSetIds.has(line.entry.id)}
                      onToggleExpand={() => onToggleSet(line.entry.id)}
                      onToggleSetSelection={() => onToggleSetSelection(line.entry.id)}
                      onToggleSelect={onToggle}
                      onOpenDetail={onOpenDetail}
                      onEnlarge={onEnlarge}
                      onResolve={() => onResolveSet(line.entry.id)}
                      onKeep={onKeep}
                      onKeepAll={onKeepAll}
                      onCompare={onCompare}
                      locale={locale}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  return (
    <div
      ref={windowing.scrollRef}
      onScroll={windowing.onScroll}
      {...trackFocus}
      className={cn("overflow-y-auto", !embedded && "rounded-window border border-border")}
      style={{ maxHeight }}
      role="group"
      aria-label={t("review.items")}
    >
      {/* Header and rows share the same responsive grid. */}
      <div
        aria-hidden
        className="asset-grid sticky top-0 z-20 border-b border-border bg-card px-3 py-1 text-3xs font-bold uppercase tracking-wider text-faint"
      >
        <span />
        <span />
        <span>{t("review.browse.columnName")}</span>
        <span className="text-right">{t("review.browse.columnDate")}</span>
        <span className="text-right">{t("review.browse.columnStatus")}</span>
        <span>{t("review.browse.columnDestination")}</span>
      </div>
      <div style={{ height: windowing.totalSize, position: "relative" }}>
        {windowing.virtualItems.map((virtual) => {
          const line = lines[virtual.index];
          if (line === undefined) return null;
          return (
            <div
              key={line.key}
              data-virtual-index={virtual.index}
              ref={windowing.measureElement}
              // Clears the sticky column header when a row is scrolled into
              // view, so a focused row is not hidden underneath it.
              className="scroll-mt-8"
              style={{
                position: "absolute",
                top: 0,
                left: 0,
                right: 0,
                transform: `translateY(${virtual.start}px)`,
              }}
            >
              {line.kind === "group" ? (
                <GroupHeader
                  group={line.group}
                  label={line.label}
                  onOpen={line.group.direct ? null : () => onSelectPath(line.group.path)}
                  locale={locale}
                />
              ) : line.kind === "set" ? (
                <SetHeader
                  entry={line.entry}
                  expanded={expandedSets.has(line.entry.id)}
                  selected={selectedSetIds.has(line.entry.id)}
                  onToggle={() => onToggleSet(line.entry.id)}
                  onToggleSelection={() => onToggleSetSelection(line.entry.id)}
                  onResolve={() => onResolveSet(line.entry.id)}
                  onCompare={() => onCompare(line.entry)}
                  onAccept={() => {
                    if (line.entry.proposedKeeper)
                      onKeep(line.entry.id, line.entry.proposedKeeper.source);
                  }}
                  locale={locale}
                />
              ) : line.kind === "setBody" ? (
                <SetCopies
                  entry={line.entry}
                  selected={selected}
                  sort={sort}
                  onToggleSelect={onToggle}
                  onOpenDetail={onOpenDetail}
                  onEnlarge={onEnlarge}
                  onKeep={onKeep}
                  onKeepAll={onKeepAll}
                  locale={locale}
                />
              ) : (
                <FileLine
                  row={line.row}
                  selected={selected.has(line.row.source)}
                  onToggle={(shiftKey) => onToggle(line.row.source, shiftKey)}
                  onOpenDetail={() => onOpenDetail(line.row.source)}
                  onEnlarge={() => onEnlarge(line.row.source)}
                  destinationRoot={destinationRoot}
                  locale={locale}
                />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** The subfolder heading in the list: what it is called, and how many land there. */
function GroupHeader({
  group,
  label,
  onOpen,
  locale,
}: {
  group: FolderGroup;
  label: string;
  onOpen: (() => void) | null;
  locale: string;
}) {
  const { t } = useI18n();
  const count = group.entries.length.toLocaleString(locale);

  return (
    <div className="sticky top-0 z-10 flex items-center gap-2 border-b border-border bg-card/95 px-3 py-2 backdrop-blur-sm">
      {group.direct ? (
        <FiCornerDownRight className="h-3 w-3 shrink-0 text-faint" aria-hidden />
      ) : (
        <FiFolder className="h-3 w-3 shrink-0 text-faint" aria-hidden />
      )}
      <span className="min-w-0 truncate text-3xs font-semibold uppercase tracking-[0.08em] text-foreground">
        {label}
      </span>
      <span className="shrink-0 text-3xs tabular-nums text-faint">{count}</span>
      <span className="flex-1" />
      {onOpen !== null && (
        <button
          type="button"
          onClick={onOpen}
          className="inline-flex min-h-6 shrink-0 items-center rounded-panel px-2 py-0.5 text-3xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {t("review.browse.openFolder")}
        </button>
      )}
    </div>
  );
}

/** A subfolder in the grid: a face, a count, and a way into it. */
function FolderTile({
  group,
  label,
  onOpen,
  locale,
}: {
  group: FolderGroup;
  label: string;
  onOpen: () => void;
  locale: string;
}) {
  const { tCount } = useI18n();
  const faces = useMemo(() => {
    const paths: string[] = [];
    for (const entry of group.entries) {
      const row = entry.kind === "file" ? entry.row : entry.rows[0];
      if (row) paths.push(row.source);
      if (paths.length === 4) break;
    }
    return paths;
  }, [group.entries]);

  return (
    <button
      type="button"
      onClick={onOpen}
      className="flex w-full items-center gap-3 px-3 py-3 text-left transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    >
      <span className="grid h-12 w-12 shrink-0 grid-cols-2 grid-rows-2 gap-px overflow-hidden rounded-panel bg-border">
        {faces.map((source) => (
          <Thumbnail key={source} path={source} maxPx={80} className="h-full w-full" />
        ))}
        {faces.length === 0 && (
          <span className="col-span-2 row-span-2 flex items-center justify-center bg-muted">
            <FiFolder className="h-4 w-4 text-faint" aria-hidden />
          </span>
        )}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-xs font-semibold text-foreground">{label}</span>
        <span className="block text-3xs text-faint">
          {tCount("review.browse.folderCount", group.entries.length, {
            count: group.entries.length.toLocaleString(locale),
          })}
        </span>
      </span>
      <FiChevronRight className="h-4 w-4 shrink-0 text-faint" aria-hidden />
    </button>
  );
}

/** One duplicate set in its planned destination. */
function SetHeader({
  entry,
  expanded,
  selected,
  onToggle,
  onToggleSelection,
  onResolve,
  onCompare,
  onAccept,
  locale,
}: {
  entry: SetEntry;
  expanded: boolean;
  selected: boolean;
  onToggle: () => void;
  onToggleSelection: () => void;
  onResolve: () => void;
  onCompare: () => void;
  onAccept: () => void;
  locale: string;
}) {
  const { t } = useI18n();
  const undecided = isUndecidedState(entry.decisionState) && !entry.hasBaseline;
  const proposed = isProposedState(entry.decisionState) && entry.proposedKeeper !== null;
  const settled = entry.hasBaseline || isDecidedState(entry.decisionState);
  const bytes = entry.rows.every((row) => row.sizeBytes !== null)
    ? entry.rows.reduce((sum, row) => sum + (row.sizeBytes ?? 0), 0)
    : null;
  const name =
    entry.rows.find((row) => row.source === entry.keeper?.source)?.name ??
    entry.rows[0]?.name ??
    entry.id;

  return (
    <div
      data-browse-set={entry.id}
      className={cn(
        // Wraps. The status and the action are `shrink-0`, so on a narrow
        // window they took the row and squeezed the title — which is the flex
        // child that *should* give — down to a 19px column of single letters.
        "flex flex-wrap items-center gap-x-3 gap-y-2 border-b px-3 py-2 transition-colors",
        settled
          ? "border-success/40 bg-tint-success"
          : proposed
            ? "border-suggest/40 bg-tint-suggest"
            : "border-primary/40 bg-tint-primary",
      )}
    >
      {!entry.hasBaseline && (
        <label className="grid h-6 w-6 shrink-0 place-items-center">
          <input
            type="checkbox"
            checked={selected}
            aria-label={t("review.setSelection.toggle", {
              name: entry.keeper?.name ?? entry.id,
            })}
            onChange={onToggleSelection}
            className="h-4 w-4 rounded-control border-border text-primary focus-visible:ring-2 focus-visible:ring-ring"
          />
        </label>
      )}
      <button
        type="button"
        aria-expanded={expanded}
        onClick={onToggle}
        // `basis-full` below `sm`: the title takes its own line rather than
        // competing with two controls that will not shrink.
        className="flex min-h-6 min-w-0 flex-1 basis-full items-center gap-3 rounded-panel py-0.5 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:basis-auto"
      >
        {expanded ? (
          <FiChevronDown className="h-3 w-3 shrink-0 text-faint" aria-hidden />
        ) : (
          <FiChevronRight className="h-3 w-3 shrink-0 text-faint" aria-hidden />
        )}
        <StackVisual paths={entry.rows.map((row) => row.source)} />
        <span className="min-w-0 flex-1">
          <span className="flex min-w-0 items-start gap-2">
            <FiLayers className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2">
              <span
                data-browse-set-name
                className="max-w-full truncate text-xs font-semibold text-foreground"
              >
                {name}
              </span>
              <span className="max-w-full text-xs text-muted-foreground">
                ·{" "}
                {entry.setSize !== undefined && entry.setSize !== entry.rows.length
                  ? t("review.browse.copiesHere", {
                      count: entry.rows.length,
                      total: entry.setSize,
                    })
                  : t("review.stack.copies", { count: entry.rows.length })}
              </span>
            </span>
          </span>
          <span className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2 text-3xs text-muted-foreground">
            <span>
              {entry.setKind === "exact"
                ? t("review.stack.match.exact")
                : entry.setKind === "similar" && entry.similarity !== null
                  ? t("review.stack.match.similar", { percent: entry.similarity })
                  : t(`review.stack.kind.${entry.setKind}`)}
            </span>
            <span aria-hidden>·</span>
            <span className="tabular-nums">{formatBytes(bytes, { locale })}</span>
            {entry.hasBaseline && (
              <Tooltip label={t("review.stack.baselineHelp")}>
                <span className="flex shrink-0 items-center gap-1 font-semibold">
                  <FiLock className="h-3 w-3" aria-hidden />
                  {t("review.stack.baseline")}
                </span>
              </Tooltip>
            )}
            {entry.keeper && isDecidedState(entry.decisionState) && (
              <span className="min-w-0 truncate">
                · {t("review.stack.keeping", { name: entry.keeper.name })}
              </span>
            )}
            {undecided && (
              <span className="min-w-0 truncate font-semibold text-foreground">
                · {t("review.browse.setUndecided")}
              </span>
            )}
            {/* The keep rule named itself on every row — the same words fifteen
                times, where only the file differs. It is stated once, with its
                full reasoning, on the screen that owns it. */}
            {proposed && entry.proposedKeeper && (
              <span className="min-w-0 truncate">
                ·{" "}
                {t("review.browse.setProposed", {
                  name: entry.proposedKeeper.name,
                })}
              </span>
            )}
            {entry.decisionKind === "keep_all" && (
              <span className="min-w-0 truncate font-semibold text-success">
                · {t("review.state.notDuplicates")}
              </span>
            )}
          </span>
        </span>
      </button>

      {/* The state, said as a state.
          This was a bordered chip on a card fill, sitting immediately left of
          a real control — the same box, the same radius, the same weight — so
          "open" read as something to press. It is a dot and a word now: no
          box, no edge, nothing that offers to be clicked. */}
      <span
        className={cn(
          "flex shrink-0 items-center gap-2 whitespace-nowrap text-3xs font-bold uppercase tracking-[0.06em]",
          settled ? "text-success" : proposed ? "text-suggest" : "text-primary",
        )}
      >
        <span
          aria-hidden
          className={cn(
            "h-1.5 w-1.5 rounded-full",
            settled ? "bg-success" : proposed ? "bg-suggest" : "bg-primary",
          )}
        />
        {t(
          settled
            ? "review.stack.state.decided"
            : proposed
              ? "review.stack.state.proposed"
              : "review.stack.state.open",
        )}
      </span>

      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {!settled && proposed && !entry.hasBaseline && (
          <Button size="sm" variant="suggest" onClick={onAccept}>
            {t("review.browse.acceptProposal")}
          </Button>
        )}
        <Button
          size="sm"
          variant="outline"
          aria-label={t("review.compare.title")}
          onClick={onCompare}
        >
          {t("review.compare")}
        </Button>
        <Button size="sm" variant="outline" onClick={onResolve}>
          {t(settled ? "review.browse.openResult" : "review.browse.openInResolve")}
        </Button>
      </div>
    </div>
  );
}

/** Expanded duplicate set with copy facts and decision controls. */
function SetCopies({
  entry,
  selected,
  sort,
  onToggleSelect,
  onOpenDetail,
  onEnlarge,
  onKeep,
  onKeepAll,
  locale,
}: {
  entry: SetEntry;
  selected: ReadonlySet<string>;
  sort: ReviewSort;
  onToggleSelect: (source: string, shiftKey: boolean) => void;
  onOpenDetail: (source: string) => void;
  onEnlarge: (source: string) => void;
  onKeep: (setId: string, source: string) => void;
  onKeepAll: (setId: string) => void;
  locale: string;
}) {
  const { t } = useI18n();
  const copies = sortRows(entry.rows, sort, locale);

  return (
    <div className="border-b border-border bg-muted/20 px-3 py-3">
      <ul className="flex flex-wrap gap-3">
        {copies.map((row) => {
          const locked = row.status === "baseline";
          const distinct = entry.decisionKind === "keep_all";
          const confirmedKeeper =
            (entry.hasBaseline || entry.decisionKind === "keeper") &&
            entry.keeper?.source === row.source;
          const kept = distinct || confirmedKeeper;
          const cannotKeep = !entry.hasBaseline && row.stack?.cannotKeep === true;
          const suggested = !locked && entry.proposedKeeper?.source === row.source;
          return (
            <li
              key={row.source}
              data-copy-card={row.source}
              className={cn(
                "flex w-[10.5rem] flex-col overflow-hidden rounded-panel border bg-card",
                kept || locked
                  ? "border-success"
                  : suggested
                    ? "border-dashed border-suggest"
                    : "border-border",
              )}
            >
              <div className="relative">
                <Thumbnail
                  path={row.source}
                  maxPx={320}
                  className="aspect-[4/3] w-full"
                  onOpen={() => onEnlarge(row.source)}
                  openLabel={t("review.viewer.open", { name: row.name })}
                />
                <label
                  className={cn(
                    MIN_TARGET_24,
                    "absolute left-1 top-1 h-6 w-6 items-center justify-center",
                  )}
                >
                  <input
                    type="checkbox"
                    checked={selected.has(row.source)}
                    disabled={locked}
                    aria-label={row.name}
                    aria-description={locked ? t("review.stack.baselineHelp") : undefined}
                    onChange={(event) =>
                      onToggleSelect(
                        row.source,
                        (event.nativeEvent as MouseEvent | undefined)?.shiftKey ?? false,
                      )
                    }
                    className="h-3.5 w-3.5 rounded-control border-border bg-card/90 text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:border-border disabled:bg-muted"
                  />
                </label>
                <div className="absolute right-1 top-1 flex flex-col items-end gap-1">
                  {suggested && (
                    <span
                      data-copy-recommended
                      className="rounded-control border border-suggest/40 bg-tint-suggest px-2 py-0.5 text-3xs font-semibold text-suggest"
                    >
                      {t("recipes.recommended")}
                    </span>
                  )}
                  {(kept || locked) && (
                    <span
                      className={cn(
                        // A suggestion wears `suggest` and a settled outcome
                        // wears `success`, here as everywhere else: this badge is
                        // the one place a reader sees both words in the same
                        // corner of the same card, so it is where one green would
                        // be least forgivable.
                        "rounded-control bg-tint-success px-2 py-0.5 text-3xs font-semibold text-success",
                      )}
                    >
                      {t(locked ? "review.resolve.protected" : "review.resolve.kept")}
                    </span>
                  )}
                </div>
              </div>

              <div className="space-y-0.5 px-2 py-2 text-3xs">
                <button
                  type="button"
                  onClick={() => onOpenDetail(row.source)}
                  className="block w-full truncate text-left text-xs font-medium text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  {row.name}
                </button>
                <p className="truncate text-faint" title={row.folder}>
                  {row.folder}
                </p>
                <p className="text-faint">{formatBytes(row.sizeBytes, { locale })}</p>
                <p className="truncate text-faint">
                  {row.date === null
                    ? t("review.resolve.noDate")
                    : t("review.resolve.dated", {
                        date: formatDate(row.date, { locale }),
                        source: formatMetadataSource(row.dateSource, t),
                      })}
                </p>
                {row.setAsideCategory !== null && (
                  <p className="font-semibold text-warning">
                    {t(`review.setAside.${row.setAsideCategory}`)}
                  </p>
                )}
                <p className="font-medium text-muted-foreground" data-copy-outcome>
                  {!entry.hasBaseline && !isDecidedState(entry.decisionState)
                    ? t("review.browse.awaitingChoice")
                    : row.destinationPending
                      ? t("review.destination.pending")
                      : plannedStatusLabel(row.status, t, row.coveredBy)}
                </p>
                {(entry.hasBaseline || isDecidedState(entry.decisionState)) && row.destination && (
                  <p className="break-all text-muted-foreground" data-copy-destination>
                    <span className="font-semibold">{t("review.browse.columnDestination")}: </span>
                    {row.destination}
                  </p>
                )}
                {mediaUnitSummary(row, t) && (
                  <p className="line-clamp-3 text-faint">{mediaUnitSummary(row, t)}</p>
                )}
              </div>

              <div className="mt-auto px-2 pb-2" data-copy-actions>
                {locked || entry.hasBaseline ? (
                  <p className="flex items-center gap-1 text-3xs font-semibold text-muted-foreground">
                    <FiLock className="h-3 w-3" aria-hidden />
                    {t(locked ? "review.resolve.protected" : "review.resolve.baselineWins")}
                  </p>
                ) : (
                  // A set marked "not duplicates" keeps every copy, so every
                  // copy is kept — but choosing one of them is still a decision
                  // the reader may make, and disabling the control on all of
                  // them made the only way out of that state a separate reset.
                  <Button
                    size="sm"
                    variant={kept ? "outline" : "default"}
                    className="w-full"
                    disabled={confirmedKeeper || cannotKeep}
                    aria-description={
                      confirmedKeeper
                        ? t("review.resolve.alreadyKeeper")
                        : cannotKeep
                          ? t("review.resolve.cannotKeep")
                          : undefined
                    }
                    onClick={() => onKeep(entry.id, row.source)}
                  >
                    {confirmedKeeper
                      ? t("review.resolve.kept")
                      : distinct
                        ? t("review.keepOnlyThis")
                        : t("review.detail.makeKeeper")}
                  </Button>
                )}
              </div>
            </li>
          );
        })}
      </ul>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {!entry.hasBaseline && (
          <Button size="sm" variant="outline" onClick={() => onKeepAll(entry.id)}>
            {t("review.resolve.keepAll")}
          </Button>
        )}
        {!entry.hasBaseline && entry.rows.some((row) => row.stack?.cannotKeep) && (
          <p className="text-3xs text-muted-foreground">{t("review.resolve.cannotKeep")}</p>
        )}
        {entry.hasBaseline && (
          <p className="text-3xs text-muted-foreground">{t("review.resolve.baselineWins")}</p>
        )}
      </div>
    </div>
  );
}

/** The grid's version: the set header and, when opened, the same decision block. */
function SetBlock({
  entry,
  expanded,
  selected,
  sort,
  setSelected,
  onToggleExpand,
  onToggleSetSelection,
  onToggleSelect,
  onOpenDetail,
  onEnlarge,
  onResolve,
  onKeep,
  onKeepAll,
  onCompare,
  locale,
}: {
  entry: SetEntry;
  expanded: boolean;
  selected: ReadonlySet<string>;
  sort: ReviewSort;
  setSelected: boolean;
  onToggleExpand: () => void;
  onToggleSetSelection: () => void;
  onToggleSelect: (source: string, shiftKey: boolean) => void;
  onOpenDetail: (source: string) => void;
  onEnlarge: (source: string) => void;
  onResolve: () => void;
  onKeep: (setId: string, source: string) => void;
  onKeepAll: (setId: string) => void;
  onCompare: (entry: SetEntry) => void;
  locale: string;
}) {
  return (
    <div className="overflow-hidden rounded-panel border border-border">
      <SetHeader
        entry={entry}
        expanded={expanded}
        selected={setSelected}
        onToggle={onToggleExpand}
        onToggleSelection={onToggleSetSelection}
        onResolve={onResolve}
        onCompare={() => onCompare(entry)}
        onAccept={() => {
          if (entry.proposedKeeper) onKeep(entry.id, entry.proposedKeeper.source);
        }}
        locale={locale}
      />
      {expanded && (
        <SetCopies
          entry={entry}
          selected={selected}
          sort={sort}
          onToggleSelect={onToggleSelect}
          onOpenDetail={onOpenDetail}
          onEnlarge={onEnlarge}
          onKeep={onKeep}
          onKeepAll={onKeepAll}
          locale={locale}
        />
      )}
    </div>
  );
}

/** File row with separate selection, preview, and detail actions. */
function FileLine({
  row,
  selected,
  onToggle,
  onOpenDetail,
  onEnlarge,
  destinationRoot,
  locale,
}: {
  row: ReviewRow;
  selected: boolean;
  onToggle: (shiftKey: boolean) => void;
  onOpenDetail: () => void;
  onEnlarge: () => void;
  destinationRoot: string;
  locale: string;
}) {
  const { t } = useI18n();
  const locked = row.status === "baseline";

  return (
    /* The checkbox remains the accessible selection control. */
    <div
      onClick={(event) => {
        if (locked) return;
        onToggle(event.shiftKey);
      }}
      className={cn(
        "asset-grid h-[3.25rem] border-b border-border px-3 text-xs",
        !locked && "cursor-pointer hover:bg-muted/50",
        selected && "bg-accent",
      )}
      data-selected={selected}
      data-file-row={row.source}
    >
      <label
        className={cn(MIN_TARGET_24, "h-6 w-6 items-center justify-center")}
        onClick={(event) => event.stopPropagation()}
      >
        <input
          type="checkbox"
          checked={selected}
          disabled={locked}
          aria-label={row.name}
          aria-description={locked ? t("review.stack.baselineHelp") : undefined}
          // Preserve shift-range selection from the checkbox event.
          onChange={(event) =>
            onToggle((event.nativeEvent as MouseEvent | undefined)?.shiftKey ?? false)
          }
          className="h-3.5 w-3.5 rounded-control border-border text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:border-border disabled:bg-muted"
        />
      </label>

      <span onClick={(event) => event.stopPropagation()}>
        <Thumbnail
          path={row.source}
          maxPx={80}
          className="h-9 w-9 rounded-panel"
          onOpen={onEnlarge}
          openLabel={t("review.viewer.open", { name: row.name })}
        />
      </span>

      <button
        type="button"
        onClick={(event) => {
          event.stopPropagation();
          onOpenDetail();
        }}
        title={t(row.reason.key, row.reason.params)}
        className="min-w-0 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="flex items-center gap-2 truncate font-medium text-foreground">
          {locked && <FiLock className="h-3 w-3 shrink-0 text-muted-foreground" aria-hidden />}
          {row.name}
        </span>
        {/* Keep the row summary compact; full provenance is in details. */}
        <span className="block truncate text-3xs text-faint">
          {formatBytes(row.sizeBytes, { locale })}
          {row.date !== null && ` · ${formatMetadataSource(row.dateSource, t)}`}
        </span>
      </button>

      <span
        data-file-date
        className="whitespace-nowrap text-right text-3xs tabular-nums text-muted-foreground"
      >
        {row.date === null
          ? t("review.resolve.noDate")
          : formatDate(row.date, { locale, type: "date-only" })}
      </span>

      <span data-file-status className="flex justify-end gap-1">
        {row.setAsideCategory !== null ? (
          <span className="whitespace-nowrap rounded-control border border-warning/40 bg-tint-warning px-2 py-0.5 text-3xs font-semibold text-warning">
            {t(`review.setAside.${row.setAsideCategory}`)}
          </span>
        ) : row.flags.length > 0 ? (
          <Tooltip
            label={
              row.flags[0] === "unit_member"
                ? (mediaUnitSummary(row, t) ?? t("review.flag.unit_member.help"))
                : t(`review.flag.${row.flags[0]}.help`)
            }
          >
            <span
              tabIndex={0}
              className="inline-flex min-h-6 shrink-0 items-center whitespace-nowrap rounded-control border border-border px-2 py-0.5 text-2xs font-medium leading-normal text-muted-foreground [font-feature-settings:normal] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {row.flags[0] === "unit_member"
                ? mediaUnitLabel(row, t)
                : t(`review.flag.${row.flags[0]}`)}
            </span>
          </Tooltip>
        ) : (
          <span className="rounded-control bg-tint-success px-2 py-0.5 text-3xs font-semibold text-success">
            {t("review.browse.statusReady")}
          </span>
        )}
      </span>

      <Tooltip label={row.destination ?? t(row.reason.key, row.reason.params)}>
        <button
          type="button"
          data-file-destination
          aria-label={row.destination ?? t(row.reason.key, row.reason.params)}
          onClick={(event) => {
            event.stopPropagation();
            onOpenDetail();
          }}
          className="block min-h-6 w-full truncate text-left font-mono text-3xs text-faint focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          title={row.destination ?? undefined}
        >
          {row.destination === null
            ? ""
            : (destinationFolder(relativeDestination(row.destination, destinationRoot)) ?? "")}
        </button>
      </Tooltip>
    </div>
  );
}

/** The folder part of a root-relative destination — the cell shows where, not what. */
function destinationFolder(relative: string): string {
  const separator = relative.lastIndexOf("/");
  return separator === -1 ? "" : `${relative.slice(0, separator)}/`;
}

function mediaUnitSummary(
  row: ReviewRow,
  t: (key: string, params?: Record<string, string | number>) => string,
): string | null {
  const membership = mediaUnitExplanation(row, t);
  if (!membership) return null;
  const companions = (row.companions ?? []).map((companion) =>
    t("review.browse.unit.companion", {
      file: companion.source.split(/[\\/]/).pop() ?? companion.source,
      role: companionRoleLabel(companion.role, t),
      status: companionStatusLabel(companion.status, t),
      destination: companion.destination ?? t("review.destination.none"),
      warning: companion.warning ?? t("review.browse.unit.noWarning"),
    }),
  );
  const warnings = row.unitWarnings ?? [];
  return [membership, ...companions, ...warnings].join(" · ");
}

/** One file in the grid: the tile opens it, the corner checkbox selects it. */
function GridTile({
  row,
  selected,
  onToggle,
  onOpenDetail,
  onEnlarge,
}: {
  row: ReviewRow;
  selected: boolean;
  onToggle: (shiftKey: boolean) => void;
  onOpenDetail: () => void;
  onEnlarge: () => void;
}) {
  const { t } = useI18n();
  const locked = row.status === "baseline";

  return (
    <div
      className={cn(
        "group/tile relative overflow-hidden rounded-panel border transition-colors",
        selected ? "border-primary" : "border-border hover:border-faint",
      )}
    >
      <Thumbnail
        path={row.source}
        maxPx={240}
        className="aspect-square w-full"
        onOpen={onEnlarge}
        openLabel={t("review.viewer.open", { name: row.name })}
      />
      <Tooltip
        label={[row.name, t(row.reason.key, row.reason.params), mediaUnitSummary(row, t)]
          .filter(Boolean)
          .join(" — ")}
      >
        <button
          type="button"
          onClick={onOpenDetail}
          className="block w-full text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        >
          <span className="block truncate px-2 py-1 text-3xs font-medium text-foreground">
            {row.name}
          </span>
        </button>
      </Tooltip>

      {/* Keep the selection control visible after selection. */}
      <label
        className={cn(
          MIN_TARGET_24,
          "absolute left-1 top-1 h-6 w-6 items-center justify-center rounded-control bg-card/90 transition-opacity",
          selected
            ? "opacity-100"
            : "review-grid-select opacity-0 focus-within:opacity-100 group-hover/tile:opacity-100",
        )}
      >
        <input
          type="checkbox"
          checked={selected}
          disabled={locked}
          aria-label={t("review.browse.select", { name: row.name })}
          aria-description={locked ? t("review.stack.baselineHelp") : undefined}
          onChange={(event) =>
            onToggle((event.nativeEvent as MouseEvent | undefined)?.shiftKey ?? false)
          }
          className="block h-3.5 w-3.5 rounded-control border-border text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:border-border disabled:bg-muted"
        />
      </label>

      {locked && (
        <span className="absolute right-1 top-1 rounded-control bg-card/90 p-1">
          <FiLock className="h-3 w-3 text-muted-foreground" aria-hidden />
        </span>
      )}
      {row.setAsideCategory !== null && (
        <span className="absolute bottom-7 right-1 rounded-control bg-card/90 px-2 py-0.5 text-3xs font-semibold text-warning">
          {t(`review.setAside.${row.setAsideCategory}`)}
        </span>
      )}
    </div>
  );
}
