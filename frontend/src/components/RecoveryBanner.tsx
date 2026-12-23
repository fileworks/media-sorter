/**
 * What the app says after it was interrupted, and what it refuses to do next.
 *
 * Leftovers the backend could match to a verified copy are reported as already
 * handled. Anything it could not is listed individually and blocks a new run —
 * not because the app is fragile, but because starting fresh over ambiguous
 * artifacts is how the one remaining copy of something gets overwritten.
 */

import { buildRecoveryPlan, type RecoveryOperation } from "@/lib/startupRecovery";
import { StateView } from "@/components/StateView";
import { Button } from "@/components/ui/button";
import type { useStartupRecovery } from "@/hooks/useStartupRecovery";
import { useI18n } from "@/i18n/I18nContext";
import { severityClass } from "@/lib/statusPresentation";

interface RecoveryNoticesProps {
  recovery: ReturnType<typeof useStartupRecovery>;
  onOpenReport: (operationId: string) => void;
}

/** Everything the startup check has to say, above whichever stage is open. */
export function RecoveryNotices({ recovery, onOpenReport }: RecoveryNoticesProps) {
  const { t } = useI18n();
  return (
    <>
      {recovery.recoveryCheckFailed && (
        <StateView
          variant="warning"
          compact
          title={t("recovery.check.failed")}
          detail={t("recovery.check.guidance")}
          action={
            <>
              <Button size="sm" disabled={recovery.settlingCheck} onClick={recovery.retryCheck}>
                {t("recovery.check.retry")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={recovery.settlingCheck}
                onClick={recovery.continueUnchecked}
              >
                {t("recovery.check.continue")}
              </Button>
            </>
          }
        />
      )}
      {recovery.recoveryOperations.map((operation) => (
        <RecoveryBanner
          key={operation.operation_id}
          operation={operation}
          acknowledging={recovery.acknowledging}
          onAcknowledge={() => recovery.acknowledgeRecovery(operation.operation_id)}
          onOpenReport={onOpenReport}
        />
      ))}
    </>
  );
}

interface RecoveryBannerProps {
  operation: RecoveryOperation;
  /** The person has looked at the files; nothing is deleted or moved by this. */
  onAcknowledge?: () => void;
  acknowledging?: boolean;
  onOpenReport?: (operationId: string) => void;
}

export function RecoveryBanner({
  operation,
  onAcknowledge,
  acknowledging = false,
  onOpenReport,
}: RecoveryBannerProps) {
  const { t, tCount } = useI18n();
  const plan = buildRecoveryPlan(operation);
  const severity = plan.blocksNewOperations ? "warning" : "info";

  return (
    <section
      className={`rounded-panel border p-3 ${severityClass(severity)}`}
      data-severity={severity}
      role={plan.blocksNewOperations ? "alert" : "status"}
      aria-live={plan.blocksNewOperations ? "assertive" : "polite"}
    >
      <h2 className="text-sm font-medium text-foreground">
        {tCount(plan.headlineKey, plan.decisions.length)}
      </h2>
      <p className="mt-1 text-xs text-muted-foreground">{t(plan.guidanceKey)}</p>

      {plan.automatic.length > 0 && (
        <p className="mt-2 text-xs text-muted-foreground">
          {tCount("recovery.automatic", plan.automatic.length)}
        </p>
      )}

      {plan.decisions.length > 0 && (
        <ul className="mt-3 space-y-2">
          {plan.decisions.map(({ artifact, explanationKey }) => (
            <li
              key={artifact.action_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-panel border border-border p-2"
            >
              <div className="min-w-0">
                {/* The whole path: finding this file is the point. */}
                <p className="break-all text-xs text-foreground">{artifact.path}</p>
                <p className="text-2xs text-muted-foreground">{t(explanationKey)}</p>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div className="mt-3 flex flex-wrap gap-2">
        {onAcknowledge && (
          <Button size="sm" disabled={acknowledging} onClick={onAcknowledge}>
            {t("recovery.acknowledge")}
          </Button>
        )}
        {onOpenReport && (
          <Button variant="outline" size="sm" onClick={() => onOpenReport(plan.operationId)}>
            {t("recovery.openReport")}
          </Button>
        )}
      </div>
    </section>
  );
}
