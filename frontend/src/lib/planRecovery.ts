import type { PreviewResult } from "@/services/api";

/**
 * What a failed recovery says about the saved plan.
 *
 * - `gone`: the backend looked and this plan can never be used again.
 * - `newer_build`: the plan is intact but only a newer MediaSorter can read it.
 * - `unavailable`: nothing is known about the plan. A timeout, a restarting
 *   backend or an answer this build does not recognise must not cost the user a
 *   reviewed plan and its decisions.
 */
export type PlanRecoveryRefusal = "gone" | "newer_build" | "unavailable";

/** The `details.reason` values `GET /sorting/plans/{id}/recovery` refuses for good. */
const GONE_REASONS: ReadonlySet<string> = new Set([
  "expired_plan",
  "missing_plan",
  "missing_review_snapshot",
  "stale_review_snapshot",
  "stale_recovery",
  "stale_plan_scope",
  "invalid_review_state",
  "stale_review_state",
]);

export function planRecoveryRefusal(cause: unknown): PlanRecoveryRefusal {
  const response = (
    cause as {
      response?: { status?: number; data?: { details?: { reason?: unknown } | null } };
    } | null
  )?.response;
  const reason = response?.data?.details?.reason;
  if (response?.status !== 409 || typeof reason !== "string") return "unavailable";
  if (reason === "unsupported_plan") return "newer_build";
  return GONE_REASONS.has(reason) ? "gone" : "unavailable";
}

/**
 * The roots a plan was built without, in the form run requests accept.
 *
 * Ids when the snapshot has them, because Sources matches cards by id. Paths are
 * accepted by the same requests and keep the scope right for a snapshot without
 * ids. Neither field means nothing was left out.
 */
export function recoveredExclusions(
  result: Pick<PreviewResult, "excluded_root_ids" | "excluded_roots">,
): string[] {
  const ids = result.excluded_root_ids ?? [];
  return [...(ids.length > 0 ? ids : (result.excluded_roots ?? []))];
}
