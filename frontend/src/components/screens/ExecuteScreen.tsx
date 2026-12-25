/**
 * Execute — the run itself.
 *
 * One big number, because during a twenty-minute operation the only question is
 * "how much longer". Everything else on the screen answers the second question,
 * "is it going well", and answers it with counts rather than adjectives: files
 * verified, duplicates set aside, errors. An error count of zero is worth
 * showing; a reassuring sentence is not.
 *
 * The phase rail is the real pipeline, not an idealised one. Conversion and
 * tagging happen inside the organise pass rather than as passes of their own,
 * so they are named as part of that step instead of being given chips that
 * would never light up on their own.
 */

import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { FiCheck } from "react-icons/fi";

import { CompanionEvidencePanel } from "@/components/CompanionEvidencePanel";
import { ProportionBar } from "@/components/ui/charts";
import { ScreenHeader } from "@/components/screens/ScreenHeader";
import { configFieldLabel } from "@/lib/configDiff";
import { contentRewrites } from "@/lib/configGates";
import { useI18n } from "@/i18n/I18nContext";
import { formatBytes, formatDuration } from "@/lib/formatters";
import { liveParts } from "@/lib/runParts";
import { cn } from "@/lib/utils";
import type { Config, PreviewItem, SortingStatus, TaskProgress } from "@/types/api";

type Phase = NonNullable<TaskProgress["phase"]>;

/** The four passes a sort actually makes, in order. */
const PHASE_ORDER: { id: string; phases: Phase[] }[] = [
  { id: "check", phases: ["validating"] },
  { id: "scan", phases: ["scanning_source"] },
  { id: "duplicates", phases: ["indexing_destination", "ranking"] },
  { id: "organize", phases: ["sorting"] },
];

function phaseIndex(phase: Phase | null | undefined): number {
  if (!phase) return 0;
  const found = PHASE_ORDER.findIndex((entry) => entry.phases.includes(phase));
  return found === -1 ? 0 : found;
}

interface ExecuteScreenProps {
  status: SortingStatus["status"];
  progress: TaskProgress | null;
  outcomes: Record<string, number>;
  error: string | null;
  config: Config;
  reportLoading?: boolean;
  onCancel: () => void;
  onRetry?: () => void;
  onRetryReport?: () => void;
  onStartNewRun?: () => void;
  onOpenHistory?: () => void;
  companionItems?: readonly PreviewItem[];
  /** Rendered under the cards — the live log. */
  children?: React.ReactNode;
}

export function ExecuteScreen({
  status,
  progress,
  outcomes,
  error,
  config,
  reportLoading = false,
  onCancel,
  onRetry,
  onRetryReport,
  onStartNewRun,
  onOpenHistory,
  companionItems = [],
  children,
}: ExecuteScreenProps) {
  const { t, locale } = useI18n();

  const percentage = Math.round(progress?.percentage ?? 0);
  const current = phaseIndex(progress?.phase);
  const done = status === "completed";
  const failed = status === "failed";
  const cancelled = status === "cancelled";
  const settled = done || failed || cancelled;

  const n = (value: number | undefined) => (value ?? 0).toLocaleString(locale);
  const parts = liveParts(outcomes).filter((part) => part.id !== "remaining");
  const errorCount = parts.find((part) => part.id === "attention")?.value ?? 0;

  const throughput = useMemo(() => {
    if (!progress?.bytes_done || !progress.bytes_total_known) return null;
    return t("execute.ofBytes", {
      done: formatBytes(progress.bytes_done, { locale }),
      total: formatBytes(progress.bytes_total ?? 0, { locale }),
    });
  }, [locale, progress, t]);

  const rewrites = contentRewrites(config);
  const eta = progress?.estimated_time_remaining_seconds ?? null;

  return (
    <div className="space-y-5">
      <div>
        <ScreenHeader
          title={t(
            failed
              ? "execute.titleFailed"
              : cancelled
                ? "execute.titleCancelled"
                : done
                  ? "execute.titleDone"
                  : "execute.title",
          )}
          subtitle={
            <span className="inline-flex flex-wrap items-center gap-2">
              {t("execute.confirmed")}
              {rewrites.length > 0 &&
                ` ${t("execute.confirmedContents", {
                  settings: rewrites.map((field) => configFieldLabel(field, locale)).join(", "),
                })}`}
            </span>
          }
        />
      </div>

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <section className="rounded-window border border-border bg-card p-6">
          <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <span
              className={cn(
                "text-3xl font-semibold tabular-nums",
                failed ? "text-error" : "text-foreground",
              )}
            >
              {settled ? (done ? "100%" : `${percentage}%`) : `${percentage}%`}
            </span>
            {/* The percentage changes on nearly every tick, so announcing it
                turned a long run into a stream of numbers that talked over
                everything else. The phase label changes when something
                genuinely happened, which is what a listener needs to hear. */}
            <span className="text-sm font-semibold text-foreground" aria-live="polite">
              {t(
                failed
                  ? "execute.phase.failed"
                  : cancelled
                    ? "execute.phase.cancelled"
                    : done
                      ? "execute.phase.done"
                      : `execute.phase.${PHASE_ORDER[current].id}`,
              )}
            </span>
            <span className="flex-1" />
            {!settled && eta !== null && (
              <span className="text-xs text-muted-foreground">
                {t("execute.timeLeft", {
                  duration: formatDuration(eta, { style: "long", locale }),
                })}
              </span>
            )}
          </div>

          <div
            className="mt-3 h-2.5 overflow-hidden rounded-full bg-muted"
            role="progressbar"
            aria-valuenow={percentage}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label={t("execute.title")}
          >
            <div
              className={cn(
                "h-full rounded-full transition-[width] duration-500",
                failed ? "bg-error" : "bg-primary",
              )}
              style={{ width: `${percentage}%` }}
            />
          </div>

          <p className="mt-3 text-xs text-muted-foreground">
            {/* The check of the destination does not know how many files there are. */}
            {t((progress?.total ?? 0) > 0 ? "execute.counts" : "execute.countsOpen", {
              done: n(progress?.current),
              total: n(progress?.total),
              errors: n(errorCount),
            })}
            {throughput && ` · ${throughput}`}
          </p>

          <ol className="mt-5 flex flex-wrap items-center gap-2">
            {PHASE_ORDER.map((entry, index) => {
              const complete = done || index < current;
              const active = !settled && index === current;
              return (
                <li key={entry.id} className="flex items-center gap-2">
                  {index > 0 && <span className="h-px w-4 bg-border" aria-hidden />}
                  <span
                    className={cn(
                      "inline-flex items-center gap-2 text-xs",
                      active && "font-semibold text-primary",
                      complete && !active && "text-muted-foreground",
                      !complete && !active && "text-faint",
                    )}
                    aria-current={active ? "step" : undefined}
                  >
                    <span
                      className={cn(
                        "flex h-4 w-4 shrink-0 items-center justify-center rounded-full",
                        complete && "bg-tint-success text-success",
                        active && "bg-primary",
                        !complete && !active && "border border-border",
                      )}
                      aria-hidden
                    >
                      {complete && <FiCheck className="h-2.5 w-2.5" />}
                      {active && (
                        <span className="h-1.5 w-1.5 rounded-full bg-primary-foreground" />
                      )}
                    </span>
                    {t(`execute.step.${entry.id}`)}
                  </span>
                </li>
              );
            })}
          </ol>

          {(config.convert_images || config.convert_videos || config.ai_tagging_enabled) && (
            <p className="mt-2 text-xs text-faint">{t("execute.organizeIncludes")}</p>
          )}

          {error && (
            <p
              className="mt-4 rounded-panel border border-error/40 bg-tint-error px-4 py-3 text-xs text-error"
              role="alert"
            >
              {error}
            </p>
          )}

          <div className="mt-5 flex flex-wrap items-center gap-3">
            {!settled && (
              <Button
                variant="outline"
                size="sm"
                onClick={onCancel}
                className="text-error hover:bg-tint-error"
              >
                {t("execute.cancelRun")}
              </Button>
            )}
            {(failed || cancelled) && onRetry && (
              <Button size="sm" onClick={onRetry}>
                {t("execute.retry")}
              </Button>
            )}
            {onRetryReport && (
              <Button size="sm" onClick={onRetryReport}>
                {t("execute.retryReport")}
              </Button>
            )}
            {settled && onOpenHistory && (
              <Button variant="outline" size="sm" onClick={onOpenHistory}>
                {t("execute.openHistory")}
              </Button>
            )}
            {settled && onStartNewRun && (
              <Button variant="outline" size="sm" onClick={onStartNewRun}>
                {t("report.startNewRun")}
              </Button>
            )}
            <span className="text-xs text-muted-foreground">
              <FiCheck className="mr-1 inline h-3 w-3 align-[-1px] text-success" aria-hidden />
              {t(config.copy_instead_of_move ? "execute.safeCopy" : "execute.safeMove")}
            </span>
          </div>
        </section>

        <section className="flex flex-col gap-3 rounded-window border border-border bg-card p-5">
          <h2 className="text-3xs font-semibold text-faint">{t("execute.soFar")}</h2>
          <ProportionBar segments={parts.map((part) => ({ ...part, label: part.id }))} />
          <dl className="space-y-3 text-xs">
            {parts.map((part) => (
              <div key={part.id} className="flex items-center gap-2">
                <span aria-hidden className={cn("h-2 w-2 rounded-full", part.className)} />
                <dt className="flex-1 text-muted-foreground">{t(`report.summary.${part.id}`)}</dt>
                <dd
                  className={cn(
                    "font-semibold tabular-nums",
                    part.id === "attention" && part.value > 0 ? "text-error" : "text-foreground",
                  )}
                >
                  {n(part.value)}
                </dd>
              </div>
            ))}
          </dl>
          {(outcomes.name_collision ?? 0) > 0 && (
            <p className="text-xs text-muted-foreground">
              {t("execute.renamed", { count: n(outcomes.name_collision) })}
            </p>
          )}

          <div className="flex-1" />

          <p className="border-t border-border pt-3 text-xs leading-relaxed text-faint">
            {reportLoading ? t("execute.reportLoading") : t("execute.reportNote")}
          </p>
        </section>
      </div>

      <CompanionEvidencePanel items={companionItems} compact />

      {children}
    </div>
  );
}
