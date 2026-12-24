import { describe, expect, it } from "vitest";

import { browseEntries, duplicateSetEntries, reviewStats } from "@/lib/reviewBrowse";
import {
  withKeepAll,
  withKeeper,
  withKeepers,
  withManyKeptWhole,
  keeperRecommendations,
  type DecisionSet,
  type DuplicateDecision,
} from "@/lib/duplicateDecisions";
import {
  catalogGroupsForRun,
  planDuplicateSets,
  reviewedSetsFrom,
  sharedSetId,
  toReviewRows,
} from "@/lib/reviewRows";
import type { DuplicateGroup } from "@/lib/reviewWorkbench";
import type { PreviewItem, PreviewResult } from "@/types/api";

/**
 * A file can be in an exact and a similar set at once. The catalog produces two
 * shapes: `{A,B}` with `{A,C}` when the similar set is anchored on A, and `{A,B}`
 * with `{A,B,C}` when it is anchored on C.
 */
const A = "/in/a.jpg";
const B = "/in/b.jpg";
const C = "/in/c.jpg";

function item(source: string, overrides: Partial<PreviewItem> = {}): PreviewItem {
  return {
    source,
    destination: `/out/2025/07/${source.split("/").pop()}`,
    extracted_date: "2025-07-04",
    metadata_source: "exif",
    tags: [],
    status: "sort",
    file_size: 10,
    ...overrides,
  };
}

function plan(...items: PreviewItem[]): PreviewResult {
  return { items } as unknown as PreviewResult;
}

function group(
  id: string,
  kind: "exact" | "similar",
  paths: readonly string[],
  reference?: string,
): DuplicateGroup {
  return {
    group_id: id,
    kind,
    member_count: paths.length,
    total_bytes: 10 * paths.length,
    anchor_member_id: `${id}:${paths[0]}`,
    members: paths.map((path) => ({
      member_id: `${id}:${path}`,
      observed_path: path,
      relative_path: path,
      role: path === reference ? "reference" : "input",
      facts: { size_bytes: 10 },
      evidence: { distance: 0, signature: "00000000" },
    })),
  } as unknown as DuplicateGroup;
}

const keep = (id: string, path: string): [string, DuplicateDecision] => [
  id,
  { kind: "keeper", memberId: `${id}:${path}` },
];
const keepAll = (id: string): [string, DuplicateDecision] => [id, { kind: "keep_all" }];

const EXACT = group("exact", "exact", [A, B]);
const SIMILAR = group("similar", "similar", [A, C]);
const WIDE = group("wide", "similar", [C, A, B]);
const ITEMS = plan(
  item(A),
  item(B, { status: "duplicate", duplicate_of: A, duplicate_type: "exact" }),
  item(C),
);

function wire(groups: DuplicateGroup[], ...decisions: [string, DuplicateDecision][]) {
  const chosen = new Map(decisions);
  return reviewedSetsFrom(toReviewRows(ITEMS, groups, chosen), chosen);
}

function setsOf(...groups: DuplicateGroup[]): Map<string, DecisionSet> {
  return new Map(
    groups.map((entry) => [
      entry.group_id,
      {
        id: entry.group_id,
        members: new Map(entry.members.map((m) => [m.member_id, m.observed_path])),
      },
    ]),
  );
}

describe("a file in an exact and a similar set", () => {
  it("never sends the opposite of the decision", () => {
    // The similar set used to claim A, leaving B alone in the exact set; the
    // run was then told to keep B.
    expect(wire([EXACT, SIMILAR], keep("exact", A), keep("similar", A))).toEqual([
      { keep: A, demote: [B, C] },
    ]);
    expect(wire([EXACT, SIMILAR], keep("exact", A))).toEqual([{ keep: A, demote: [B] }]);
  });

  it("asks both questions with every member present", () => {
    const rows = toReviewRows(ITEMS, [EXACT, SIMILAR]);
    const sets = duplicateSetEntries(rows);
    expect(sets.map((set) => [set.id, set.rows.map((row) => row.source)])).toEqual([
      ["exact", [A, B]],
      ["similar", [A, C]],
    ]);
    expect(sets[1].keeper?.stack?.id).toBe("similar");
    expect(sharedSetId(rows[0], rows[2])).toBe("similar");

    const entries = browseEntries(rows);
    const listed = entries.flatMap((e) => (e.kind === "set" ? e.rows : [e.row]));
    expect(listed.map((row) => row.source).sort()).toEqual([A, B, C]);
    expect(reviewStats(rows, entries).outstanding).toBe(2);
    // Answering one leaves the other open, so Execute stays gated.
    const partly = toReviewRows(ITEMS, [EXACT, SIMILAR], new Map([keep("exact", A)]));
    expect(reviewStats(partly, browseEntries(partly)).outstanding).toBe(1);
  });

  it("folds agreeing answers into one instruction per file", () => {
    expect(wire([EXACT, SIMILAR], keep("exact", A), keep("similar", C))).toEqual([
      { keep: C, demote: [A, B] },
    ]);
    expect(wire([EXACT, SIMILAR], keep("exact", B), keep("similar", A))).toEqual([
      { keep: B, demote: [A, C] },
    ]);
    // Both answers set A aside and keep the other copy.
    expect(wire([EXACT, SIMILAR], keep("exact", B), keep("similar", C))).toEqual([
      { keep: B, demote: [A] },
      { keep: C, demote: [], keep_all: true },
    ]);
    expect(wire([EXACT, SIMILAR], keep("exact", A), keepAll("similar"))).toEqual([
      { keep: A, demote: [B] },
      { keep: C, demote: [], keep_all: true },
    ]);
  });

  it("treats contradictory keepers as undecided instead of picking one", () => {
    const chosen = new Map([keep("exact", B), keep("wide", A)]);
    const rows = toReviewRows(ITEMS, [EXACT, WIDE], chosen);
    expect(reviewStats(rows, browseEntries(rows)).outstanding).toBe(2);
    expect(reviewedSetsFrom(rows, chosen)).toEqual([]);
  });

  it("does not send a keeper that is not in its set", () => {
    const chosen = new Map([keep("exact", "/in/gone.jpg")]);
    const rows = toReviewRows(ITEMS, [EXACT], chosen);
    expect(rows[0].stack?.decisionState).toBe("undecided");
    expect(reviewedSetsFrom(rows, chosen)).toEqual([]);
  });

  it("does not send a set whose members are not all there", () => {
    const chosen = new Map([keep("exact", A)]);
    const rows = toReviewRows(ITEMS, [EXACT], chosen);
    expect(reviewedSetsFrom(rows.slice(1), chosen)).toEqual([]);
  });

  it("keeps a run-found set whole when the catalog holds part of it", () => {
    const D = "/in/d.jpg";
    const result = plan(
      item(A),
      ...[B, C, D].map((path) =>
        item(path, { status: "duplicate", duplicate_of: A, duplicate_type: "exact" }),
      ),
    );
    const id = `plan:${A}`;
    const chosen = new Map<string, DuplicateDecision>([
      keep("exact", A),
      [id, { kind: "keeper", memberId: A }],
    ]);
    const rows = toReviewRows(result, [EXACT], chosen);
    expect(duplicateSetEntries(rows).find((set) => set.id === id)?.rows).toHaveLength(4);
    expect(reviewedSetsFrom(rows, chosen)).toEqual([{ keep: A, demote: [B, C, D] }]);
  });
});

describe("changing one answer when sets overlap", () => {
  const sets = setsOf(EXACT, SIMILAR, WIDE);

  it("reopens the set an answer contradicts, and only that one", () => {
    const next = withKeeper(
      new Map([keep("exact", B), keep("similar", C)]),
      sets,
      "wide",
      `wide:${A}`,
    );
    expect(next.has("exact")).toBe(false);
    expect(next.has("similar")).toBe(false);
    expect(next.get("wide")).toEqual({ kind: "keeper", memberId: `wide:${A}` });
    const agreeing = withKeeper(new Map([keep("exact", A)]), sets, "similar", `similar:${C}`);
    expect([...agreeing.keys()]).toEqual(["exact", "similar"]);
  });

  it("reopens a keeper choice that 'not duplicates' contradicts, then allows it again", () => {
    const kept = withKeepAll(new Map([keep("exact", A)]), sets, "wide");
    expect([...kept.keys()]).toEqual(["wide"]);
    const refined = withKeeper(kept, sets, "exact", `exact:${A}`);
    expect(refined.size).toBe(2);
    expect(wire([EXACT, WIDE], ...refined)).toEqual([
      { keep: A, demote: [B] },
      { keep: C, demote: [], keep_all: true },
    ]);
  });

  it("never lets a bulk rule overturn an individual answer", () => {
    const current = new Map([keep("exact", B)]);
    const next = withKeepers(current, sets, [
      { groupId: "wide", memberId: `wide:${A}` },
      { groupId: "similar", memberId: `similar:${C}` },
    ]);
    expect(next.get("exact")).toEqual(current.get("exact"));
    expect(next.has("wide")).toBe(false);
    expect(next.has("similar")).toBe(true);
  });

  it("keeps the earlier answer of a set a bulk rule cannot decide", () => {
    const current = new Map([keep("exact", B), keep("wide", C)]);
    const next = withKeepers(current, sets, [{ groupId: "wide", memberId: `wide:${A}` }]);
    expect(next.get("exact")).toEqual(current.get("exact"));
    expect(next.get("wide")).toEqual(current.get("wide"));
  });

  it("keeps both earlier answers when the new ones contradict each other", () => {
    const current = new Map([keep("exact", A), keep("wide", A)]);
    const next = withKeepers(current, sets, [
      { groupId: "exact", memberId: `exact:${B}` },
      { groupId: "wide", memberId: `wide:${A}` },
    ]);
    expect(next).toEqual(current);
  });

  it("keeps all copies in bulk without undoing an answer given elsewhere", () => {
    const current = new Map([keep("exact", A)]);
    const next = withManyKeptWhole(current, sets, ["wide", "similar"]);
    expect(next.get("exact")).toEqual(current.get("exact"));
    expect(next.has("wide")).toBe(false);
    expect(next.get("similar")).toEqual({ kind: "keep_all" });
  });

  it("sends each file once and only as somebody decided, for any order of answers", () => {
    let state = 7;
    const random = (bound: number) => {
      state = (state * 1103515245 + 12345) % 2147483648;
      return state % bound;
    };
    const paths = Array.from({ length: 6 }, (_, index) => `/in/${index}.jpg`);
    const items = plan(...paths.map((path) => item(path)));
    for (let round = 0; round < 400; round += 1) {
      const groups = Array.from({ length: 4 }, (_, index) => {
        const members = paths.filter(() => random(2) === 0);
        const kind = index < 2 ? ("exact" as const) : ("similar" as const);
        return group(`g${index}`, kind, members.length < 2 ? paths.slice(0, 2) : members);
      });
      const live = setsOf(...groups);
      let decisions = new Map<string, DuplicateDecision>();
      for (let step = 0; step < 8; step += 1) {
        const target = groups[random(groups.length)];
        const member = target.members[random(target.member_count)].member_id;
        decisions =
          random(4) === 0
            ? withKeepAll(decisions, live, target.group_id)
            : random(4) === 0
              ? withKeepers(decisions, live, [{ groupId: target.group_id, memberId: member }])
              : withKeeper(decisions, live, target.group_id, member);
      }
      const rows = toReviewRows(items, groups, decisions);
      const open = duplicateSetEntries(rows).filter((set) => set.decisionState !== "decided");
      // Everything the user still sees as answered is an answer the run gets.
      expect(open.map((set) => set.id).sort()).toEqual(
        groups.map((g) => g.group_id).filter((id) => !decisions.has(id)),
      );

      const setAside = new Set<string>();
      const touched = new Set<string>();
      for (const [id, decision] of decisions) {
        for (const [memberId, path] of live.get(id)!.members) {
          touched.add(path);
          if (decision.kind === "keeper" && memberId !== decision.memberId) setAside.add(path);
        }
      }
      const sent = reviewedSetsFrom(rows, decisions);
      const demoted = sent.flatMap((set) => (set.keep_all ? [] : set.demote));
      const kept = sent.flatMap((set) => (set.keep_all ? [set.keep, ...set.demote] : [set.keep]));
      expect([...demoted].sort()).toEqual([...setAside].sort());
      expect([...kept, ...demoted].sort()).toEqual([...touched].sort());
    }
  });
});

describe("sets with nothing to do", () => {
  const present = (path: string) =>
    item(path, { status: "already_in_destination", destination: null });

  it("does not ask about a set in which no file has a planned action", () => {
    const second = plan(
      present(A),
      present(B),
      item(C, { status: "keep_in_place", destination: null }),
    );
    const stale = new Map([keep("exact", A)]);
    const rows = toReviewRows(second, [EXACT, WIDE], stale);
    expect(catalogGroupsForRun(second.items, [EXACT, WIDE])).toEqual([]);
    expect(reviewStats(rows, browseEntries(rows)).outstanding).toBe(0);
    expect(reviewedSetsFrom(rows, stale)).toEqual([]);
  });

  it("applies the same rule to sets the run found itself", () => {
    const items = [
      item(A, { status: "keep_in_place", destination: null }),
      item(B, { status: "duplicate", duplicate_of: A, destination: null }),
    ];
    expect(planDuplicateSets(items)).toEqual([]);
  });

  it("still asks when one copy would be moved, and names the copy that stays", () => {
    const dedupe = plan(
      item(A, { status: "keep_in_place", destination: null }),
      item(B, { status: "duplicate", duplicate_of: A, destination: "/out/_copies/b.jpg" }),
    );
    const chosen = new Map([keep("exact", A)]);
    const rows = toReviewRows(dedupe, [EXACT], chosen);
    expect(reviewedSetsFrom(rows, chosen)).toEqual([{ keep: A, demote: [B] }]);
    expect(rows[0].destinationPending).toBe(false);
    const open = toReviewRows(dedupe, [EXACT]);
    expect(reviewStats(open, browseEntries(open)).outstanding).toBe(1);
  });

  it("does not offer a file whose duplicate check never finished", () => {
    const video = plan(
      item(A),
      item(B),
      item(C, { status: "duplicate_unknown", destination: null }),
    );
    const chosen = new Map([keep("wide", A)]);
    expect(reviewedSetsFrom(toReviewRows(video, [WIDE], chosen), chosen)).toEqual([
      { keep: A, demote: [B] },
    ]);
    expect(catalogGroupsForRun(video.items, [SIMILAR])).toEqual([]);
  });

  it("does not wait for a destination an untouched copy will never have", () => {
    const mixed = plan(present(A), item(B));
    const rows = toReviewRows(mixed, [EXACT], new Map([keep("exact", A)]));
    expect(rows[0].destinationPending).toBe(false);
    expect(rows[0].status).toBe("already_there");
  });
});

describe("a set with a file that needs no transfer", () => {
  // `B` is in the library already, so the plan has nothing that could set it aside.
  const items = plan(
    item(A),
    item(B, { destination: null, status: "already_in_destination", covered_by: "destination" }),
  );
  const cannotKeep = (rows: ReturnType<typeof toReviewRows>) =>
    rows.map((row) => row.stack?.cannotKeep);

  it("offers only that file, or not duplicates", () => {
    expect(cannotKeep(toReviewRows(items, [EXACT]))).toEqual([true, false]);

    const refused = new Map([keep("exact", A)]);
    const reopened = toReviewRows(items, [EXACT], refused);
    expect(reopened.map((row) => row.stack?.decisionState)).toEqual(["undecided", "undecided"]);
    expect(reviewedSetsFrom(reopened, refused)).toEqual([]);

    const possible = new Map([keep("exact", B)]);
    expect(reviewedSetsFrom(toReviewRows(items, [EXACT], possible), possible)).toEqual([
      { keep: B, demote: [A] },
    ]);
    const apart = new Map([keepAll("exact")]);
    expect(reviewedSetsFrom(toReviewRows(items, [EXACT], apart), apart)).toHaveLength(1);
  });

  it("recommends only a copy that can be kept", () => {
    const facts = (path: string, size: number) => ({
      member_id: `exact:${path}`,
      observed_path: path,
      relative_path: path,
      role: "input",
      facts: {
        size_bytes: size,
        modified_at: { known: false, value: null },
        width: { known: false, value: null },
        height: { known: false, value: null },
      },
      evidence: { distance: 0, signature: "00000000" },
    });
    const sized = {
      ...EXACT,
      members: [facts(A, 900), facts(B, 10)],
    } as unknown as DuplicateGroup;
    const winner = (result: PreviewResult) =>
      keeperRecommendations(catalogGroupsForRun(result.items, [sized]), "largest").get("exact");

    expect(winner(plan(item(A), item(B)))?.memberId).toBe(`exact:${A}`);
    expect(winner(items)?.memberId).toBe(`exact:${B}`);
    expect(winner(items)?.rationale?.limitation?.key).toBe(
      "review.resolve.rationale.limitation.staysInPlace",
    );
  });

  it("leaves every choice open when every file has an action", () => {
    expect(cannotKeep(toReviewRows(plan(item(A), item(B)), [EXACT]))).toEqual([false, false]);
  });

  it("applies to sets only the plan found", () => {
    const found = plan(
      item(A, { status: "keep_in_place", destination: null }),
      item(B, { status: "duplicate", duplicate_of: A }),
    );
    expect(cannotKeep(toReviewRows(found))).toEqual([false, true]);
  });
});
