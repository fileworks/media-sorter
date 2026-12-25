/** What became of one file, said the same way in the live log and the report. */

import type { IconType } from "react-icons";
import {
  FiAlertTriangle,
  FiCheck,
  FiClock,
  FiCopy,
  FiHelpCircle,
  FiMinus,
  FiSlash,
  FiX,
} from "react-icons/fi";

import { useI18n } from "@/i18n/I18nContext";
import { cn } from "@/lib/utils";

const STATUS_STYLES: Record<string, { key: string; className: string; icon: IconType }> = {
  success: {
    key: "report.status.sorted",
    className: "text-success bg-success/10",
    icon: FiCheck,
  },
  unknown_date: {
    key: "report.status.unknownDate",
    className: "text-warning bg-warning/10",
    icon: FiHelpCircle,
  },
  future_date: {
    key: "report.status.futureDate",
    className: "text-warning bg-warning/10",
    icon: FiClock,
  },
  duplicate: {
    key: "report.status.duplicate",
    className: "text-info bg-info/10",
    icon: FiCopy,
  },
  failed: {
    key: "report.status.failed",
    className: "text-error bg-error/10",
    icon: FiX,
  },
  corrupted: {
    key: "report.status.corrupted",
    className: "text-warning bg-warning/10",
    icon: FiAlertTriangle,
  },
  junk: {
    key: "report.status.junk",
    className: "text-warning bg-warning/10",
    icon: FiSlash,
  },
  already_in_destination: {
    key: "report.status.inDestination",
    className: "text-info bg-info/10",
    icon: FiCopy,
  },
  kept_in_place: {
    key: "report.status.keptInPlace",
    className: "text-muted-foreground bg-muted",
    icon: FiMinus,
  },
  companion_left_in_place: {
    key: "report.status.keptInPlace",
    className: "text-muted-foreground bg-muted",
    icon: FiMinus,
  },
  incomplete_unit: {
    key: "report.status.incompleteUnit",
    className: "text-error bg-error/10",
    icon: FiX,
  },
  unmatched_companion: {
    key: "report.status.unmatchedCompanion",
    className: "text-warning bg-warning/10",
    icon: FiAlertTriangle,
  },
  cancelled: {
    key: "report.status.cancelled",
    className: "text-info bg-info/10",
    icon: FiSlash,
  },
  blocked: {
    key: "report.status.blocked",
    className: "text-error bg-error/10",
    icon: FiX,
  },
};

export function FileStatusBadge({
  status,
  coveredBy,
}: {
  status: string;
  /** For a file that is already there: whether only a compared folder has it. */
  coveredBy?: "reference" | "destination" | null;
}) {
  const { t } = useI18n();
  const s = STATUS_STYLES[status] ?? {
    key: status,
    className: "text-muted-foreground bg-muted",
    icon: FiMinus,
  };
  const Icon = s.icon;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-control px-2 py-0.5 text-xs font-medium",
        s.className,
      )}
    >
      <Icon className="h-3 w-3 shrink-0" aria-hidden />
      {coveredBy === "reference" ? t("report.status.inReference") : t(s.key, {}, status)}
    </span>
  );
}
