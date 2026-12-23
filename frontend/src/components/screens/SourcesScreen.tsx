/**
 * Step 1 — which folders to read, and where the result goes.
 *
 * Folders are a plain list, because that is what they are. What a folder is for
 * is one choice on its row: "import" or "compare only". Rare actions live in the
 * row's menu. A role change that would create a conflict is explained before it
 * applies.
 */

import { useMemo, useState, type ReactNode } from "react";
import { FiPlus, FiX } from "react-icons/fi";

import { ScreenHeader } from "@/components/screens/ScreenHeader";
import { Button } from "@/components/ui/button";
import { Menu, type MenuAction } from "@/components/ui/menu";
import { Select, SelectItem } from "@/components/ui/select";
import { useI18n } from "@/i18n/I18nContext";
import { formatBytes } from "@/lib/formatters";
import { copyPath, revealPath } from "@/lib/reveal";
import { cn, isTauri } from "@/lib/utils";
import {
  activeCards,
  blockingConflicts,
  changeRole,
  excludeForRun,
  validateRoots,
  type Conflict,
  type RootCard,
  type RootRole,
} from "@/lib/sourcesStage";
import type { AnalysisResult, Config } from "@/types/api";

type Translate = ReturnType<typeof useI18n>["t"];
type TranslateCount = ReturnType<typeof useI18n>["tCount"];

interface SourcesScreenProps {
  cards: RootCard[];
  excludedForRun: string[];
  analysis: AnalysisResult | null;
  config: Config;
  disabled?: boolean;
  onChange: (cards: RootCard[]) => void;
  onExcludeForRun: (excluded: string[]) => void;
  onAddFolder: (role: RootRole) => void;
  onChangeFolder: (rootId: string) => void;
  onRemove: (rootId: string) => void;
  onRemap?: (rootId: string) => void;
}

/** What is known about this folder, in one line; empty before anything is. */
function folderFact(
  card: RootCard,
  analysis: AnalysisResult | null,
  primaryInput: boolean,
  copyMode: boolean,
  t: Translate,
  tCount: TranslateCount,
  locale: string,
): string {
  if (card.role === "destination") {
    const disk = analysis?.disk_space;
    if (!disk) return "";
    if (disk.free_space_known === false) return t("sources.facts.freeUnknown");
    return t(copyMode ? "sources.facts.freeCopy" : "sources.facts.freeMove", {
      free: formatBytes(disk.destination_free_bytes, { locale }),
      needed: formatBytes(disk.source_size_bytes, { locale }),
    });
  }

  if (card.role === "reference") {
    return card.indexedFiles === null
      ? t("sources.facts.referenceUnscanned")
      : tCount("sources.facts.referenceIndexed", card.indexedFiles, {
          count: card.indexedFiles.toLocaleString(locale),
        });
  }

  // Every input states its own folder's figures, never the run's: the same
  // total on two folders reads as a fact about each of them. Counting happens
  // in the scan; doing it here would take minutes on the drives this is for.
  if (!analysis) return t("sources.facts.inputUnscanned");

  const mine = analysis.by_root?.find((entry) => entry.root_id === card.rootId);
  if (mine === undefined) {
    // An older result carries no split. The first input keeps the total,
    // labelled as the whole run; the others say that theirs is part of it.
    if (!primaryInput) {
      return t(
        card.indexedFiles === null
          ? "sources.facts.inputUnscanned"
          : "sources.facts.totalsAreRunWide",
      );
    }
    return tCount("sources.facts.runTotals", analysis.total_files, {
      count: analysis.total_files.toLocaleString(locale),
      size: formatBytes(analysis.total_size_bytes, { locale }),
    });
  }
  if (mine.total_files === 0) return t("sources.facts.inputEmpty");
  return tCount("sources.facts.inputTotals", mine.total_files, {
    count: mine.total_files.toLocaleString(locale),
    size: formatBytes(mine.total_size_bytes, { locale }),
  });
}

function FolderRow({
  card,
  fact,
  conflicts,
  excluded,
  disabled,
  rolePanel,
  onRole,
  onChangeFolder,
  onRemove,
  onToggleExcluded,
  onRemap,
  t,
}: {
  card: RootCard;
  fact: string;
  conflicts: Conflict[];
  excluded: boolean;
  disabled: boolean;
  /** The role-change conflict panel, when this row is the one being changed. */
  rolePanel: ReactNode;
  /** Absent on the destination, which has only one role. */
  onRole: ((role: RootRole) => void) | undefined;
  onChangeFolder: () => void;
  onRemove: (() => void) | undefined;
  onToggleExcluded: (() => void) | undefined;
  onRemap: (() => void) | undefined;
  t: Translate;
}) {
  const [copied, setCopied] = useState(false);
  const ownConflict = conflicts.find((conflict) => conflict.rootIds.includes(card.rootId));
  const offline = card.state === "offline" || card.state === "unreadable";
  const name = card.displayName ?? card.path.split(/[\\/]/).filter(Boolean).pop() ?? card.path;

  const copyCardPath = async () => {
    // Copying a path is a convenience; failing at it is not worth a toast.
    if (await copyPath(card.path)) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  };

  const actions: MenuAction[] = [
    { label: t("sources.change"), onSelect: onChangeFolder },
    ...(offline && onRemap ? [{ label: t("sources.locate"), onSelect: onRemap }] : []),
    ...(isTauri && !offline
      ? [{ label: t("sources.showInFolder"), onSelect: () => void revealPath(card.path) }]
      : []),
    { label: t("sources.copyPath"), onSelect: () => void copyCardPath() },
    ...(onToggleExcluded
      ? [
          {
            label: t(excluded ? "sources.includeNextRun" : "sources.skipRun"),
            onSelect: onToggleExcluded,
          },
        ]
      : []),
    ...(onRemove
      ? [{ label: t("sources.remove"), onSelect: onRemove, tone: "error" as const }]
      : []),
  ];

  return (
    <li className="border-b border-border last:border-b-0">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 px-4 py-3 md:grid-cols-[minmax(0,1fr)_minmax(8rem,16rem)_auto]">
        <div className="min-w-0">
          <p
            className={cn(
              "truncate text-sm font-semibold",
              excluded ? "text-muted-foreground line-through" : "text-foreground",
            )}
          >
            {name}
          </p>
          <p className="truncate text-xs text-muted-foreground" title={card.path}>
            {copied ? t("sources.pathCopied") : card.path}
          </p>
        </div>

        <p className="order-last col-span-2 text-xs text-muted-foreground md:order-none md:col-span-1 md:text-right">
          {excluded ? t("sources.excludedThisRun") : fact.replace(/\.$/, "")}
        </p>

        <div className="flex items-center gap-1">
          {onRole && !excluded && (
            <Select
              size="sm"
              value={card.role}
              disabled={disabled}
              aria-label={t("sources.roleOf", { name })}
              onValueChange={(value) => onRole(value as RootRole)}
              className="w-36"
            >
              <SelectItem value="input">{t("sources.role.input")}</SelectItem>
              <SelectItem value="reference">{t("sources.role.reference")}</SelectItem>
            </Select>
          )}
          {onToggleExcluded && excluded && (
            <Button size="sm" variant="outline" disabled={disabled} onClick={onToggleExcluded}>
              {t("sources.includeNextRun")}
            </Button>
          )}
          {!onRole && (
            <Button size="sm" variant="outline" disabled={disabled} onClick={onChangeFolder}>
              {t("sources.change")}
            </Button>
          )}
          <Menu label={t("sources.moreFor", { name })} actions={actions} disabled={disabled} />
        </div>
      </div>

      {ownConflict && (
        <p
          className={cn("px-4 pb-3 text-xs", ownConflict.blocking ? "text-error" : "text-warning")}
          role={ownConflict.blocking ? "alert" : "status"}
        >
          {t(`sources.conflict.${ownConflict.kind}`, ownConflict.params, ownConflict.message)}
        </p>
      )}
      {rolePanel}
    </li>
  );
}

export function SourcesScreen({
  cards,
  excludedForRun,
  analysis,
  config,
  disabled = false,
  onChange,
  onExcludeForRun,
  onAddFolder,
  onChangeFolder,
  onRemove,
  onRemap,
}: SourcesScreenProps) {
  const { t, tCount, locale } = useI18n();
  const [pendingRole, setPendingRole] = useState<{ rootId: string; role: RootRole } | null>(null);

  const active = useMemo(() => activeCards(cards, excludedForRun), [cards, excludedForRun]);
  const conflicts = useMemo(() => validateRoots(active), [active]);

  const inputs = useMemo(() => cards.filter((card) => card.role === "input"), [cards]);
  const sourceCards = useMemo(
    () => cards.filter((card) => card.role === "input" || card.role === "reference"),
    [cards],
  );
  const destination = useMemo(
    () => cards.find((card) => card.role === "destination") ?? null,
    [cards],
  );

  // Turning a folder into a baseline can introduce a blocking conflict, so it
  // is previewed rather than applied behind the user's back.
  const preview = pendingRole ? changeRole(cards, pendingRole.rootId, pendingRole.role) : null;
  const previewBlocking = preview ? blockingConflicts(preview.conflicts) : [];

  const requestRole = (rootId: string, role: RootRole) => {
    const attempt = changeRole(cards, rootId, role);
    if (blockingConflicts(attempt.conflicts).length > 0) {
      setPendingRole({ rootId, role });
      return;
    }
    onChange(attempt.cards);
  };

  /**
   * The conflicts worth a callout — which does not include having added nothing
   * yet.
   *
   * `no_input` and `no_destination` still gate the stage, but on a screen the
   * user has only just opened they are not faults: the empty dropzone already
   * asks for the folder, and the footer already says which one is missing.
   * Rendering them as red alerts greeted a first run with two errors it had
   * done nothing to earn, and said the same sentence a third and fourth time.
   */
  const globalConflicts = conflicts.filter(
    (conflict) =>
      conflict.rootIds.length === 0 &&
      conflict.kind !== "no_input" &&
      conflict.kind !== "no_destination",
  );

  const rolePanelFor = (rootId: string): ReactNode => {
    if (!preview || !pendingRole || pendingRole.rootId !== rootId) return null;
    return (
      <div className="border-t border-error/40 bg-tint-error px-4 py-3" role="alert">
        <div className="flex items-start gap-2">
          <p className="min-w-0 flex-1 text-xs font-semibold text-error">
            {t("sources.roleChangeConflict")}
          </p>
          <button
            type="button"
            onClick={() => setPendingRole(null)}
            aria-label={t("common.cancel")}
            className="shrink-0 rounded-control p-0.5 text-faint hover:text-foreground"
          >
            <FiX className="h-3.5 w-3.5" aria-hidden />
          </button>
        </div>
        <ul className="mt-2 space-y-1 text-xs text-foreground">
          {previewBlocking.map((conflict) => (
            <li key={conflict.kind}>
              {t(`sources.conflict.${conflict.kind}`, conflict.params, conflict.message)}
            </li>
          ))}
        </ul>
        <div className="mt-3 flex gap-2">
          <Button
            variant="outline"
            onClick={() => {
              onChange(preview.cards);
              setPendingRole(null);
            }}
          >
            {t("sources.roleChangeAnyway")}
          </Button>
          <Button variant="ghost" onClick={() => setPendingRole(null)}>
            {t("common.cancel")}
          </Button>
        </div>
      </div>
    );
  };

  const cardFor = (card: RootCard, isDestination: boolean) => (
    <FolderRow
      key={card.rootId}
      card={card}
      fact={folderFact(
        card,
        analysis,
        card.role === "input" && card.rootId === inputs[0]?.rootId,
        config.copy_instead_of_move,
        t,
        tCount,
        locale,
      )}
      conflicts={conflicts}
      excluded={excludedForRun.includes(card.rootId)}
      disabled={disabled}
      rolePanel={rolePanelFor(card.rootId)}
      onRole={isDestination ? undefined : (role) => requestRole(card.rootId, role)}
      onChangeFolder={() => onChangeFolder(card.rootId)}
      onRemove={isDestination ? undefined : () => onRemove(card.rootId)}
      onToggleExcluded={
        isDestination
          ? undefined
          : () =>
              onExcludeForRun(
                excludedForRun.includes(card.rootId)
                  ? excludedForRun.filter((id) => id !== card.rootId)
                  : excludeForRun(excludedForRun, card.rootId),
              )
      }
      onRemap={onRemap ? () => onRemap(card.rootId) : undefined}
      t={t}
    />
  );

  const empty = (label: string, help: string, role: RootRole) => (
    <div className="flex flex-wrap items-center justify-between gap-4 px-4 py-5">
      <p className="min-w-0 text-xs text-muted-foreground">{help}</p>
      <Button
        variant={role === "input" || sourceCards.length > 0 ? "default" : "outline"}
        onClick={() => onAddFolder(role)}
        disabled={disabled}
      >
        {label}
      </Button>
    </div>
  );

  return (
    <div className="mx-auto max-w-5xl">
      <ScreenHeader title={t("sources.title")} subtitle={t("sources.description")} />

      <section aria-labelledby="sources-inputs">
        <div className="mb-2 flex flex-wrap items-end justify-between gap-2">
          <h2 id="sources-inputs" className="text-sm font-semibold text-foreground">
            {t("sources.sourceFolders")}
          </h2>
          {sourceCards.length > 0 && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => onAddFolder("input")}
              disabled={disabled}
            >
              <FiPlus className="h-3.5 w-3.5" aria-hidden />
              {t("sources.addFolder")}
            </Button>
          )}
        </div>
        <div className="overflow-hidden rounded-window border border-border bg-card">
          {sourceCards.length === 0 ? (
            empty(t("sources.addFolder"), t("sources.empty.input"), "input")
          ) : (
            <ul>{sourceCards.map((card) => cardFor(card, false))}</ul>
          )}
        </div>
        <p className="mt-2 text-xs text-muted-foreground">{t("sources.sourceFoldersHelp")}</p>
      </section>

      <section aria-labelledby="sources-destination" className="mt-8">
        <h2 id="sources-destination" className="mb-2 text-sm font-semibold text-foreground">
          {t("sources.role.destination")}
        </h2>
        <div className="overflow-hidden rounded-window border border-border bg-card">
          {destination === null ? (
            empty(t("sources.chooseFolder"), t("sources.empty.destination"), "destination")
          ) : (
            <ul>{cardFor(destination, true)}</ul>
          )}
        </div>
        {destination && (
          <p className="mt-2 text-xs text-muted-foreground">
            {t(config.copy_instead_of_move ? "sources.boundary.copy" : "sources.boundary.move")}
          </p>
        )}
      </section>

      {/* The live region sits inside each item, not on it: a `listitem` may
            not also be an `alert`, and moving the role inward keeps both the
            list semantics and the announcement. */}
      {globalConflicts.length > 0 && (
        <ul className="mt-4 space-y-2">
          {globalConflicts.map((conflict) => (
            <li key={conflict.kind}>
              <div
                className={cn(
                  "rounded-window border p-3 text-xs",
                  conflict.blocking
                    ? "border-error/40 bg-tint-error"
                    : "border-warning/40 bg-tint-warning",
                )}
                role={conflict.blocking ? "alert" : "status"}
              >
                <p className="text-foreground">
                  {t(`sources.conflict.${conflict.kind}`, conflict.params, conflict.message)}
                </p>
                {conflict.remedy && (
                  <p className="mt-0.5 text-muted-foreground">
                    {t(
                      `sources.conflict.${conflict.kind}.remedy`,
                      conflict.params,
                      conflict.remedy,
                    )}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
