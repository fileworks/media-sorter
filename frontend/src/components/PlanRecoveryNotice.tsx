/** Says why the last reviewed plan could not be reopened, with a retry only when one can help. */

import { StateView } from "@/components/StateView";
import { Button } from "@/components/ui/button";
import type { usePreview } from "@/hooks/usePreview";
import { useI18n } from "@/i18n/I18nContext";

interface PlanRecoveryNoticeProps {
  failure: NonNullable<ReturnType<typeof usePreview>["recoveryFailure"]>;
  onRetry: () => void;
}

export function PlanRecoveryNotice({ failure, onRetry }: PlanRecoveryNoticeProps) {
  const { t } = useI18n();
  return (
    <StateView
      variant="warning"
      compact
      title={t("review.persistence.recoveryTitle")}
      detail={failure.message}
      action={
        failure.refusal === "unavailable" ? (
          <Button variant="outline" size="sm" disabled={failure.retrying} onClick={onRetry}>
            {t("state.retry")}
          </Button>
        ) : undefined
      }
    />
  );
}
