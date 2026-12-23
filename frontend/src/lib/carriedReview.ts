/**
 * What survives when a plan is calculated again: the answers, not the ids.
 *
 * A new plan has new set and member ids, so an answer is remembered by the files
 * it was given for. It is only given again for a set of exactly the same kind and
 * files, unchanged since; anything that changed is a new question and opens.
 */

import {
  decisionFits,
  usableDecisions,
  type DecisionSet,
  type DuplicateDecision,
} from "@/lib/duplicateDecisions";

export interface CarriedReview {
  /** By set content: the path to keep, or null for "not duplicates". */
  answers: ReadonlyMap<string, string | null>;
  /** By file, with the version it was: another file at the same path is not it. */
  tags: ReadonlyMap<string, { tags: string[]; version: string | undefined }>;
}

/** Size and modification time of each file, as one string. */
type Versions = ReadonlyMap<string, string>;

function contentKey(set: DecisionSet, versions: Versions): string {
  return JSON.stringify([
    set.kind ?? "",
    ...[...set.members.values()].sort().map((path) => [path, versions.get(path) ?? null]),
  ]);
}

export function rememberReview(
  decisions: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
  versions: Versions,
  tags: ReadonlyMap<string, string[]>,
): CarriedReview {
  const answers = new Map<string, string | null>();
  for (const [setId, decision] of decisions) {
    const set = sets.get(setId);
    if (set === undefined || !decisionFits(set, decision)) continue;
    answers.set(
      contentKey(set, versions),
      decision.kind === "keep_all" ? null : set.members.get(decision.memberId)!,
    );
  }
  return {
    answers,
    tags: new Map(
      [...tags].map(([path, list]) => [path, { tags: list, version: versions.get(path) }]),
    ),
  };
}

/** The remembered answers as decisions about the new plan's sets. */
export function restoreReview(
  carried: CarriedReview,
  sets: ReadonlyMap<string, DecisionSet>,
  versions: Versions,
  /** Files the new plan proposes tags for; only those can be edited. */
  taggable: ReadonlySet<string>,
): {
  decisions: Map<string, DuplicateDecision>;
  tags: Map<string, string[]>;
  reopened: number;
  tagsDropped: number;
} {
  const decisions = new Map<string, DuplicateDecision>();
  // The plan and the catalog can both describe one set; it is answered once,
  // under the identity that comes first.
  const answered = new Set<string>();
  for (const [setId, set] of sets) {
    const key = contentKey(set, versions);
    const keep = carried.answers.get(key);
    if (keep === undefined || answered.has(key)) continue;
    answered.add(key);
    if (keep === null) {
      decisions.set(setId, { kind: "keep_all" });
      continue;
    }
    const memberId = [...set.members].find(([, path]) => path === keep)?.[0];
    if (memberId !== undefined) decisions.set(setId, { kind: "keeper", memberId });
  }
  const usable = usableDecisions(decisions, sets);
  const tags = new Map(
    [...carried.tags]
      .filter(([path, { version }]) => taggable.has(path) && versions.get(path) === version)
      .map(([path, edit]) => [path, edit.tags]),
  );
  return {
    decisions: usable,
    tags,
    tagsDropped: carried.tags.size - tags.size,
    reopened: Math.max(carried.answers.size - usable.size, 0),
  };
}
