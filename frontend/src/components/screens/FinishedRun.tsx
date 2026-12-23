/** The run is over: the result, its report, and the next lifecycle action. */

import { ReportPanel } from "@/components/ReportPanel";
import { ScreenHeader } from "@/components/screens/ScreenHeader";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/I18nContext";
import { revealPath } from "@/lib/reveal";
import { isTauri } from "@/lib/utils";
import type { OperationReport } from "@/types/api";

export function FinishedRun({
  report,
  onStartNewRun,
}: {
  report: OperationReport;
  onStartNewRun: () => void;
}) {
  const { t } = useI18n();

  return (
    <div className="space-y-4">
      <ScreenHeader
        title={t("execute.titleDone")}
        actions={
          <>
            {isTauri && report.dest_path && (
              <Button variant="outline" size="sm" onClick={() => void revealPath(report.dest_path)}>
                {t("execute.showResult")}
              </Button>
            )}
            <Button size="sm" onClick={onStartNewRun}>
              {t("report.startNewRun")}
            </Button>
          </>
        }
      />
      <ReportPanel report={report} />
    </div>
  );
}
