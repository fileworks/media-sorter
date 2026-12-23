/**
 * The four steps, as the header's navigation.
 *
 * Current, done and not-yet are told apart by weight, a check and an underline,
 * so the flow reads without colour. A step that cannot be entered stays visible
 * and says why in its tooltip; the shape of the flow never changes.
 */

import { FiCheck } from "react-icons/fi";

import { Tooltip } from "@/components/ui/tooltip";
import { useI18n } from "@/i18n/I18nContext";
import { cn } from "@/lib/utils";
import { STAGE_LABELS, type Stage, type StageReadiness } from "@/lib/stageModel";

interface StageStepperProps {
  /** Null while a place outside the workflow, such as History, is open. */
  current: Stage | null;
  gate: (stage: Stage) => StageReadiness;
  complete: (stage: Stage) => boolean;
  onSelect: (stage: Stage) => void;
}

export function StageStepper({ current, gate, complete, onSelect }: StageStepperProps) {
  const { t } = useI18n();
  return (
    <nav aria-label={t("stage.navigation")} className="h-full min-w-0">
      <ol className="flex h-full min-w-0 items-stretch">
        {STAGE_LABELS.map(({ stage }, index) => {
          const active = stage === current;
          const done = complete(stage) && !active;
          const readiness = gate(stage);
          const reachable = readiness.canEnter || active;
          return (
            <li
              key={stage}
              className={cn("min-w-0", !active && current !== null && "hidden sm:block")}
            >
              <Tooltip label={readiness.reason ?? t(`stage.${stage}.description`)}>
                <button
                  type="button"
                  data-stage-id={stage}
                  disabled={!reachable}
                  aria-current={active ? "step" : undefined}
                  onClick={() => onSelect(stage)}
                  className={cn(
                    "relative flex h-full items-center gap-2 px-3 text-xs transition-colors lg:px-4",
                    "after:absolute after:inset-x-3 after:bottom-0 after:h-0.5 lg:after:inset-x-4",
                    "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                    active
                      ? "font-semibold text-foreground after:bg-primary"
                      : reachable
                        ? "text-muted-foreground hover:text-foreground"
                        : "cursor-not-allowed text-faint",
                  )}
                >
                  <span className="grid w-3 shrink-0 place-items-center tabular-nums" aria-hidden>
                    {done ? <FiCheck className="h-3.5 w-3.5 text-success" /> : index + 1}
                  </span>
                  <span className="truncate">{t(`stage.${stage}.label`)}</span>
                  {done && <span className="sr-only">{t("stage.complete")}</span>}
                </button>
              </Tooltip>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
