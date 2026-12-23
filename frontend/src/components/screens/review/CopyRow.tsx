/**
 * One copy in a duplicate set, shown as the picture it is.
 *
 * The photo is large enough to judge without opening anything. Under it stands
 * what tells copies apart — folder first, then date and size — and the one
 * decision. The number is the key that takes it.
 */
import { FiArrowUp, FiCheck, FiLock } from "react-icons/fi";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Suggested } from "@/components/ui/suggested";
import { Thumbnail } from "@/components/ui/thumbnail";
import { useI18n } from "@/i18n/I18nContext";
import { formatDate } from "@/lib/dateFormatters";
import { formatBytes } from "@/lib/formatters";
import { formatMetadataSource } from "@/lib/metadataSource";
import { folderTail, relativeDestination, type ReviewRow } from "@/lib/reviewRows";
import type { CopyStrengths } from "@/components/screens/review/ResolveQueue";
import { cn } from "@/lib/utils";

export function CopyRow({
  row,
  position,
  kept,
  setAside,
  keepDisabled,
  isProposed,
  reason,
  strengths,
  onKeep,
  onEnlarge,
  onOpenDetail,
  destinationRoot,
  locale,
}: {
  row: ReviewRow;
  /** Position on screen, which is also the keyboard shortcut. */
  position: number;
  /** This copy survives the set's decision — as its keeper, or as one of all. */
  kept: boolean;
  /** The set is decided and another copy was kept. */
  setAside: boolean;
  /** Keeping it again would change nothing: it is already the sole keeper. */
  keepDisabled: boolean;
  /** The keep rule ranks this copy first, and nobody has answered yet. */
  isProposed: boolean;
  /** Why the rule proposes this copy, in a few words. */
  reason: string | null;
  /** The measured facts, and which of them beat the other copies. */
  strengths: CopyStrengths;
  onKeep: () => void;
  onEnlarge: () => void;
  onOpenDetail: () => void;
  /** Library root, stripped from the planned destination so the row shows the tail. */
  destinationRoot: string;
  locale: string;
}) {
  const { t } = useI18n();
  const locked = row.status === "baseline";
  const cannotKeep = !locked && row.stack?.cannotKeep === true;
  const state = locked
    ? t("review.resolve.protected")
    : kept
      ? t("review.resolve.kept")
      : setAside
        ? t("review.resolve.setAside")
        : null;
  const keepLabel = keepDisabled
    ? t("review.resolve.kept")
    : kept
      ? t("review.keepOnlyThis")
      : t("review.resolve.keepShort");
  const facts: { text: string; best?: string | false }[] = [
    ...(strengths.resolution === null
      ? []
      : [
          {
            text: strengths.resolution,
            best: strengths.mostPixels && t("review.resolve.best.pixels"),
          },
        ]),
    {
      text: formatBytes(row.sizeBytes, { locale }),
      best: strengths.largest && t("review.resolve.best.size"),
    },
    {
      text:
        row.date === null
          ? t("review.resolve.noDate")
          : t("review.resolve.dated", {
              date: formatDate(row.date, { locale }),
              source: formatMetadataSource(row.dateSource, t),
            }),
      best: strengths.newest && t("review.resolve.best.date"),
    },
  ];

  return (
    <article
      data-copy-row={row.source}
      data-copy-state={locked ? "protected" : kept ? "kept" : isProposed ? "proposed" : "open"}
      className={cn(
        "flex h-full min-w-0 flex-col overflow-hidden rounded-window border bg-card",
        kept || locked
          ? "border-success ring-1 ring-success"
          : isProposed && !setAside
            ? "border-suggest"
            : "border-border",
      )}
    >
      <Thumbnail
        path={row.source}
        maxPx={900}
        className="h-[clamp(8rem,30dvh,18rem)] md:h-[clamp(5rem,calc(100cqh-21.75rem),30rem)] w-full"
        onOpen={onEnlarge}
        openLabel={t("review.viewer.open", { name: row.name })}
      />

      <div className="flex min-w-0 flex-1 flex-col gap-0.5 px-4 pb-4 pt-3">
        <div className="flex min-w-0 items-center justify-between gap-3">
          <p className="truncate text-sm font-semibold text-foreground" title={row.folder}>
            {folderTail(row.folder)}
          </p>
          {isProposed && !locked && !kept && !setAside ? (
            <Suggested label={t("review.resolve.recommendation")} />
          ) : (
            state && (
              <Badge tone={kept || locked ? "success" : "neutral"}>
                {locked && <FiLock className="h-3 w-3" aria-hidden />}
                {kept && !locked && <FiCheck className="h-3 w-3" aria-hidden />}
                {state}
              </Badge>
            )
          )}
        </div>
        <button
          type="button"
          onClick={onOpenDetail}
          aria-label={t("review.resolve.detailsOf", { name: row.name })}
          className="-mx-1 flex min-h-6 max-w-full items-center self-start rounded-control px-1 text-left text-xs text-foreground underline decoration-border underline-offset-4 hover:decoration-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="truncate">{row.name}</span>
        </button>
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          {facts.map((fact) => (
            <span
              key={fact.text}
              className={cn(
                fact.best && "inline-flex items-center gap-1 font-semibold text-success",
              )}
            >
              {fact.best && <FiArrowUp className="h-3 w-3" aria-hidden />}
              {fact.text}
              {fact.best && <span className="font-normal">({fact.best})</span>}
            </span>
          ))}
        </p>
        {isProposed && !kept && !setAside && reason !== null && (
          <p className="text-xs text-suggest">{reason}</p>
        )}
        {(kept || setAside) && row.destination !== null && (
          <p className="truncate text-xs text-muted-foreground" title={row.destination}>
            {t("review.resolve.goesTo", {
              path: relativeDestination(row.destination, destinationRoot),
            })}
          </p>
        )}
        {cannotKeep && (
          <p className="text-xs text-muted-foreground">{t("review.resolve.cannotKeep")}</p>
        )}

        <div className="mt-auto pt-3">
          {locked ? (
            <p className="text-xs text-muted-foreground">{t("review.stack.baselineHelp")}</p>
          ) : (
            <Button
              variant={isProposed && !kept && !setAside ? "suggest" : "outline"}
              className="w-full justify-between"
              disabled={keepDisabled || cannotKeep}
              aria-label={`${keepLabel}${position < 9 && !keepDisabled && !cannotKeep ? ` ${position + 1}` : ""}: ${t("review.resolve.keepThis", { name: row.name, number: position + 1 })}`}
              aria-description={
                keepDisabled
                  ? t("review.resolve.alreadyKeeper")
                  : cannotKeep
                    ? t("review.resolve.cannotKeep")
                    : undefined
              }
              onClick={onKeep}
            >
              <span className="mr-auto">{keepLabel}</span>{" "}
              {position < 9 && !keepDisabled && !cannotKeep && (
                <kbd
                  aria-hidden
                  className="rounded-[3px] border border-current/30 px-2 text-3xs font-normal"
                >
                  {position + 1}
                </kbd>
              )}
            </Button>
          )}
        </div>
      </div>
    </article>
  );
}
