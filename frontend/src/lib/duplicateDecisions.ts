import {
  effectivePolicy,
  keeperByPolicy,
  keeperRanking,
  type DuplicateGroup,
  type KeeperRankingRung,
} from "@/lib/reviewWorkbench";
import type { KeeperPolicyId } from "@/services/api";

/** A binding answer for one duplicate set. */
export type DuplicateDecision = { kind: "keeper"; memberId: string } | { kind: "keep_all" };

/** A rule-ranked answer that remains non-binding until somebody accepts it. */
export interface KeeperProposal {
  memberId: string;
  policy: KeeperPolicyId;
  rationale: KeeperRationale;
}

/** Structured, reviewable evidence for a non-binding keeper proposal. */
export interface RationaleMessage {
  key: string;
  params?: Record<string, string | number>;
}

export interface KeeperRationale {
  /** The one fact that decided it. */
  winningRung: RationaleMessage;
  /** What the rule could not know, when that matters for the answer. */
  limitation: RationaleMessage | null;
}

/** Whether a fact this rule ranks by is missing from one of the copies. */
function lacksFacts(group: DuplicateGroup, policy: KeeperPolicyId): boolean {
  return group.members.some(({ facts }) =>
    ["newest", "oldest", "smart"].includes(policy)
      ? !facts.modified_at.known
      : ["best_quality", "highest_resolution"].includes(policy) &&
        (!facts.width.known || !facts.height.known),
  );
}

const RUNG_KEYS: Record<KeeperRankingRung, string> = {
  copy_markers: "review.resolve.rationale.rung.copyMarkers",
  path_depth: "review.resolve.rationale.rung.pathDepth",
  oldest_modified: "review.resolve.rationale.rung.oldestDate",
  newest_modified: "review.resolve.rationale.rung.newestDate",
  largest_size: "review.resolve.rationale.rung.largestSize",
  smallest_size: "review.resolve.rationale.rung.smallestSize",
  pixel_count: "review.resolve.rationale.rung.pixelCount",
  longest_filename: "review.resolve.rationale.rung.longestFilename",
  shortest_filename: "review.resolve.rationale.rung.shortestFilename",
  stable_identity: "review.resolve.rationale.rung.stableIdentity",
};

function limitation(
  policy: KeeperPolicyId,
  factsMissing: boolean,
  staysInPlace: boolean,
): RationaleMessage | null {
  if (staysInPlace) return { key: "review.resolve.rationale.limitation.staysInPlace" };
  if (!factsMissing) return null;
  if (policy === "best_quality") {
    return { key: "review.resolve.rationale.limitation.unmeasuredQuality" };
  }
  if (policy === "highest_resolution") {
    return { key: "review.resolve.rationale.limitation.allDimensionsRequired" };
  }
  if (policy === "newest" || policy === "oldest") {
    return { key: "review.resolve.rationale.limitation.undatedExcluded" };
  }
  if (policy === "smart") {
    return { key: "review.resolve.rationale.limitation.undatedLast" };
  }
  return null;
}

/** Why the rule suggests this copy, in one fact, and what it could not see. */
export function keeperRationale(group: DuplicateGroup, policy: KeeperPolicyId): KeeperRationale {
  const decisiveRung = keeperRanking(group, policy)?.decisiveRung ?? "stable_identity";
  const applied = effectivePolicy(group, policy);
  return {
    winningRung: { key: RUNG_KEYS[decisiveRung] },
    limitation: limitation(
      applied,
      lacksFacts(group, applied),
      group.keepable_member_ids !== undefined,
    ),
  };
}

export type DuplicateDecisionState = "undecided" | "proposed" | "decided";

/** One predicate per state; every Review surface imports these definitions. */
export function isUndecidedState(state: DuplicateDecisionState): state is "undecided" {
  return state === "undecided";
}

export function isProposedState(state: DuplicateDecisionState): state is "proposed" {
  return state === "proposed";
}

export function isDecidedState(state: DuplicateDecisionState): state is "decided" {
  return state === "decided";
}

/** Proposals are non-binding, so both proposed and undecided are outstanding. */
export function isOutstandingState(state: DuplicateDecisionState): boolean {
  return !isDecidedState(state);
}

/**
 * Which copy the current rule ranks first, for every set it can rank.
 *
 * A recommendation is a *reading of the files*, so it does not stop existing
 * because the reader answered. Accepting one used to remove it — the map was
 * built only for undecided sets — and the compare dialog then said "there is
 * no recommendation for this set" about the very recommendation the user had
 * just taken. It survives the decision it produced, and every surface that
 * shows one shows it beside whatever was chosen.
 *
 * Protected references are answers supplied by the library contract rather
 * than anything a rule ranked, so they are excluded outright.
 */
export function keeperRecommendations(
  groups: readonly DuplicateGroup[],
  policy: KeeperPolicyId,
): Map<string, KeeperProposal> {
  const recommendations = new Map<string, KeeperProposal>();
  for (const group of groups) {
    if (group.members.some((member) => member.role === "reference")) continue;
    const memberId = keeperByPolicy(group, policy);
    if (memberId !== null) {
      recommendations.set(group.group_id, {
        memberId,
        policy,
        rationale: keeperRationale(group, policy),
      });
    }
  }
  return recommendations;
}

/**
 * The recommendations that are still *offers* — the ones nobody has answered.
 *
 * This is what "accept all recommendations" acts on and what the outstanding
 * count is measured against: a recommendation the user already took is not an
 * outstanding proposal, and reopening it would let one click overwrite a
 * decision that had been made deliberately.
 */
export function keeperProposals(
  groups: readonly DuplicateGroup[],
  policy: KeeperPolicyId,
  decisions: ReadonlyMap<string, DuplicateDecision>,
): Map<string, KeeperProposal> {
  const proposals = new Map<string, KeeperProposal>();
  for (const [groupId, recommendation] of keeperRecommendations(groups, policy)) {
    if (!decisions.has(groupId)) proposals.set(groupId, recommendation);
  }
  return proposals;
}

export function decisionState(
  setId: string,
  decisions: ReadonlyMap<string, DuplicateDecision>,
  proposals: ReadonlyMap<string, KeeperProposal>,
): DuplicateDecisionState {
  if (decisions.has(setId)) return "decided";
  if (proposals.has(setId)) return "proposed";
  return "undecided";
}

// ── Sets that share a file ───────────────────────────────────────────────────

/** One set a decision can name: every member's file, by member id. */
export interface DecisionSet {
  id: string;
  members: ReadonlyMap<string, string>;
  kind?: string;
  /** The only member ids that can be kept, when that is not all of them. */
  keepable?: readonly string[];
}

/** Whether a decision names an outcome this set can have. */
export function decisionFits(set: DecisionSet, decision: DuplicateDecision): boolean {
  if (decision.kind === "keep_all") return true;
  return set.members.has(decision.memberId) && (set.keepable?.includes(decision.memberId) ?? true);
}

interface Demotion {
  setId: string;
  keeper: string;
}

/** For every file a decision sets aside, which copy it follows and who said so. */
function demotionsOf(
  decisions: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
): Map<string, Demotion[]> {
  const demotions = new Map<string, Demotion[]>();
  for (const [setId, decision] of decisions) {
    if (decision.kind !== "keeper") continue;
    const members = sets.get(setId)?.members;
    const keeper = members?.get(decision.memberId);
    if (members === undefined || keeper === undefined) continue;
    for (const path of members.values()) {
      if (path === keeper) continue;
      const known = demotions.get(path);
      if (known) known.push({ setId, keeper });
      else demotions.set(path, [{ setId, keeper }]);
    }
  }
  return demotions;
}

/** The decision through which `from` ends up below one of `targets`, if any. */
function demotionTowards(
  from: string,
  targets: ReadonlySet<string>,
  demotions: ReadonlyMap<string, Demotion[]>,
): string | null {
  for (const first of demotions.get(from) ?? []) {
    const pending = [first.keeper];
    const seen = new Set<string>();
    while (pending.length > 0) {
      const path = pending.pop()!;
      if (targets.has(path)) return first.setId;
      if (seen.has(path)) continue;
      seen.add(path);
      for (const next of demotions.get(path) ?? []) pending.push(next.keeper);
    }
  }
  return null;
}

/**
 * Keep one copy of a set, reopening whichever earlier answers say the opposite.
 *
 * One file can be in an exact and a similar set. "B over A" and "C over A" agree,
 * and so do "A over B" and "C over A": C stays and the other two are set aside.
 * "A over B" and "B over A" do not. The latest choice stands and the other set
 * goes back to being undecided, so nothing contradictory can reach a run.
 */
export function withKeeper(
  current: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
  setId: string,
  memberId: string,
): Map<string, DuplicateDecision> {
  const next = new Map(current);
  next.delete(setId);
  const members = sets.get(setId)?.members;
  const keeper = members?.get(memberId);
  if (members !== undefined && keeper !== undefined) {
    const demoted = new Set([...members.values()].filter((path) => path !== keeper));
    for (;;) {
      const opposing = demotionTowards(keeper, demoted, demotionsOf(next, sets));
      if (opposing === null) break;
      next.delete(opposing);
    }
  }
  return next.set(setId, { kind: "keeper", memberId });
}

interface KeeperChoice {
  groupId: string;
  memberId: string;
}

/**
 * The bulk form. A rule run over many sets never overturns an answer outside the
 * batch, and a set it cannot decide keeps the answer it had.
 */
export function withKeepers(
  current: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
  choices: readonly KeeperChoice[],
): Map<string, DuplicateDecision> {
  for (let batch = choices; ;) {
    const { next, lost } = applyKeepers(current, sets, batch);
    if (lost.size === 0) return next;
    // These sets keep their answer from the start, so the new ones respect it.
    batch = batch.filter(({ groupId }) => !lost.has(groupId));
  }
}

/** One attempt, and which sets it would cost the answer they had. */
function applyKeepers(
  current: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
  choices: readonly KeeperChoice[],
): { next: Map<string, DuplicateDecision>; lost: Set<string> } {
  const next = new Map(current);
  for (const choice of choices) next.delete(choice.groupId);
  const demotions = demotionsOf(next, sets);
  /** Records the answer unless it contradicts one that is already there. */
  const keep = (groupId: string, memberId: string): boolean => {
    const members = sets.get(groupId)?.members;
    const keeper = members?.get(memberId);
    if (members !== undefined && keeper !== undefined) {
      const demoted = [...members.values()].filter((path) => path !== keeper);
      if (demotionTowards(keeper, new Set(demoted), demotions) !== null) return false;
      for (const path of demoted) {
        const known = demotions.get(path);
        if (known) known.push({ setId: groupId, keeper });
        else demotions.set(path, [{ setId: groupId, keeper }]);
      }
    }
    next.set(groupId, { kind: "keeper", memberId });
    return true;
  };
  const refused = choices.filter(({ groupId, memberId }) => !keep(groupId, memberId));
  const lost = new Set<string>();
  for (const { groupId } of refused) {
    const before = current.get(groupId);
    if (before?.kind === "keeper") {
      if (!keep(groupId, before.memberId)) lost.add(groupId);
    } else if (before !== undefined) next.set(groupId, before);
  }
  return { next, lost };
}

/** Keep every member of many sets, under the same promise as `withKeepers`. */
export function withManyKeptWhole(
  current: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
  setIds: readonly string[],
): Map<string, DuplicateDecision> {
  const next = new Map(current);
  for (const setId of setIds) next.delete(setId);
  const demotions = demotionsOf(next, sets);
  for (const setId of setIds) {
    const members = new Set(sets.get(setId)?.members.values() ?? []);
    const contradicts = [...members].some((path) =>
      demotions.get(path)?.some(({ keeper }) => members.has(keeper)),
    );
    const before = current.get(setId);
    if (!contradicts) next.set(setId, { kind: "keep_all" });
    else if (before !== undefined) next.set(setId, before);
  }
  return next;
}

/** Keep every member, reopening answers that set one of them aside for another. */
export function withKeepAll(
  current: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
  setId: string,
): Map<string, DuplicateDecision> {
  const next = new Map(current);
  const demotions = demotionsOf(next, sets);
  const members = new Set(sets.get(setId)?.members.values() ?? []);
  for (const path of members) {
    for (const demotion of demotions.get(path) ?? []) {
      if (members.has(demotion.keeper)) next.delete(demotion.setId);
    }
  }
  return next.set(setId, { kind: "keep_all" });
}

/**
 * Only the decisions a run can follow literally.
 *
 * A keeper that is not in its set, or keepers that set each other aside, are not
 * answers. Those sets read as undecided instead of falling back to a guess.
 */
export function usableDecisions(
  decisions: ReadonlyMap<string, DuplicateDecision>,
  sets: ReadonlyMap<string, DecisionSet>,
): Map<string, DuplicateDecision> {
  const usable = new Map(
    [...decisions].filter(([setId, decision]) => {
      const set = sets.get(setId);
      return set !== undefined && decisionFits(set, decision);
    }),
  );
  const demotions = demotionsOf(usable, sets);
  const settled = new Set<string>();
  const settles = (path: string, active: Set<string>): boolean => {
    if (settled.has(path)) return true;
    if (active.has(path)) return false;
    active.add(path);
    const ok = (demotions.get(path) ?? []).every((next) => settles(next.keeper, active));
    active.delete(path);
    if (ok) settled.add(path);
    return ok;
  };
  for (const [setId, decision] of [...usable]) {
    if (decision.kind !== "keeper") continue;
    const keeper = sets.get(setId)!.members.get(decision.memberId)!;
    if (!settles(keeper, new Set())) usable.delete(setId);
  }
  return usable;
}

/** Stable set identity for catalog rows, used by folder-scoped bulk choices. */
export function sourceFolder(path: string): string {
  const normalized = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const separator = normalized.lastIndexOf("/");
  return separator <= 0
    ? normalized.slice(0, Math.max(separator, 0))
    : normalized.slice(0, separator);
}
