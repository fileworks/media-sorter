/**
 * One row model for the whole Review surface.
 *
 * Review used to be four tabs over three different data sources, which is why a
 * summary tile could read "0 duplicates found" beside four duplicate groups.
 * Everything here derives from the one `PreviewResult` the dry run produced,
 * plus the duplicate stacks — so every count on the screen is the same
 * arithmetic over the same rows, and two numbers cannot disagree.
 *
 * **Status is what will happen. Flags are caveats. Reason is why.** A status
 * becomes the destination cell in plain language; a flag is a small badge that
 * says what to do about it; the reason is one sentence saying how the file came
 * to land where it lands. Nothing is two of the three.
 */

import { REVIEW_FOLDER_NAMES } from "@/lib/reviewPlan";
import {
  decisionState,
  isOutstandingState,
  isProposedState,
  usableDecisions,
  type DecisionSet,
  type DuplicateDecision,
  type DuplicateDecisionState,
  type KeeperProposal,
} from "@/lib/duplicateDecisions";
import { unitWarningsAt } from "@/lib/mediaUnitLabels";
import type { DuplicateGroup } from "@/lib/reviewWorkbench";
import type { OutcomeProvenance, PreviewItem, PreviewResult } from "@/types/api";
import type { ReviewedPlacement } from "@/services/api";

export type RowStatus =
  "organize" | "keep_in_place" | "duplicate" | "junk" | "already_there" | "baseline" | "unreadable";

export type RowFlag = "name_clash" | "duplicate_pending" | "unit_member";
export type SetAsideCategory = "copy" | "junk" | "undated" | "corrupted";

/**
 * Why this file lands where it lands, as a message key and its parameters.
 *
 * A key rather than a sentence: the rows are derived in a pure module that has
 * no locale, and forty thousand pre-translated strings would have to be rebuilt
 * every time the language changes. Derived in the same pass as `status` and
 * `flags`, so it costs no request — which is the property that lets the list
 * show a reason on every row at all.
 */
export interface RowReason {
  key: string;
  params?: Record<string, string | number>;
}

export interface RowStack {
  id: string;
  kind: "exact" | "similar" | "burst";
  memberId: string;
  size: number;
  isKeeper: boolean;
  /** The file kept instead of this one, for a non-keeper. */
  keptInstead: string | null;
  hasBaseline: boolean;
  /**
   * Which detection found this set.
   *
   * There are two, and they are independent: the dry run matches each file
   * against the run's registry, and the catalog answers a separate query. A set
   * only the run found is still a set — but it is worth being able to say so
   * rather than inferring it, because the two carry different member identity
   * and only one of them survives into the next run.
   */
  origin: "catalog" | "plan";
  /** The one vocabulary every duplicate surface uses. */
  decisionState: DuplicateDecisionState;
  /** How a binding decision was made; null for an outstanding set. */
  decisionKind: DuplicateDecision["kind"] | null;
  /** The candidate a rule ranked without binding. */
  isProposedKeeper: boolean;
  proposalPolicy: import("@/services/api").KeeperPolicyId | null;
  proposalRationale?: import("@/lib/duplicateDecisions").KeeperRationale | null;
  protected?: boolean;
  /** Another member needs no transfer and cannot be set aside for this one. */
  cannotKeep?: boolean;
  /** Group similarity as a percentage; exact matches are always 100. */
  similarity?: number | null;
}

export interface ReviewRow {
  source: string;
  name: string;
  folder: string;
  destination: string | null;
  destinationPending?: boolean;
  /** This member's own path before a duplicate decision makes it follow a keeper. */
  wouldBeDestination: string | null;
  status: RowStatus;
  /** For `already_there`: where the identical file is, when the plan says so. */
  coveredBy?: "reference" | "destination" | null;
  coveredPath?: string | null;
  flags: RowFlag[];
  sizeBytes: number | null;
  date: string | null;
  dateSource: string;
  category: string | null;
  tags: string[];
  /** Content tags proposed for this file; null when tagging was off for it. */
  aiTags: string[] | null;
  unitId: string | null;
  unitPrimary: boolean | null;
  companionCount: number;
  companions?: PreviewItem["companions"];
  unitWarnings?: string[];
  protected?: boolean;
  /** The plan's own explanation; carried into Detail without a row-level request. */
  provenance: OutcomeProvenance | null;
  stack: RowStack | null;
  /**
   * Every set this file is in; `stack` is the one it is listed under.
   *
   * An exact and a similar set can share a file, and each is its own question.
   */
  memberships?: RowStack[];
  /** One sentence saying why this file lands where it lands. */
  reason: RowReason;
  /** True when no date could be extracted — drives the "No date" chip. */
  undated: boolean;
  /** The date is real but implausible; the file still sorts. */
  suspiciousDate: boolean;
  futureDate: boolean;
  /** Why it is set aside at this location; null when the run writes it normally. */
  setAsideCategory: SetAsideCategory | null;
}

export const REVIEW_FOLDERS = REVIEW_FOLDER_NAMES;

type DecisionInput = ReadonlyMap<string, DuplicateDecision | string>;

/** Accept the former keeper-id map while dependent specs migrate in order. */
function normalizeDecisions(input: DecisionInput): Map<string, DuplicateDecision> {
  return new Map(
    [...input].map(([setId, decision]) => [
      setId,
      typeof decision === "string" ? { kind: "keeper", memberId: decision } : decision,
    ]),
  );
}

/** Every set a row belongs to, including rows built with only a primary one. */
export function rowMemberships(row: ReviewRow): readonly RowStack[] {
  return row.memberships ?? (row.stack === null ? [] : [row.stack]);
}

/** The set two rows share, whichever of their sets each is listed under. */
export function sharedSetId(left: ReviewRow, right: ReviewRow): string | null {
  const ids = new Set(rowMemberships(right).map((stack) => stack.id));
  if (left.stack !== null && ids.has(left.stack.id)) return left.stack.id;
  return rowMemberships(left).find((stack) => ids.has(stack.id))?.id ?? null;
}

/**
 * Whether the frozen plan holds an action for this file.
 *
 * Mirrors `build_frozen_sort_plan`: without a destination, or with one of these
 * statuses, the file stays exactly where it is whatever Review decides.
 */
export function hasPlannedAction(item: PreviewItem): boolean {
  return (
    item.destination !== null &&
    item.status !== "duplicate_unknown" &&
    item.status !== "keep_in_place" &&
    item.status !== "review_only"
  );
}

/** The review folder a path lies in, or null for a sorted file. */
function reviewFolderOf(path: string): SetAsideCategory | null {
  if (/(^|[/\\])_junk([/\\]|$)/.test(path)) return "junk";
  if (/(^|[/\\])_undated([/\\]|$)/.test(path)) return "undated";
  if (/(^|[/\\])_corrupted([/\\]|$)/.test(path)) return "corrupted";
  return null;
}

/** What the reviewed plan does with a file, also with a copy that is now the one kept. */
function placedStatus(item: PreviewItem, placement: ReviewedPlacement): PreviewItem["status"] {
  if (placement.keeper) return "duplicate";
  if (item.status !== "duplicate") return item.status;
  const folder =
    placement.disposition === "quarantine" ? reviewFolderOf(placement.destination) : null;
  if (folder === "junk") return "junk";
  if (folder === "corrupted") return "failed";
  if (folder === "undated") return item.extracted_date === null ? "unknown_date" : "future_date";
  return "sort";
}

/** The preview's files with the destinations the reviewed plan gives them. */
export function placedItems(
  items: readonly PreviewItem[],
  placements: readonly ReviewedPlacement[],
): PreviewItem[] {
  const placementBySource = new Map(placements.map((placement) => [placement.source, placement]));
  return items.map((item) => {
    if (!hasPlannedAction(item)) return item;
    const placement = placementBySource.get(item.source);
    const companions = item.companions?.map((companion) =>
      companion.status === "left_in_place"
        ? companion
        : {
            ...companion,
            destination: placementBySource.get(companion.source)?.destination ?? null,
          },
    );
    return {
      ...item,
      companions,
      destination: placement?.destination ?? null,
      duplicate_of: placement?.keeper ?? null,
      status: placement ? placedStatus(item, placement) : "keep_in_place",
    };
  });
}

/**
 * The members a run can keep, or undefined when it can keep any of them.
 *
 * A file without a planned action stays where it is, so it cannot be set aside
 * for another one; the backend refuses such a decision. While a set holds one,
 * only a file that stays can be kept, or the whole set as "not duplicates".
 */
function keepableOnly(
  paths: readonly string[],
  planned: ReadonlyMap<string, boolean>,
): string[] | undefined {
  const staying = paths.filter((path) => planned.get(path) === false);
  return staying.length === 0 || staying.length === paths.length ? undefined : staying;
}

// ── Building ─────────────────────────────────────────────────────────────────

function basename(path: string): string {
  return (
    path
      .replace(/[\\/]+$/, "")
      .split(/[\\/]/)
      .pop() ?? path
  );
}

function dirname(path: string): string {
  const parts = path.replace(/[\\/]+$/, "").split(/[\\/]/);
  parts.pop();
  return parts.join("/");
}

function statusOf(item: PreviewItem): RowStatus {
  switch (item.status) {
    case "junk":
      return "junk";
    case "duplicate":
      return "duplicate";
    case "already_in_destination":
      return "already_there";
    case "failed":
      return "unreadable";
    // `keep_in_place` is the deduplicate-only run mode, where a file that is
    // neither duplicate nor junk does not move at all. `duplicate_unknown` was
    // not compared to the end: the run leaves the file until it is.
    case "review_only":
    case "keep_in_place":
    case "duplicate_unknown":
      return "keep_in_place";
    default:
      return "organize";
  }
}

function flagsOf(item: PreviewItem, provenance: PreviewItem["provenance"] | null): RowFlag[] {
  const flags: RowFlag[] = [];
  // The planned paths already carry the suffix, so only the plan's own record
  // still says that two files wanted one name.
  if (provenance?.path?.some((step) => step.decision === "collision")) flags.push("name_clash");
  if (item.duplicate_evaluation === "unknown") flags.push("duplicate_pending");
  if ((item.companions?.length ?? 0) > 0 || item.unit_primary === false) {
    flags.push("unit_member");
  }
  return flags;
}

/**
 * The date sources the backend reports, each with a sentence of its own.
 *
 * Anything outside this list is described generically rather than shown raw:
 * "metadata_source: video_metadata" is a field name, not a reason.
 */
const DATE_SOURCES = new Set([
  "exif",
  "video_metadata",
  "filesystem",
  "filename",
  "sidecar",
  "none",
]);

/**
 * Why this file lands where it lands, in one sentence.
 *
 * Ordered by what overrides what: a baseline is never touched; a set membership
 * explains both the copy that stays and the copies that do not. Only when none
 * of those apply is the question "which date decided the folder?".
 */
function reasonOf(item: PreviewItem, stack: RowStack | null): RowReason {
  if (stack?.hasBaseline === true && stack.isKeeper) return { key: "review.reason.baseline" };
  if (stack?.decisionKind === "keep_all") return { key: "review.reason.notDuplicates" };

  switch (item.status) {
    case "failed":
      return {
        key:
          item.destination === null
            ? "review.reason.unreadable"
            : "review.reason.unreadableSetAside",
      };
    case "junk":
      return item.quarantine_reason
        ? { key: "review.reason.junkBecause", params: { rule: item.quarantine_reason } }
        : { key: "review.reason.junk" };
    case "already_in_destination":
      if (item.duplicate_type === "derived") return { key: "review.reason.versionThere" };
      return {
        key:
          item.covered_by === "reference"
            ? "review.reason.inReference"
            : "review.reason.alreadyThere",
      };
    case "duplicate_unknown":
      return { key: "review.reason.duplicatePending" };
    default:
      break;
  }

  if (stack !== null) {
    // A baseline decides its own set: the reference always wins, and there is
    // nothing for a person to choose.
    if (isOutstandingState(stack.decisionState) && !stack.hasBaseline) {
      return isProposedState(stack.decisionState)
        ? { key: "review.reason.duplicateProposed", params: { count: stack.size } }
        : { key: "review.reason.duplicateUndecided", params: { count: stack.size } };
    }
    if (!stack.isKeeper) {
      return stack.keptInstead === null
        ? { key: "review.reason.duplicatePlain" }
        : { key: "review.reason.duplicateCopy", params: { kept: basename(stack.keptInstead) } };
    }
    if (item.status === "keep_in_place" || item.status === "review_only") {
      return { key: "review.reason.keepInPlace" };
    }
    return { key: "review.reason.duplicateKeeper", params: { count: stack.size } };
  }

  if (item.status === "duplicate") return { key: "review.reason.duplicatePlain" };
  if (item.status === "keep_in_place" || item.status === "review_only") {
    return { key: "review.reason.keepInPlace" };
  }
  const recordedDate = item.provenance?.date.resolved_date ?? item.extracted_date;
  if (item.status === "unknown_date" || recordedDate === null) {
    return { key: "review.reason.noDate" };
  }
  if (item.status === "suspicious_date") return { key: "review.reason.suspiciousDate" };
  if (item.status === "future_date") return { key: "review.reason.futureDate" };

  const recordedSource = item.provenance?.date.winning_source ?? item.metadata_source;
  const source = DATE_SOURCES.has(recordedSource) ? recordedSource : "other";
  return { key: `review.reason.date.${source}`, params: { date: recordedDate } };
}

function setAsideCategoryOf(item: PreviewItem, stack: RowStack | null): SetAsideCategory | null {
  if (stack !== null && isOutstandingState(stack.decisionState) && !stack.hasBaseline) return null;
  if (stack?.decisionKind === "keep_all" || stack?.isKeeper) {
    return reviewFolderOf(item.would_be_destination ?? item.destination ?? "");
  }
  if (stack !== null && !stack.isKeeper) return "copy";
  if (item.status === "duplicate") return "copy";
  if (item.status === "junk") return "junk";
  if (
    item.status === "unknown_date" ||
    item.status === "suspicious_date" ||
    item.status === "future_date"
  )
    return "undated";
  if (item.status === "failed") return "corrupted";
  return null;
}

/** A set the plan found, reduced to what the tally and the stacks both need. */
export interface PlanDuplicateSet {
  id: string;
  kind: "exact" | "similar";
  /** The kept copy first, when the run holds it, then the copies of it. */
  memberPaths: string[];
  /** The only members that can be kept, when that is not all of them. */
  keepable?: readonly string[];
}

/**
 * Catalog groups reduced to members the current dry run can actually act on.
 *
 * The catalog covers the whole application-data library, while Review covers
 * one preview. A catalog group may therefore contain one current file and one
 * file from an earlier run. That relationship belongs in the separate
 * "outside this run" disclosure, but it is not a choice between two files on
 * this screen. Keeping those singleton fragments used to create impossible
 * "1 copy" cards that blocked Execute forever.
 *
 * Return full `DuplicateGroup` values so proposals, comparisons, rows, and the
 * live-decision reconciliation all consume the same scoped membership.
 *
 * Two more things are not a choice here. A file whose duplicate check could not
 * finish stays in place whatever is decided, so it is not offered as a member.
 * And a set in which no member has a planned action has nothing to decide: a
 * second run over an organized library is full of them, and asking about them
 * blocked Execute behind questions the backend has no action to answer with.
 */
export function catalogGroupsForRun(
  items: readonly PreviewItem[],
  groups: readonly DuplicateGroup[],
): DuplicateGroup[] {
  const present = new Map(
    items
      .filter((item) => item.status !== "duplicate_unknown")
      .map((item) => [item.source, hasPlannedAction(item)] as const),
  );
  const scoped: DuplicateGroup[] = [];
  for (const group of groups) {
    const listed = new Set<string>();
    const members = group.members.filter((member) => {
      if (!present.has(member.observed_path) || listed.has(member.observed_path)) return false;
      listed.add(member.observed_path);
      return true;
    });
    if (members.length < 2) continue;
    if (!members.some((member) => present.get(member.observed_path))) continue;
    const staying = keepableOnly(
      members.map((member) => member.observed_path),
      present,
    );
    const choices = staying
      ? members.filter((member) => staying.includes(member.observed_path))
      : members;
    const anchor = choices.some((member) => member.member_id === group.anchor_member_id)
      ? group.anchor_member_id
      : (choices[0]?.member_id ?? null);
    scoped.push({
      ...group,
      members,
      member_count: members.length,
      total_bytes: members.reduce((total, member) => total + member.facts.size_bytes, 0),
      anchor_member_id: anchor,
      keepable_member_ids: staying && choices.map((member) => member.member_id),
    });
  }
  return scoped;
}

/** `perceptual` is what the plan calls what the catalog calls `similar`. */
/**
 * Whether a plan-derived set was matched by look rather than by content.
 *
 * Takes the set of perceptually matched sources rather than the whole item
 * list: asked once per set against every item, this was the second half of a
 * sets × items scan that ran on every keeper decision.
 */
function planKind(perceptual: ReadonlySet<string>, members: readonly string[]) {
  return members.some((source) => perceptual.has(source))
    ? ("similar" as const)
    : ("exact" as const);
}

/**
 * The duplicate sets the dry run found, rebuilt from the plan alone.
 *
 * The two detections are independent. `PreviewService._preview_file` matches
 * each file against the run's `DuplicateRegistry` and, on a hit, marks it
 * `duplicate` and places it beside its keeper under `_copies/`.
 * The catalog behind `GET /api/review/groups` is a separate query, and it was
 * the only thing that ever produced a `RowStack`. So a file the run was setting
 * aside as a copy, with no catalog group covering it, reached the screen with no
 * stack: counted in no set, offered in no queue, and decidable by nothing.
 *
 * Everything needed to rebuild the set is already on the item — `duplicate_of`
 * names the copy that was kept. A set needs two members the run acts on, exactly
 * as a catalog set does: one file alone has nothing to be a duplicate of.
 *
 * Pure and derived from `items` only, so it can be computed before the catalog
 * answers without making the two derivations circular.
 */
export function planDuplicateSets(items: readonly PreviewItem[]): PlanDuplicateSet[] {
  const copiesByKeeper = new Map<string, string[]>();
  for (const item of items) {
    if (item.status !== "duplicate") continue;
    const keeper = item.duplicate_of;
    if (!keeper) continue;
    const copies = copiesByKeeper.get(keeper);
    if (copies) copies.push(item.source);
    else copiesByKeeper.set(keeper, [item.source]);
  }

  const present = new Map(items.map((item) => [item.source, hasPlannedAction(item)]));
  const perceptual = new Set(
    items.filter((item) => item.duplicate_type === "perceptual").map((item) => item.source),
  );
  const sets: PlanDuplicateSet[] = [];
  for (const [keeper, copies] of copiesByKeeper) {
    // The kept copy belongs to its own set, but only when the run holds it too:
    // a partner outside this run is not something the user can choose between.
    const memberPaths = present.has(keeper) ? [keeper, ...copies] : copies;
    if (memberPaths.length < 2) continue;
    // Nothing in the set would be transferred, so there is nothing to decide.
    if (!memberPaths.some((path) => present.get(path))) continue;
    sets.push({
      id: `plan:${keeper}`,
      kind: planKind(perceptual, memberPaths),
      memberPaths,
      keepable: keepableOnly(memberPaths, present),
    });
  }
  return sets;
}

/**
 * The plan-found sets the catalog does not already hold.
 *
 * The catalog wins when one of its sets covers every member — it is the durable
 * identity, and it is what a decision made here has to survive as. A set it holds
 * only in part stays whole: dropping the shared files left a set without its own
 * keeper, and choosing among the rest kept a copy nobody had compared with it.
 *
 * A protected reference is the exception. It answers for the files it shares a
 * catalog set with, so only the remaining members are still a question.
 */
function uncoveredPlanSets(
  items: readonly PreviewItem[],
  groups: readonly DuplicateGroup[],
): PlanDuplicateSet[] {
  const groupsBySource = new Map<string, Set<DuplicateGroup>>();
  const protectedSources = new Set<string>();
  for (const group of groups) {
    for (const member of group.members) {
      const known = groupsBySource.get(member.observed_path);
      if (known) known.add(group);
      else groupsBySource.set(member.observed_path, new Set([group]));
      if (member.role === "reference") protectedSources.add(member.observed_path);
    }
  }
  const sets: PlanDuplicateSet[] = [];
  for (const set of planDuplicateSets(items)) {
    if (set.memberPaths.some((path) => protectedSources.has(path))) {
      const memberPaths = set.memberPaths.filter((path) => !groupsBySource.has(path));
      const keepable = set.keepable?.filter((path) => memberPaths.includes(path));
      if (memberPaths.length >= 2) {
        sets.push({ ...set, memberPaths, keepable: keepable?.length ? keepable : undefined });
      }
      continue;
    }
    const covering = [...(groupsBySource.get(set.memberPaths[0]) ?? [])];
    const covered = covering.some((group) =>
      set.memberPaths.every((path) => groupsBySource.get(path)?.has(group) === true),
    );
    if (!covered) sets.push(set);
  }
  return sets;
}

/** Plan-found sets as one stack per member. */
function planStacks(
  items: readonly PreviewItem[],
  planSets: readonly PlanDuplicateSet[],
  decisions: ReadonlyMap<string, DuplicateDecision>,
  recommendations: ReadonlyMap<string, KeeperProposal>,
): [string, RowStack][] {
  const stacks: [string, RowStack][] = [];
  // One pass for the measured similarities, not one pass per set: this used to
  // filter every item for every set — with a linear membership test inside the
  // filter — so a run whose duplicates the dry run found itself cost sets ×
  // items × members on every keeper decision.
  const similarityBySource = new Map<string, number>();
  for (const item of items) {
    if (item.duplicate_similarity != null) {
      similarityBySource.set(item.source, item.duplicate_similarity);
    }
  }
  for (const set of planSets) {
    const members = set.memberPaths;
    // The plan's own keeper is the file the others are copies of, which is the
    // first member. An override replaces it; a stale one falls back rather than
    // leaving the set with no keeper at all.
    const decision = decisions.get(set.id);
    const chosen = decision?.kind === "keeper" ? decision.memberId : undefined;
    const keeper = chosen !== undefined && members.includes(chosen) ? chosen : members[0];
    // The recommendation is carried whether or not the set is still open, so
    // a decided set can still say which copy the rule had ranked first. The
    // *state* is not affected: `decisionState` reads `decisions` first.
    const proposal = recommendations.get(set.id);
    const state = decisionState(set.id, decisions, recommendations);
    const measuredSimilarity = members
      .map((source) => similarityBySource.get(source))
      .filter((value): value is number => value !== undefined);
    const similarity =
      set.kind === "exact"
        ? 100
        : measuredSimilarity.length > 0
          ? Math.round(Math.min(...measuredSimilarity))
          : null;
    for (const source of members) {
      const isKeeper = source === keeper;
      stacks.push([
        source,
        {
          id: set.id,
          kind: set.kind,
          memberId: source,
          size: members.length,
          isKeeper,
          keptInstead: isKeeper ? null : keeper,
          hasBaseline: false,
          decisionState: state,
          decisionKind: decision?.kind ?? null,
          isProposedKeeper: proposal?.memberId === source,
          proposalPolicy: proposal?.policy ?? null,
          proposalRationale: proposal?.rationale ?? null,
          protected: false,
          cannotKeep: set.keepable !== undefined && !set.keepable.includes(source),
          origin: "plan",
          similarity,
        },
      ]);
    }
  }
  return stacks;
}

const KIND_STRENGTH: Record<RowStack["kind"], number> = { exact: 0, similar: 1, burst: 2 };

/** Lower comes first: open questions, then the answer that decides this file. */
function membershipRank(stack: RowStack): number {
  if (stack.hasBaseline) return 3;
  if (isOutstandingState(stack.decisionState)) return 0;
  return stack.decisionKind === "keeper" && !stack.isKeeper ? 1 : 2;
}

/**
 * Which of its sets a file is listed under, most relevant first.
 *
 * An open set holds the file back, so it wins. Among answered sets the one that
 * sets the file aside explains its outcome. Ties go to the stronger evidence.
 */
function byRelevance(left: RowStack, right: RowStack): number {
  return (
    membershipRank(left) - membershipRank(right) ||
    KIND_STRENGTH[left.kind] - KIND_STRENGTH[right.kind]
  );
}

/** The weakest measured member match is the honest similarity for the set. */
function catalogSimilarity(group: DuplicateGroup): number | null {
  if (group.kind === "exact") return 100;
  if (group.kind !== "similar") return null;

  const measured = group.members.flatMap((member) => {
    const distance = member.evidence.distance;
    const bits = (member.evidence.signature?.length ?? 0) * 4;
    if (distance === null || bits === 0) return [];
    return [Math.max(0, Math.min(100, Math.round((1 - distance / bits) * 100)))];
  });
  return measured.length > 0 ? Math.min(...measured) : null;
}

/**
 * Rows for every item in the plan, with stack membership folded in.
 *
 * Everything comes from `result.items` plus the stacks already fetched for the
 * screen — there is no per-row network call, because a list of 40,000 files
 * cannot afford one.
 */
export function toReviewRows(
  result: PreviewResult,
  stacks: DuplicateGroup[] = [],
  decisionInput: DecisionInput = new Map(),
  recommendations: ReadonlyMap<string, KeeperProposal> = new Map(),
  /** Undefined until the server has placed the reviewed files. */
  placements?: readonly ReviewedPlacement[],
): ReviewRow[] {
  const placementBySource = new Map(placements?.map((placement) => [placement.source, placement]));
  const groups = catalogGroupsForRun(result.items, stacks);
  const planSets = uncoveredPlanSets(result.items, groups);
  const decisionSets = new Map<string, DecisionSet>();
  for (const group of groups) {
    // A reference root is comparison-only and is always authoritative. Ignore
    // stale or forged client decisions for such a set before deriving any row
    // state, so every surface sees the same protected keeper.
    if (group.members.some((member) => member.role === "reference")) continue;
    decisionSets.set(group.group_id, {
      id: group.group_id,
      members: new Map(group.members.map((member) => [member.member_id, member.observed_path])),
      keepable: group.keepable_member_ids,
    });
  }
  for (const set of planSets) {
    decisionSets.set(set.id, {
      id: set.id,
      members: new Map(set.memberPaths.map((path) => [path, path])),
      keepable: set.keepable,
    });
  }
  const decisions = usableDecisions(normalizeDecisions(decisionInput), decisionSets);

  const stacksBySource = new Map<string, RowStack[]>();
  const addStack = (source: string, stack: RowStack) => {
    const known = stacksBySource.get(source);
    if (known) known.push(stack);
    else stacksBySource.set(source, [stack]);
  };
  for (const group of groups) {
    const reference = group.members.find((member) => member.role === "reference");
    const hasBaseline = reference !== undefined;
    // The override the user made on this screen, else the group's own anchor.
    // Previously this read a `plans` map that nothing ever populated, so the
    // anchor always won and every keeper decision repainted nothing.
    const decision = decisions.get(group.group_id);
    const requestedKeeperId =
      decision?.kind === "keeper" ? decision.memberId : group.anchor_member_id;
    const keeper =
      reference ??
      group.members.find((member) => member.member_id === requestedKeeperId) ??
      group.members[0];
    const keeperId = keeper?.member_id ?? null;
    const proposal = hasBaseline ? undefined : recommendations.get(group.group_id);
    const state = hasBaseline
      ? "decided"
      : decisionState(group.group_id, decisions, recommendations);
    const similarity = catalogSimilarity(group);
    for (const member of group.members) {
      const isKeeper = member.member_id === keeperId;
      addStack(member.observed_path, {
        id: group.group_id,
        kind: group.kind,
        memberId: member.member_id,
        size: group.member_count,
        isKeeper,
        keptInstead: isKeeper ? null : (keeper?.observed_path ?? null),
        hasBaseline,
        decisionState: state,
        decisionKind: decision?.kind ?? null,
        isProposedKeeper: proposal?.memberId === member.member_id,
        proposalPolicy: proposal?.policy ?? null,
        proposalRationale: proposal?.rationale ?? null,
        protected: member.role === "reference",
        cannotKeep:
          !hasBaseline &&
          group.keepable_member_ids !== undefined &&
          !group.keepable_member_ids.includes(member.member_id),
        origin: "catalog",
        similarity,
      });
    }
  }

  // Everything the run is setting aside that the catalog does not account for.
  // Without this the plan and the screen disagreed: files went under `_copies/`
  // while the summary said the run held no duplicate sets at all.
  for (const [source, stack] of planStacks(result.items, planSets, decisions, recommendations)) {
    addStack(source, stack);
  }
  for (const memberships of stacksBySource.values()) memberships.sort(byRelevance);

  return result.items.map((item): ReviewRow => {
    const memberships = stacksBySource.get(item.source) ?? [];
    const stack = memberships[0] ?? null;
    const baseline = stack?.hasBaseline === true && stack.isKeeper;
    const distinct = stack?.decisionKind === "keep_all";
    const reviewed =
      !baseline &&
      hasPlannedAction(item) &&
      memberships.some((entry) => entry.hasBaseline || entry.decisionKind !== null);
    const placement = reviewed ? placementBySource.get(item.source) : undefined;
    const destination = reviewed ? (placement?.destination ?? null) : item.destination;
    const provenance = reviewed ? (placement?.provenance ?? null) : (item.provenance ?? null);
    // Placed, and nothing to do: "only find duplicates" leaves a kept file alone.
    const staysPut = reviewed && placements !== undefined && placement === undefined;
    const base = distinct && item.status === "duplicate" ? "organize" : statusOf(item);
    const ownPlace = placement && !placement.keeper ? placedStatus(item, placement) : null;
    const reasonItem = placement?.keeper
      ? { ...item, status: "duplicate" as const }
      : placement?.disposition === "sort"
        ? { ...item, status: "sort" as const, provenance: placement.provenance ?? undefined }
        : ownPlace !== null
          ? { ...item, status: ownPlace }
          : staysPut
            ? { ...item, status: "keep_in_place" as const }
            : item;
    return {
      source: item.source,
      name: basename(item.source),
      folder: dirname(item.source),
      destination,
      destinationPending: reviewed && placements === undefined,
      wouldBeDestination: item.would_be_destination ?? null,
      status: baseline
        ? "baseline"
        : placement?.keeper
          ? "duplicate"
          : placement?.disposition === "sort"
            ? "organize"
            : ownPlace !== null
              ? statusOf({ ...item, status: ownPlace })
              : staysPut
                ? "keep_in_place"
                : reviewed && !distinct && !stack?.isKeeper
                  ? "duplicate"
                  : base,
      coveredBy: item.covered_by ?? null,
      coveredPath: item.status === "already_in_destination" ? (item.duplicate_of ?? null) : null,
      flags: flagsOf(item, provenance),
      sizeBytes: item.file_size ?? null,
      date: item.extracted_date,
      dateSource: item.metadata_source,
      category: item.category ?? null,
      tags: item.tags ?? [],
      aiTags: item.ai_tags ?? null,
      unitId: item.unit_id ?? null,
      unitPrimary: item.unit_primary ?? null,
      companionCount: item.companions?.length ?? 0,
      companions: (item.companions ?? []).map((companion) => {
        const resolved = placementBySource.get(companion.source);
        return reviewed && companion.status !== "left_in_place"
          ? { ...companion, destination: resolved?.destination ?? null }
          : companion;
      }),
      unitWarnings: unitWarningsAt(item, destination),
      protected: stack?.protected ?? false,
      provenance,
      stack,
      memberships,
      reason: reasonOf(reasonItem, stack),
      undated: item.status === "unknown_date" || item.extracted_date === null,
      suspiciousDate: item.status === "suspicious_date",
      futureDate: item.status === "future_date",
      setAsideCategory: setAsideCategoryOf(item, stack),
    };
  });
}

// ── Decisions on the wire ────────────────────────────────────────────────────

/**
 * The keeper decisions this run carries, in the shape `sorting/start` accepts.
 *
 * Paths, not member ids: a set the dry run found for itself has no catalog
 * member records, and the run addresses files by path either way.
 *
 * Each file appears in exactly one entry. Decisions on overlapping sets are
 * folded together first: "A over B" and "C over A" is one instruction, keep C and
 * set A and B aside, and sending it as two would make the outcome depend on the
 * order they are applied in. A set without its complete membership or its chosen
 * keeper is never sent; `toReviewRows` already reports such a set as undecided.
 */
export function reviewedSetsFrom(
  rows: readonly ReviewRow[],
  decisionInput: DecisionInput,
): { keep: string; demote: string[]; keep_all?: boolean }[] {
  const decisions = normalizeDecisions(decisionInput);
  const bySet = new Map<string, { stack: RowStack; source: string }[]>();
  for (const row of rows) {
    for (const stack of rowMemberships(row)) {
      if (stack.hasBaseline || isOutstandingState(stack.decisionState)) continue;
      if (!decisions.has(stack.id)) continue;
      const members = bySet.get(stack.id);
      if (members) members.push({ stack, source: row.source });
      else bySet.set(stack.id, [{ stack, source: row.source }]);
    }
  }

  const sets: { keeper: string | null; kind: RowStack["kind"]; sources: string[] }[] = [];
  for (const [setId, members] of bySet) {
    if (members.length !== members[0].stack.size) continue;
    const keepAll = decisions.get(setId)?.kind === "keep_all";
    const keeper = members.find((member) => member.stack.isKeeper)?.source ?? null;
    if (!keepAll && keeper === null) continue;
    sets.push({
      keeper: keepAll ? null : keeper,
      kind: members[0].stack.kind,
      sources: members.map((member) => member.source),
    });
  }

  // The copy each file is set aside for. Two sets may both set it aside; it can
  // only be filed under one keeper, and content identity is the better reason.
  const follows = new Map<string, { keeper: string; kind: RowStack["kind"] }>();
  for (const { keeper, kind, sources } of sets) {
    if (keeper === null) continue;
    for (const source of sources) {
      const known = follows.get(source);
      if (source === keeper || (known && KIND_STRENGTH[known.kind] <= KIND_STRENGTH[kind]))
        continue;
      follows.set(source, { keeper, kind });
    }
  }
  const keptFor = (source: string): string => {
    let current = source;
    for (let next = follows.get(current); next; next = follows.get(current)) current = next.keeper;
    return current;
  };
  const copiesOf = new Map<string, string[]>();
  for (const { source } of rows) {
    if (!follows.has(source)) continue;
    const kept = keptFor(source);
    const copies = copiesOf.get(kept);
    if (copies) copies.push(source);
    else copiesOf.set(kept, [source]);
  }

  const reviewed: { keep: string; demote: string[]; keep_all?: boolean }[] = [];
  const sent = new Set<string>();
  for (const { keeper, sources } of sets) {
    const kept = keeper === null ? null : keptFor(keeper);
    if (kept !== null && copiesOf.has(kept)) {
      if (!sent.has(kept)) reviewed.push({ keep: kept, demote: copiesOf.get(kept)! });
      sent.add(kept);
      continue;
    }
    // Kept in its own right: a "not duplicates" member, or a keeper whose only
    // copies are filed under a byte-identical one.
    const independent = (kept === null ? sources : [kept]).filter(
      (source) => !follows.has(source) && !copiesOf.has(source) && !sent.has(source),
    );
    if (independent.length === 0) continue;
    for (const source of independent) sent.add(source);
    reviewed.push({ keep: independent[0], demote: independent.slice(1), keep_all: true });
  }
  return reviewed;
}

// ── Destinations ─────────────────────────────────────────────────────────────

/**
 * The folder segments a destination sits in, without the file name.
 *
 * The tree and the pane that answers a click on it derive from this one
 * function. They used not to: the tree split the path into segments while the
 * filter ran `includes()` over the whole string, so selecting `sorted/2019`
 * listed `sorted/2019-backup` as well and the node's count no longer described
 * the list beside it.
 */
export function destinationSegments(destination: string, root = ""): string[] {
  const normalize = (path: string) => path.replace(/\\/g, "/").replace(/\/+$/, "");
  const full = normalize(destination);
  const prefix = normalize(root);
  // Without the root stripped these are the machine's directory layout —
  // `Users / me / Pictures / sorted / 2019` — instead of the library the user is
  // about to get. It also put a real path segment where the review folder
  // should be, so `_duplicates/` was never recognised as one and every file
  // bound for it was counted as organized. A path outside the root is left
  // whole: that is a genuine anomaly and hiding it would be worse.
  const relative =
    prefix !== "" && (full === prefix || full.startsWith(`${prefix}/`))
      ? full.slice(prefix.length)
      : full;
  return relative.split("/").filter(Boolean).slice(0, -1);
}

/**
 * A destination as the review surface prints it: relative to the library root.
 *
 * Rows quote where a file lands, and the absolute path is the least useful form
 * of that — it is mostly the same machine-specific prefix repeated down the
 * column, which pushes the part that actually differs off the end of the cell.
 * A path outside the root is returned whole, for the same reason
 * `destinationSegments` keeps it: that is an anomaly worth seeing.
 */
export function relativeDestination(destination: string, root = ""): string {
  const normalize = (path: string) => path.replace(/\\/g, "/").replace(/\/+$/, "");
  const full = normalize(destination);
  const prefix = normalize(root);
  if (prefix === "" || !(full === prefix || full.startsWith(`${prefix}/`))) return full;
  return full.slice(prefix.length).replace(/^\/+/, "");
}

/**
 * The folder a file sits in, named the way a person would name it.
 *
 * Rows quote the containing folder to tell two copies apart, and the absolute
 * path is a poor way to do that: the segments that differ are at the end, so a
 * cell that truncates shows the identical prefix and hides the answer. Callers
 * keep the full path on the element's `title` for the case where the leaf is
 * genuinely ambiguous.
 */
export function folderLeaf(folder: string): string {
  const normalized = folder.replace(/\\/g, "/").replace(/\/+$/, "");
  const separator = normalized.lastIndexOf("/");
  return separator === -1 ? normalized : normalized.slice(separator + 1);
}

/**
 * The last few segments of a source folder — enough to recognise it.
 *
 * Between byte-identical copies the folder is usually the *only* thing that
 * differs, so it has to be readable rather than merely present. A leaf alone
 * loses the two "2019" folders apart; the whole absolute path truncates from
 * the wrong end and hides exactly the segments that distinguish them.
 */
export function folderTail(folder: string, segments = 2): string {
  const normalized = folder.replace(/\\/g, "/").replace(/\/+$/, "");
  const parts = normalized.split("/").filter(Boolean);
  if (parts.length <= segments) return normalized;
  return `…/${parts.slice(-segments).join("/")}`;
}

// ── Selection ────────────────────────────────────────────────────────────────

export interface SelectionActions {
  canKeepOnlyThis: boolean;
  canCompare: boolean;
  /** Why each disabled action does not apply, keyed by action. */
  reasons: Partial<Record<"keepOnlyThis" | "compare", SelectionReason>>;
}

export type SelectionReason =
  "notInSet" | "selectOne" | "baselineProtected" | "cannotKeep" | "selectTwo";

/**
 * What the selection bar may offer, and why not when it may not.
 *
 * Every disabled control carries a reason: a button that is grey for unstated
 * reasons is a button people click twice and then distrust.
 */
export function selectionActions(selected: ReviewRow[]): SelectionActions {
  const reasons: SelectionActions["reasons"] = {};
  const only = selected.length === 1 ? selected[0] : undefined;
  const canKeepOnlyThis =
    only !== undefined &&
    only.stack !== null &&
    only.stack.hasBaseline !== true &&
    only.stack.cannotKeep !== true;
  const canCompare = selected.length === 2;
  if (!canKeepOnlyThis) {
    reasons.keepOnlyThis =
      only?.stack?.hasBaseline === true
        ? "baselineProtected"
        : only?.stack?.cannotKeep === true
          ? "cannotKeep"
          : selected.length === 1
            ? "notInSet"
            : "selectOne";
  }
  if (!canCompare) {
    reasons.compare = "selectTwo";
  }
  return { canKeepOnlyThis, canCompare, reasons };
}

/**
 * The two rows a comparison is between.
 *
 * Exactly two, always the two chosen. The previous implementation picked an
 * arbitrary partner when a stack held three or more copies, so the screen
 * compared against a file the user had not asked about.
 */
export function comparePair(selected: ReviewRow[]): [ReviewRow, ReviewRow] | null {
  return selected.length === 2 ? [selected[0], selected[1]] : null;
}
