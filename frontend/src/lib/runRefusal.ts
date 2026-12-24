/** Why the backend would not start a run, in the reader's language. */

import { extractErrorMessage } from "@/lib/errorUtils";
import { formatBytes } from "@/lib/formatters";

type Translate = (key: string, params?: Record<string, string | number>) => string;

/** The `details.reason` values that all mean: the preview no longer holds. */
const OUTDATED: ReadonlySet<string> = new Set([
  "stale_preview",
  "stale_plan",
  "stale_plan_scope",
  "stale_catalog",
  "stale_destination",
  "missing_plan",
  "expired_plan",
  "destination_evidence_missing",
  "invalid_reviewed_tags",
]);

const REASONS: Readonly<Record<string, string>> = {
  cross_volume_move: "sort.refused.crossVolumeMove",
  conversion_across_volumes: "sort.refused.conversionAcrossDrives",
  recovery_in_progress: "sort.refused.recoveryInProgress",
  recovery_check_failed: "sort.refused.recoveryCheckFailed",
};

interface Volume {
  path: string;
  required_bytes: number;
  available_bytes: number;
}

/** The sentence for a refused start; an unknown reason keeps the backend's own. */
export function runRefusal(cause: unknown, t: Translate, locale: string): string {
  const { message, details } = extractErrorMessage(cause, t("sort.startFailed"));
  const { reason, volumes } = (details ?? {}) as { reason?: unknown; volumes?: Volume[] };
  if (typeof reason !== "string") return message;
  if (reason === "insufficient_space") {
    const full = volumes?.find((volume) => volume.required_bytes > volume.available_bytes);
    if (full === undefined) return message;
    return t("sort.refused.space", {
      path: full.path,
      needed: formatBytes(full.required_bytes, { locale }),
      free: formatBytes(full.available_bytes, { locale }),
    });
  }
  if (OUTDATED.has(reason)) return t("sort.refused.outdated");
  return REASONS[reason] ? t(REASONS[reason]) : message;
}
