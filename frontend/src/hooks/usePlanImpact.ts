import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";

import { placedItems } from "@/lib/reviewRows";
import { api, type ReviewedSet } from "@/services/api";
import type { PlanImpact, PreviewItem, PreviewResult } from "@/types/api";

/** Canonical identity of the exact impact the user is reviewing. */
export function planImpactFingerprint(
  excludedRoots: readonly string[],
  reviewedSets: readonly ReviewedSet[],
): string {
  const roots = [...excludedRoots].sort();
  const sets = reviewedSets
    .map((set) => ({
      keep: set.keep,
      demote: [...set.demote].sort(),
      keep_all: set.keep_all === true,
    }))
    .sort((left, right) =>
      `${left.keep}\u0000${left.demote.join("\u0000")}\u0000${left.keep_all}`.localeCompare(
        `${right.keep}\u0000${right.demote.join("\u0000")}\u0000${right.keep_all}`,
      ),
    );
  return JSON.stringify({ roots, sets });
}

/**
 * What the scoped plan will do once Review's duplicate decisions are applied.
 */
export function usePlanImpact(
  planId: string | undefined,
  excludedRoots: string[],
  reviewedSets: ReviewedSet[] = [],
) {
  const fingerprint = planImpactFingerprint(excludedRoots, reviewedSets);
  const canonical = JSON.parse(fingerprint) as {
    roots: string[];
    sets: Array<{ keep: string; demote: string[]; keep_all: boolean }>;
  };
  return useQuery<PlanImpact>({
    queryKey: ["sorting", "impact", planId, fingerprint],
    queryFn: () => api.planImpact(planId as string, canonical.roots, canonical.sets),
    enabled: planId !== undefined,
    staleTime: Infinity,
  });
}

/**
 * The preview's files as the reviewed plan places them.
 *
 * Empty until the server has answered: the destinations from before the review
 * would name the wrong file as the one that is kept.
 */
export function useReviewedItems(
  result: PreviewResult | null,
  reviewedSets: ReviewedSet[],
): PreviewItem[] {
  const reviewed = result !== null && reviewedSets.length > 0;
  const { data } = useQuery({
    queryKey: ["reviewed-placements", result?.plan_id, result?.excluded_roots ?? [], reviewedSets],
    queryFn: () =>
      api.planPlacements(result?.plan_id as string, result?.excluded_roots ?? [], reviewedSets),
    enabled: reviewed,
    staleTime: Infinity,
    retry: false,
  });
  return useMemo(() => {
    if (!reviewed) return result?.items ?? [];
    return data ? placedItems(result.items, data) : [];
  }, [data, result, reviewed]);
}
