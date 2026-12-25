import { plannedStatusLabel } from "@/lib/evidenceLabels";
import { describe, expect, it } from "vitest";

import {
  planDuplicateSets,
  catalogGroupsForRun,
  comparePair,
  reviewedSetsFrom,
  selectionActions,
  toReviewRows,
  type ReviewRow,
} from "@/lib/reviewRows";
import type { DuplicateGroup, GroupMember } from "@/lib/reviewWorkbench";
import type { PreviewItem, PreviewResult } from "@/types/api";

function provenance(
  pathDecision: NonNullable<PreviewItem["provenance"]>["path"][number]["decision"] | null = "date",
  overrides: Partial<NonNullable<PreviewItem["provenance"]>> = {},
): NonNullable<PreviewItem["provenance"]> {
  return {
    date: {
      resolved_date: "2025-07-04",
      winning_source: "filename",
      candidates: [],
    },
    rules: {
      matched_tags: [],
      matched_routes: [],
      winning_route: null,
      route_folder: null,
    },
    categorization: {
      enabled: false,
      label: null,
      confidence: null,
      threshold: null,
      passed: null,
    },
    duplicate: {
      evaluated: false,
      status: "not_evaluated",
      match_kind: null,
      matched_path: null,
      perceptual_distance: null,
    },
    unit: null,
    path:
      pathDecision === null
        ? []
        : [{ segment: "2025", decision: pathDecision, detail: "recorded by the plan" }],
    ...overrides,
  };
}

function item(overrides: Partial<PreviewItem> = {}): PreviewItem {
  return {
    source: "/in/photo.jpg",
    destination: "/out/sorted/2025/07/photo.jpg",
    extracted_date: "2025-07-04",
    metadata_source: "exif",
    tags: [],
    status: "sort",
    file_size: 1000,
    ...overrides,
  } as PreviewItem;
}

function result(...items: PreviewItem[]): PreviewResult {
  return { items, impact: { required_bytes: 0 } } as unknown as PreviewResult;
}

function member(id: string, path: string, role: "input" | "reference" = "input"): GroupMember {
  return {
    member_id: id,
    root_id: "input-a",
    role,
    relative_path: path,
    observed_path: path,
    facts: {
      size_bytes: 10,
      modified_at: { known: false, value: null, issue: null },
      captured_at: { known: false, value: null, issue: null },
      width: { known: false, value: null, issue: null },
      height: { known: false, value: null, issue: null },
      duration_seconds: { known: false, value: null, issue: null },
      codec: { known: false, value: null, issue: null },
      media_kind: "image",
    },
    evidence: {
      algorithm: "sha256",
      sha256: null,
      signature: null,
      distance: null,
      threshold: null,
      confidence: "high",
      extraction_issues: [],
    },
  };
}

function stack(overrides: Partial<DuplicateGroup> = {}): DuplicateGroup {
  return {
    group_id: "g1",
    kind: "exact",
    catalog_generation: 1,
    rule_version: "1",
    member_count: 2,
    total_bytes: 20,
    anchor_member_id: "m1",
    members: [member("m1", "/in/a.jpg"), member("m2", "/in/b.jpg")],
    evidence_summary: "",
    ...overrides,
  } as unknown as DuplicateGroup;
}

describe("toReviewRows", () => {
  it("retains a no-action keeper and deliberately left companions at source", () => {
    const rows = toReviewRows(
      result(
        item({ source: "/in/a.jpg", status: "keep_in_place", destination: null }),
        item({
          source: "/in/b.jpg",
          companions: [
            {
              source: "/in/b.xmp",
              destination: null,
              status: "left_in_place",
              role: "edit_sidecar",
              warning: null,
            },
          ],
        }),
      ),
      [stack()],
      new Map([["g1", "m1"]]),
    );
    expect(rows[0].destination).toBeNull();
    expect(rows[0].destinationPending).toBe(false);
    expect(rows[0].status).toBe("keep_in_place");
    expect(rows[0].reason.key).toBe("review.reason.keepInPlace");
    expect(rows[1].companions?.[0].destination).toBeNull();
    expect(rows[1].companions?.[0].status).toBe("left_in_place");
  });
  it("shows reviewed keeper and companion destinations from the executor resolver", () => {
    const preview = result(
      item({ source: "/in/a.jpg" }),
      item({
        source: "/in/b.jpg",
        companions: [
          {
            source: "/in/b.xmp",
            destination: "/out/old/b.xmp",
            role: "edit_sidecar",
            status: "attached",
            warning: null,
          },
        ],
      }),
    );
    const decision = new Map([["g1", "m1"]]);
    const pending = toReviewRows(preview, [stack()], decision);
    expect(pending[1].destination).toBeNull();
    expect(pending[1].destinationPending).toBe(true);
    const rows = toReviewRows(preview, [stack()], decision, new Map(), [
      {
        source: "/in/a.jpg",
        destination: "/out/2025/a.jpg",
        disposition: "sort",
        keeper: null,
        companion_role: null,
        provenance: null,
      },
      {
        source: "/in/b.jpg",
        destination: "/out/2025/_copies/a — from in.jpg",
        disposition: "quarantine",
        keeper: "/in/a.jpg",
        companion_role: null,
        provenance: null,
      },
      {
        source: "/in/b.xmp",
        destination: "/out/2025/_copies/a — from in.xmp",
        disposition: "quarantine",
        keeper: "/in/a.jpg",
        companion_role: "edit_sidecar",
        provenance: null,
      },
    ]);
    expect(rows[0].destination).toBe("/out/2025/a.jpg");
    expect(rows[1]).toMatchObject({
      status: "duplicate",
      destinationPending: false,
      destination: "/out/2025/_copies/a — from in.jpg",
    });
    expect(rows[1].companions?.[0].destination).toBe("/out/2025/_copies/a — from in.xmp");
    expect(preview.items[1].companions?.[0].destination).toBe("/out/old/b.xmp");
  });
  it("derives every row from the plan without a per-row fetch", () => {
    const rows = toReviewRows(result(item(), item({ source: "/in/b.jpg" })));

    expect(rows).toHaveLength(2);
    expect(rows[0].name).toBe("photo.jpg");
    expect(rows[0].folder).toBe("/in");
    expect(rows[0].status).toBe("organize");
  });

  it("carries the plan explanation into the row and derives its date reason from it", () => {
    const recorded = provenance();
    const rows = toReviewRows(
      result(
        item({
          extracted_date: "1999-01-01",
          metadata_source: "filesystem",
          provenance: recorded,
        }),
      ),
    );

    expect(rows[0].provenance).toBe(recorded);
    expect(rows[0].reason).toEqual({
      key: "review.reason.date.filename",
      params: { date: "2025-07-04" },
    });
  });

  it("does not call a converted file identical to its original", () => {
    const [row] = toReviewRows(
      result(
        item({
          status: "already_in_destination",
          destination: null,
          covered_by: "destination",
          duplicate_type: "derived",
        }),
      ),
    );
    expect(row.reason.key).toBe("review.reason.versionThere");
  });

  it.each([
    ["reference", "review.reason.inReference", "review.plannedStatus.inReference"],
    ["destination", "review.reason.alreadyThere", "review.plannedStatus.alreadyThere"],
    // A preview saved before the field existed.
    [undefined, "review.reason.alreadyThere", "review.plannedStatus.alreadyThere"],
  ] as const)("says where the identical file is (%s)", (coveredBy, reason, status) => {
    const [row] = toReviewRows(
      result(item({ status: "already_in_destination", destination: null, covered_by: coveredBy })),
    );
    expect(row.reason.key).toBe(reason);
    expect(plannedStatusLabel(row.status, (key) => key, row.coveredBy)).toBe(status);
  });

  it.each([
    ["sort", "date", "review.reason.date.filename"],
    ["unknown_date", "quarantine", "review.reason.noDate"],
    ["future_date", "quarantine", "review.reason.futureDate"],
    ["suspicious_date", "quarantine", "review.reason.suspiciousDate"],
    ["duplicate", "quarantine", "review.reason.duplicatePlain"],
    ["junk", "quarantine", "review.reason.junk"],
    ["already_in_destination", "quarantine", "review.reason.alreadyThere"],
    ["keep_in_place", null, "review.reason.keepInPlace"],
  ] as const)(
    "keeps the %s summary aligned with its recorded %s outcome",
    (status, decision, reasonKey) => {
      const recorded = provenance(decision, {
        date: {
          resolved_date: status === "unknown_date" ? null : "2025-07-04",
          winning_source: status === "unknown_date" ? null : "filename",
          candidates: [],
        },
      });
      const row = toReviewRows(
        result(
          item({
            status,
            destination: status === "keep_in_place" ? null : "/out/_held/photo.jpg",
            provenance: recorded,
          }),
        ),
      )[0];

      expect(row.reason.key).toBe(reasonKey);
      expect(row.provenance?.path.map((part) => part.decision)).toEqual(
        decision === null ? [] : [decision],
      );
    },
  );

  it("maps each preview status to what will actually happen", () => {
    const rows = toReviewRows(
      result(
        item({ source: "/in/1.jpg", status: "junk" }),
        item({ source: "/in/2.jpg", status: "duplicate" }),
        item({ source: "/in/3.jpg", status: "already_in_destination" }),
        item({ source: "/in/4.jpg", status: "failed" }),
      ),
    );

    expect(rows.map((row) => row.status)).toEqual([
      "junk",
      "duplicate",
      "already_there",
      "unreadable",
    ]);
  });

  it("treats keep_in_place from the deduplicate-only mode as its own status", () => {
    const rows = toReviewRows(
      result(item({ status: "keep_in_place" as PreviewItem["status"], destination: null })),
    );

    expect(rows[0].status).toBe("keep_in_place");
    expect(rows[0].destination).toBeNull();
  });

  it("flags a name clash rather than making it a status", () => {
    const rows = toReviewRows(
      result(
        item({ source: "/in/a.jpg", destination: "/out/2025/x.jpg" }),
        item({
          source: "/in/b.jpg",
          destination: "/out/2025/x_001.jpg",
          provenance: {
            date: { resolved_date: null, winning_source: null, candidates: [] },
            path: [{ segment: "x_001.jpg", decision: "collision", detail: "" }],
          } as unknown as PreviewItem["provenance"],
        }),
      ),
    );

    // A caveat on a file that is otherwise fine: the planned name already has its suffix.
    expect(rows.map((row) => row.flags.includes("name_clash"))).toEqual([false, true]);
    expect(rows[1].status).toBe("organize");
  });

  it("leaves a kept file where it is once the server has placed the rest", () => {
    const items = result(
      item({ source: "/in/a.jpg", status: "keep_in_place" as never, destination: null }),
      item({ source: "/in/b.jpg", status: "duplicate", duplicate_of: "/in/a.jpg" }),
    );
    const [set] = planDuplicateSets(items.items);
    const kept = new Map([[set.id, { kind: "keep_all" as const }]]);
    const copy = (placements?: []) => toReviewRows(items, [], kept, undefined, placements)[1];
    expect(copy()).toMatchObject({ destinationPending: true });
    expect(copy([])).toMatchObject({
      destinationPending: false,
      destination: null,
      status: "keep_in_place",
    });
  });

  it("says that a kept file is set aside when its own place is a review folder", () => {
    const items = result(
      item({ source: "/in/a.jpg" }),
      item({ source: "/in/b.jpg", status: "duplicate", duplicate_of: "/in/a.jpg" }),
    );
    const [set] = planDuplicateSets(items.items);
    const kept = new Map([[set.id, { kind: "keeper" as const, memberId: "/in/b.jpg" }]]);
    const placements = [
      {
        source: "/in/b.jpg",
        destination: "/out/_junk/b.jpg",
        disposition: "quarantine",
        keeper: null,
      },
    ] as never;
    const row = toReviewRows(items, [], kept, undefined, placements)[1];
    expect(row).toMatchObject({ status: "junk", reason: { key: "review.reason.junk" } });
  });

  it("announces a conversion only for the photo that is converted", () => {
    const warning =
      "Companion contents are preserved; internal references are not rewritten after conversion.";
    const shared = { unit_warnings: [warning, "Another note."] };
    const items = result(
      item({ source: "/in/a.jpg", destination: "/out/2024/a.webp", ...shared }),
      item({
        source: "/in/b.jpg",
        status: "duplicate",
        duplicate_of: "/in/a.jpg",
        destination: "/out/_copies/a.jpg",
        ...shared,
      }),
    );
    const warnings = (rows: ReviewRow[]) => rows.map((row) => row.unitWarnings);
    expect(warnings(toReviewRows(items))).toEqual([[warning, "Another note."], ["Another note."]]);

    const [set] = planDuplicateSets(items.items);
    const kept = new Map([[set.id, { kind: "keeper" as const, memberId: "/in/b.jpg" }]]);
    const place = (source: string, destination: string, keeper: string | null) =>
      ({ source, destination, keeper, disposition: keeper ? "quarantine" : "sort" }) as never;
    const placements = [
      place("/in/a.jpg", "/out/_copies/b.jpg", "/in/b.jpg"),
      place("/in/b.jpg", "/out/2024/b.webp", null),
    ];
    expect(warnings(toReviewRows(items, [], kept, undefined, placements))).toEqual([
      ["Another note."],
      [warning, "Another note."],
    ]);
  });

  it("flags a pending duplicate check as informational, not as a duplicate", () => {
    const rows = toReviewRows(result(item({ duplicate_evaluation: "unknown" })));

    expect(rows[0].flags).toContain("duplicate_pending");
    expect(rows[0].status).toBe("organize");
  });

  it("folds stack membership in, naming what is kept instead", () => {
    const rows = toReviewRows(
      result(item({ source: "/in/a.jpg" }), item({ source: "/in/b.jpg" })),
      [stack()],
    );

    expect(rows[0].stack?.isKeeper).toBe(true);
    expect(rows[0].stack?.keptInstead).toBeNull();
    expect(rows[1].stack?.isKeeper).toBe(false);
    expect(rows[1].stack?.keptInstead).toBe("/in/a.jpg");
    expect(rows[0].stack?.similarity).toBe(100);
  });

  it("reports the weakest measured similarity across a perceptual set", () => {
    const first = member("m1", "/in/a.jpg");
    const second = member("m2", "/in/b.jpg");
    first.evidence = {
      ...first.evidence,
      algorithm: "phash",
      signature: "0".repeat(16),
      distance: 4,
    };
    second.evidence = {
      ...second.evidence,
      algorithm: "phash",
      signature: "f".repeat(16),
      distance: 8,
    };

    const rows = toReviewRows(
      result(item({ source: "/in/a.jpg" }), item({ source: "/in/b.jpg" })),
      [stack({ kind: "similar", members: [first, second] })],
    );

    expect(rows.map((row) => row.stack?.similarity)).toEqual([88, 88]);
  });

  it("does not turn a library-wide group with one current member into a one-copy set", () => {
    const catalog = stack({
      members: [member("m1", "/in/a.jpg"), member("m2", "/another-run/b.jpg")],
    });
    const current = result(item({ source: "/in/a.jpg" }));
    const rows = toReviewRows(current, [catalog]);

    expect(catalogGroupsForRun(current.items, [catalog])).toEqual([]);
    expect(rows[0].stack).toBeNull();
  });

  it("keeps a catalog set actionable when two current copies remain but its anchor is outside", () => {
    const catalog = stack({
      member_count: 3,
      total_bytes: 30,
      anchor_member_id: "outside",
      members: [
        member("outside", "/another-run/kept.jpg"),
        member("m1", "/in/a.jpg"),
        member("m2", "/in/b.jpg"),
      ],
    });
    const current = result(item({ source: "/in/a.jpg" }), item({ source: "/in/b.jpg" }));
    const scoped = catalogGroupsForRun(current.items, [catalog]);
    const rows = toReviewRows(current, [catalog]);

    expect(scoped[0]).toMatchObject({
      member_count: 2,
      total_bytes: 20,
      anchor_member_id: "m1",
    });
    expect(rows.map((row) => row.stack?.size)).toEqual([2, 2]);
    expect(rows.map((row) => row.stack?.isKeeper)).toEqual([true, false]);
  });

  it("lets a review decision override the anchor as keeper", () => {
    const rows = toReviewRows(
      result(item({ source: "/in/a.jpg" }), item({ source: "/in/b.jpg" })),
      [stack()],
      new Map([["g1", "m2"]]),
    );

    expect(rows[1].stack?.isKeeper).toBe(true);
    expect(rows[0].stack?.isKeeper).toBe(false);
  });

  it("draws a baseline keeper as a baseline, never as an ordinary row", () => {
    const rows = toReviewRows(
      result(item({ source: "/in/a.jpg" }), item({ source: "/in/b.jpg" })),
      [
        stack({
          members: [member("m1", "/in/a.jpg", "reference"), member("m2", "/in/b.jpg")],
        } as Partial<DuplicateGroup>),
      ],
    );

    expect(rows[0].status).toBe("baseline");
    expect(rows[0].stack?.hasBaseline).toBe(true);
  });

  it("keeps a protected reference authoritative despite a stale client decision", () => {
    const decision = new Map([["g1", "m2"]]);
    const rows = toReviewRows(
      result(item({ source: "/ref/base.jpg" }), item({ source: "/in/copy.jpg" })),
      [
        stack({
          anchor_member_id: "m2",
          members: [member("m1", "/ref/base.jpg", "reference"), member("m2", "/in/copy.jpg")],
        } as Partial<DuplicateGroup>),
      ],
      decision,
    );

    expect(rows[0]).toMatchObject({ status: "baseline", protected: true });
    expect(rows[0].stack).toMatchObject({ isKeeper: true, decisionKind: null });
    expect(rows[1].stack).toMatchObject({ isKeeper: false, decisionKind: null });
    expect(reviewedSetsFrom(rows, decision)).toEqual([]);
  });

  it("keeps unreadable and undated files visible at their planned review folders", () => {
    const rows = toReviewRows(
      result(
        item({ source: "/in/ok.jpg" }),
        item({
          source: "/in/broken.jpg",
          destination: "/out/_corrupted/broken.jpg",
          status: "failed",
        }),
        item({
          source: "/in/nodate.jpg",
          destination: "/out/_undated/nodate.jpg",
          status: "unknown_date",
          extracted_date: null,
        }),
      ),
    );

    expect(rows[1]).toMatchObject({
      status: "unreadable",
      destination: "/out/_corrupted/broken.jpg",
      setAsideCategory: "corrupted",
    });
    expect(rows[2]).toMatchObject({
      destination: "/out/_undated/nodate.jpg",
      setAsideCategory: "undated",
    });
  });
});

describe("selectionActions", () => {
  const rows = toReviewRows(result(item({ source: "/in/a.jpg" }), item({ source: "/in/b.jpg" })), [
    stack(),
  ]);

  it("states a reason for every action it will not offer", () => {
    const actions = selectionActions([]);

    expect(actions.reasons.keepOnlyThis).toBe("selectOne");
    expect(actions.reasons.compare).toBe("selectTwo");
  });

  it("enables Compare only with exactly two selected", () => {
    expect(selectionActions(rows.slice(0, 1)).canCompare).toBe(false);
    expect(selectionActions(rows).canCompare).toBe(true);
  });

  it("offers Keep only this for exactly one member of a stack", () => {
    expect(selectionActions(rows.slice(0, 1)).canKeepOnlyThis).toBe(true);
    expect(selectionActions(rows).canKeepOnlyThis).toBe(false);
  });

  it("never offers a keeper override for a protected-reference set", () => {
    const baselineRows = toReviewRows(
      result(item({ source: "/ref/base.jpg" }), item({ source: "/in/copy.jpg" })),
      [
        stack({
          members: [member("m1", "/ref/base.jpg", "reference"), member("m2", "/in/copy.jpg")],
        } as Partial<DuplicateGroup>),
      ],
    );

    const actions = selectionActions([baselineRows[1]]);
    expect(actions.canKeepOnlyThis).toBe(false);
    expect(actions.reasons.keepOnlyThis).toBe("baselineProtected");
  });
});

describe("comparePair", () => {
  const rows: ReviewRow[] = toReviewRows(
    result(
      item({ source: "/in/a.jpg" }),
      item({ source: "/in/b.jpg" }),
      item({ source: "/in/c.jpg" }),
    ),
  );

  it("is the two rows chosen, never an arbitrary partner", () => {
    const pair = comparePair([rows[0], rows[2]]);

    expect(pair?.[0].source).toBe("/in/a.jpg");
    expect(pair?.[1].source).toBe("/in/c.jpg");
  });

  it("refuses anything that is not exactly two", () => {
    expect(comparePair([rows[0]])).toBeNull();
    expect(comparePair(rows)).toBeNull();
  });
});
