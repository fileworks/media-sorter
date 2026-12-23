/**
 * The persistent operation center, and the Execute preflight.
 *
 * The center stays available while you look at something else: an operation
 * that is running has to be findable without navigating back to wherever it was
 * started. The preflight is its opposite — a screen you read once, carefully,
 * before anything moves.
 */

import { useState } from "react";
import {
  FiActivity,
  FiAlertTriangle,
  FiChevronDown,
  FiCopy,
  FiFolder,
  FiLock,
  FiMinus,
} from "react-icons/fi";

import { CompanionEvidencePanel } from "@/components/CompanionEvidencePanel";
import { StateView } from "@/components/StateView";
import { ProgressBar } from "@/components/ui/progress";
import { useI18n } from "@/i18n/I18nContext";
import { cn } from "@/lib/utils";
import { formatBytesShort } from "@/lib/formatters";
import {
  centerBadge,
  centerState,
  isRunning,
  preflight,
  reportView,
  type OperationSummary,
  type PreflightInput,
} from "@/lib/operationCenter";
import { useOperationLiveness } from "@/hooks/useOperationLiveness";
import type { PreviewItem, TaskProgress } from "@/types/api";

const TONE_CLASS = {
  neutral: "text-muted-foreground",
  info: "text-info",
  warning: "text-warning",
  error: "text-error",
} as const;

interface OperationCenterProps {
  operations: OperationSummary[];
  seen?: string[];
  progress?: TaskProgress | null;
  activePath?: string | null;
  /** Opens History, where each finished run's report, set-aside files and logs live. */
  onOpen?: () => void;
}

export function OperationCenter({
  operations,
  seen = [],
  progress = null,
  activePath = null,
  onOpen,
}: OperationCenterProps) {
  const { t, locale } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const state = centerState(operations, seen);
  const badge = centerBadge(state);
  const badgeTitle = state.active
    ? t("operations.inProgress", {
        kind: t(`operations.kind.${state.active.kind}`),
      })
    : state.recent.some(
          (operation) => operation.recoveryState === "required" || operation.counts.failed > 0,
        )
      ? t("operations.needsAttention")
      : state.unread.length > 0
        ? t("operations.finishedWarnings")
        : t("operations.nothingRunning");
  const { view, message } = useOperationLiveness(progress, { activePath });

  return (
    <section className="overflow-hidden rounded-window border border-border/80 bg-card shadow-sm">
      <button
        type="button"
        onClick={() => setExpanded((open) => !open)}
        aria-expanded={expanded}
        className="flex min-h-11 w-full items-center gap-3 px-3 py-2 text-left transition-colors hover:bg-muted"
      >
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-panel bg-muted text-muted-foreground">
          <FiActivity className="h-3.5 w-3.5" aria-hidden />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-xs font-semibold text-foreground">
            {t("operations.title")}
          </span>
          <span className={`block truncate text-2xs ${TONE_CLASS[badge.tone]}`}>
            {badge.count > 0 ? `${badge.count} · ${badgeTitle}` : badgeTitle}
          </span>
        </span>
        <FiChevronDown
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform",
            expanded && "rotate-180",
          )}
          aria-hidden
        />
      </button>

      {state.active && (
        <div className="border-t border-border px-3 py-2" role="status" aria-live="polite">
          <p className="text-sm text-foreground">
            {t("operations.inProgress", {
              kind: t(`operations.kind.${state.active.kind}`),
            })}
          </p>
          {message && (
            <p className="text-xs text-muted-foreground">
              {t(message.messageKey, {
                ...message.params,
                ...(typeof message.params.current === "number"
                  ? { current: message.params.current.toLocaleString(locale) }
                  : {}),
                ...(typeof message.params.total === "number"
                  ? { total: message.params.total.toLocaleString(locale) }
                  : {}),
                phase: message.phase
                  ? t(`progress.phase.${message.phase}`, undefined, t("progress.phase.working"))
                  : "",
              })}
            </p>
          )}
          {view?.determinate && view.percentage !== null && (
            <ProgressBar
              value={view.percentage}
              label={t("operations.inProgress", {
                kind: t(`operations.kind.${state.active.kind}`),
              })}
              className="mt-1 h-1.5 bg-muted"
            />
          )}
        </div>
      )}

      {expanded && (
        <ul className="divide-y divide-border border-t border-border">
          {state.recent.length === 0 ? (
            <li className="px-3 py-2 text-xs text-muted-foreground">{t("operations.empty")}</li>
          ) : (
            state.recent.slice(0, 20).map((operation) => {
              const report = reportView(operation);
              return (
                <li key={operation.operationId} className="px-3 py-2">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <span className="text-sm text-foreground">
                      {t(`operations.kind.${operation.kind}`)} · {t(report.headlineKey)}
                    </span>
                    {operation.bytesWritten !== null && (
                      <span className="text-2xs text-muted-foreground">
                        {t("operations.written", {
                          bytes: formatBytesShort(operation.bytesWritten),
                        })}
                      </span>
                    )}
                  </div>
                  {report.facts.length > 0 && (
                    <dl className="mt-1 flex flex-wrap gap-x-3 text-2xs text-muted-foreground">
                      {report.facts.map((fact) => (
                        <span key={fact.labelKey}>
                          {t(fact.labelKey)}: {fact.value.toLocaleString(locale)}
                        </span>
                      ))}
                    </dl>
                  )}
                  {report.nextStepKeys.length > 0 && (
                    <p className="mt-1 text-2xs text-warning">{t(report.nextStepKeys[0])}</p>
                  )}
                  {onOpen && !isRunning(operation) && (
                    <div className="mt-1">
                      <button
                        type="button"
                        onClick={onOpen}
                        className="rounded-control border border-border px-2 py-0.5 text-2xs hover:border-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        {t("operations.openHistory")}
                      </button>
                    </div>
                  )}
                </li>
              );
            })
          )}
        </ul>
      )}
    </section>
  );
}

/** What a line is about, not a verdict: nothing has happened yet, so nothing is green. */
function EffectIcon({ messageKey }: { messageKey?: string }) {
  const Icon = messageKey?.includes(".copy")
    ? FiCopy
    : messageKey?.includes(".reference")
      ? FiLock
      : messageKey?.includes(".quarantine")
        ? FiFolder
        : FiMinus;
  return <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />;
}

interface ExecutePreflightProps {
  input: PreflightInput;
  companionItems?: readonly PreviewItem[];
  onAcknowledge: (acknowledged: boolean) => void;
}

export function ExecutePreflight({
  input,
  companionItems = [],
  onAcknowledge,
}: ExecutePreflightProps) {
  const { t, tCount } = useI18n();
  const result = preflight(input);
  // A line that carries a count resolves through the counted lookup, so every
  // producer of these lines gets the singular for free rather than each one
  // remembering to ask for it.
  const lineText = (line: (typeof result.reversible)[number]) => {
    if (line.messageKey === undefined) return line.text;
    const count = line.params?.count;
    return typeof count === "number"
      ? tCount(line.messageKey, count, line.params)
      : t(line.messageKey, line.params, line.text);
  };

  const effects = [
    ...result.irreversible.filter((line) => line.tone === "warning"),
    ...result.reversible.filter((line) => line.messageKey !== "preflight.reversible.none"),
    ...result.irreversible.filter((line) => line.tone !== "warning"),
  ];

  return (
    <section className="space-y-4" aria-label={t("preflight.title")}>
      <div className="overflow-hidden rounded-window border border-border bg-card">
        <ul aria-live="polite">
          {effects.map((line) => (
            <li
              key={line.text}
              className="flex items-start gap-3 border-b border-border px-4 py-3 text-sm text-foreground"
            >
              {line.tone === "warning" ? (
                <FiAlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
              ) : (
                <EffectIcon messageKey={line.messageKey} />
              )}
              {lineText(line)}
            </li>
          ))}
        </ul>

        {(result.blocking.length > 0 || result.needsAcknowledgement) && (
          <div className="space-y-3 px-4 py-4">
            {result.blocking.map((line) => (
              <StateView
                key={line.text}
                variant={
                  line.messageKey === "preflight.blocking.impactLoading"
                    ? "loading"
                    : line.tone === "error"
                      ? "error"
                      : "warning"
                }
                title={lineText(line)}
                compact
              />
            ))}
            {result.needsAcknowledgement && (
              <label className="flex items-start gap-2 text-sm text-foreground">
                <input
                  type="checkbox"
                  checked={input.acknowledgedSourceMutations}
                  disabled={input.impactState !== "ready"}
                  onChange={(event) => onAcknowledge(event.target.checked)}
                  className="mt-0.5 h-4 w-4 shrink-0 rounded-control border-input text-primary focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:border-border disabled:bg-muted"
                />
                {t(result.acknowledgementKey)}
              </label>
            )}
          </div>
        )}
      </div>
      <CompanionEvidencePanel items={companionItems} compact />
    </section>
  );
}
