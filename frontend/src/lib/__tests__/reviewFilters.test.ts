import { describe, expect, it } from "vitest";

import type { FileEntry, SetEntry } from "@/lib/reviewBrowse";
import { filterEntries, filterSets } from "@/lib/reviewFilters";
import type { ReviewRow } from "@/lib/reviewRows";

const row = (source: string, over: Partial<ReviewRow> = {}) =>
  ({
    source,
    name: source.split("/").pop(),
    folder: "/in",
    destination: null,
    status: "organize",
    flags: [],
    stack: null,
    undated: false,
    suspiciousDate: false,
    futureDate: false,
    companionCount: 0,
    ...over,
  }) as unknown as ReviewRow;
const file = (source: string, over: Partial<ReviewRow> = {}) =>
  ({ kind: "file", key: source, row: row(source, over), folder: "" }) as FileEntry;
const set = (id: string, sources: string[], over: Partial<SetEntry> = {}) =>
  ({
    kind: "set",
    key: id,
    id,
    setKind: "exact",
    rows: sources.map((source) => row(source, { destination: `/out${source}` })),
    hasBaseline: false,
    decisionState: "undecided",
    ...over,
  }) as unknown as SetEntry;

describe("filterEntries", () => {
  const entries = [
    file("/in/a.JPG", { destination: "/out/a.JPG" }),
    file("/in/b.mov", { destination: "/out/b.mov", undated: true }),
    file("/in/c.pdf", { destination: "/out/c.pdf", flags: ["name_clash"], companionCount: 1 }),
    file("/in/d.cr3", { status: "already_there", futureDate: true }),
    set("s", ["/in/e.heic", "/in/f.mp4"]),
  ];
  const keys = (filter: Partial<Parameters<typeof filterEntries>[1]>) =>
    filterEntries(entries, { search: "", media: "all", show: "all", ...filter }).map(
      (entry) => entry.key,
    );

  it("calls only a file nothing happens to one that stays", () => {
    const planned = [
      file("/in/unread.jpg", { status: "unreadable", destination: "/out/_corrupted/unread.jpg" }),
      file("/in/waiting.jpg", { status: "duplicate", destinationPending: true }),
      file("/in/kept.jpg", { status: "keep_in_place" }),
      file("/ref/base.jpg", { status: "baseline", destination: "/ref/base.jpg" }),
    ];
    const shown = filterEntries(planned, { search: "", media: "all", show: "stays" });
    expect(shown.map((entry) => entry.key)).toEqual(["/in/kept.jpg", "/ref/base.jpg"]);
  });

  it("returns the same list while nothing is asked", () => {
    expect(filterEntries(entries, { search: " ", media: "all", show: "all" })).toBe(entries);
  });

  it("narrows by type, property and text, and needs one copy to match all of it", () => {
    expect(keys({ media: "photo" })).toEqual(["/in/a.JPG", "/in/d.cr3", "s"]);
    expect(keys({ media: "video" })).toEqual(["/in/b.mov", "s"]);
    expect(keys({ media: "other" })).toEqual(["/in/c.pdf"]);
    expect(keys({ show: "undated" })).toEqual(["/in/b.mov"]);
    expect(keys({ show: "odd_date" })).toEqual(["/in/d.cr3"]);
    expect(keys({ show: "name_clash" })).toEqual(["/in/c.pdf"]);
    expect(keys({ show: "companions" })).toEqual(["/in/c.pdf"]);
    expect(keys({ show: "stays" })).toEqual(["/in/d.cr3"]);
    expect(keys({ media: "video", search: "E.HEIC" })).toEqual([]);
    expect(keys({ media: "photo", search: "E.HEIC" })).toEqual(["s"]);
  });
});

describe("filterSets", () => {
  const sets = [
    set("open", ["/in/a.jpg", "/x/a.jpg"]),
    set("done", ["/in/b.jpg", "/x/b.jpg", "/y/b.jpg"], { decisionState: "decided" }),
    set("alike", ["/in/c.jpg", "/x/c.jpg"], { setKind: "similar" }),
  ];
  const ids = (filter: Partial<Parameters<typeof filterSets>[1]>) =>
    filterSets(sets, { search: "", state: "all", kind: "all", ...filter }).map((entry) => entry.id);

  it("narrows by decision, kind, number of copies and text", () => {
    expect(ids({})).toEqual(["open", "done", "alike"]);
    expect(ids({ state: "open" })).toEqual(["open", "alike"]);
    expect(ids({ state: "decided" })).toEqual(["done"]);
    expect(ids({ kind: "similar" })).toEqual(["alike"]);
    expect(ids({ kind: "many" })).toEqual(["done"]);
    expect(ids({ state: "open", search: "a.jpg" })).toEqual(["open"]);
  });
});
