// @vitest-environment jsdom

import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

import { ResolveQueue } from "@/components/screens/review/ResolveQueue";
import { I18nProvider } from "@/i18n/I18nContext";
import { folderKeeper, type SetEntry } from "@/lib/reviewBrowse";
import type { ReviewRow } from "@/lib/reviewRows";

vi.mock("@/components/ui/thumbnail", () => ({
  Thumbnail: ({ path }: { path: string }) => <div data-path={path} />,
}));

function setEntry(
  id: string,
  sources = [`/source-a/${id}.jpg`, `/source-b/${id}.jpg`],
  setKind: SetEntry["setKind"] = "exact",
  origin: SetEntry["origin"] = "catalog",
): SetEntry {
  const rows = sources.map((source, index): ReviewRow => {
    const name = source.split("/").pop() ?? source;
    return {
      source,
      name,
      folder: source.slice(0, -(name.length + 1)),
      destination: `/out/${name}`,
      wouldBeDestination: `/out/${name}`,
      status: index === 0 ? "organize" : "duplicate",
      flags: [],
      sizeBytes: 1000 + index,
      date: null,
      dateSource: "none",
      category: null,
      tags: [],
      aiTags: null,
      unitId: null,
      unitPrimary: true,
      companionCount: 0,
      provenance: null,
      stack: {
        id,
        kind: setKind,
        memberId: `${id}:${index}`,
        size: sources.length,
        isKeeper: index === 0,
        keptInstead: index === 0 ? null : sources[0],
        hasBaseline: false,
        origin,
        decisionState: "undecided",
        decisionKind: null,
        isProposedKeeper: false,
        proposalPolicy: null,
      },
      reason: { key: "review.reason.duplicateUndecided", params: { count: sources.length } },
      undated: true,
      suspiciousDate: false,
      futureDate: false,
      setAsideCategory: null,
    };
  });
  return {
    kind: "set",
    key: `set:${id}`,
    id,
    setKind,
    origin,
    rows,
    keeper: rows[0],
    hasBaseline: false,
    decisionState: "undecided",
    decisionKind: null,
    proposedKeeper: null,
    proposalPolicy: null,
    similarity: setKind === "exact" ? 100 : null,
    folder: "_stays/undecided",
  };
}

interface QueueOverrides {
  selectedSetIds?: ReadonlySet<string>;
  onSelectSets?: (ids: readonly string[]) => void;
  onToggleSetSelection?: (id: string) => void;
  onClearSetSelection?: () => void;
  onKeep?: (setId: string, source: string) => void;
  onKeepAll?: (setId: string) => void;
  onOpenSet?: (setId: string) => void;
  keepSourceByRule?: (setId: string) => string | null;
}

function queue(
  allSets: SetEntry[],
  overrides: QueueOverrides = {},
  current: SetEntry | null = allSets[0] ?? null,
) {
  return (
    <I18nProvider initialLocale="en">
      <ResolveQueue
        queue={current === null ? [] : [current]}
        allSets={allSets}
        current={current}
        index={0}
        onOpenSet={overrides.onOpenSet ?? (() => undefined)}
        onKeep={overrides.onKeep ?? (() => undefined)}
        onKeepAll={overrides.onKeepAll ?? (() => undefined)}
        onComparePair={() => undefined}
        onOpenDetail={() => undefined}
        onEnlarge={() => undefined}
        onBackToBrowse={() => undefined}
        rule="largest"
        onRule={() => undefined}
        proposalCount={0}
        onAcceptAllProposals={() => undefined}
        selectedSetIds={overrides.selectedSetIds ?? new Set()}
        onToggleSetSelection={overrides.onToggleSetSelection ?? (() => undefined)}
        onSelectSets={overrides.onSelectSets ?? (() => undefined)}
        onClearSetSelection={overrides.onClearSetSelection ?? (() => undefined)}
        keepSourceByRule={overrides.keepSourceByRule ?? (() => null)}
        individualOnly={{ perceptual: 0, unmeasured: 0 }}
        destinationRoot="/out"
        sort="name"
        onSort={() => undefined}
      />
    </I18nProvider>
  );
}

afterEach(cleanup);

/** Open the bulk dialog for the current selection and return its panel. */
function openBulk(): HTMLElement {
  fireEvent.click(screen.getByRole("button", { name: "Decide these sets…" }));
  return screen.getByRole("dialog", { name: "Decide the selected sets" });
}

/**
 * What a bulk action says it is about to do.
 *
 * Read through `aria-describedby` rather than by DOM adjacency: the impact is
 * a description of the button, and asserting on "the element next to it" made
 * the test a hostage to where the dialog happened to put it.
 */
function impactOf(action: HTMLElement): string {
  const ids = (action.getAttribute("aria-describedby") ?? "").split(/\s+/).filter(Boolean);
  return ids
    .map((id) => document.getElementById(id)?.textContent ?? "")
    .join(" ")
    .trim();
}

describe("selection-scoped duplicate decisions", () => {
  it("offers keeping, comparing and opening on each copy of the set", () => {
    render(queue([setEntry("one")]));

    // The three things a person does with a copy, all on the copy: no separate
    // command control acts on the set without naming which copy it chooses.
    const copy = document.querySelector<HTMLElement>('[data-copy-row="/source-a/one.jpg"]');
    expect(copy).not.toBeNull();
    expect(
      within(copy as HTMLElement).getByRole("button", {
        name: "Keep this: Keep one.jpg — press 1",
      }),
    ).toBeTruthy();
    expect(
      within(copy as HTMLElement).getByRole("button", { name: /^Compare one\.jpg with / }),
    ).toBeTruthy();
  });

  it("marks the rule's candidate as proposed rather than as a kept copy", () => {
    const proposed = setEntry("proposed");
    proposed.rows[0].stack!.isProposedKeeper = true;

    render(queue([proposed]));

    const copy = document.querySelector<HTMLElement>('[data-copy-row="/source-a/proposed.jpg"]');
    expect(copy?.getAttribute("data-copy-state")).toBe("proposed");
    expect(within(copy as HTMLElement).getByText("Recommended")).toBeTruthy();
    // A proposal binds nothing, so nothing here claims the copy is kept.
    expect(within(copy as HTMLElement).queryByText("kept")).toBeNull();
  });

  it("decides two hundred unrankable sets of every origin and kind in three bulk actions", () => {
    const sets = Array.from({ length: 200 }, (_, index) =>
      setEntry(
        `set-${index}`,
        undefined,
        index % 3 === 0 ? "exact" : index % 3 === 1 ? "similar" : "burst",
        index % 2 === 0 ? "catalog" : "plan",
      ),
    );
    const onKeepAll = vi.fn();

    function Harness() {
      const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
      return queue(sets, {
        selectedSetIds: selected,
        onSelectSets: (ids) => setSelected(new Set(ids)),
        onToggleSetSelection: (id) =>
          setSelected((current) => {
            const next = new Set(current);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
          }),
        onClearSetSelection: () => setSelected(new Set()),
        onKeepAll,
      });
    }

    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "Select all 200" }));
    expect(screen.getByText("200 sets selected")).toBeTruthy();
    const distinct = within(openBulk()).getByRole("button", { name: "Mark as not duplicates" });
    expect(impactOf(distinct)).toContain(
      "Decides 200 of the selected sets and leaves 0 of them unchanged.",
    );
    fireEvent.click(distinct);

    expect(onKeepAll).toHaveBeenCalledTimes(200);
    expect(new Set(onKeepAll.mock.calls.map(([id]) => id)).size).toBe(200);
  });

  it("states a rule's exact impact, recomputes it with the live selection, and touches only winners", () => {
    const sets = [setEntry("ranked"), setEntry("unmeasured")];
    const onKeep = vi.fn();
    const keepSourceByRule = (setId: string) =>
      setId === "ranked" ? sets[0].rows[1].source : null;
    const { rerender } = render(
      queue(sets, {
        selectedSetIds: new Set(["ranked", "unmeasured"]),
        onKeep,
        keepSourceByRule,
      }),
    );

    const panel = openBulk();
    const ruleAction = within(panel).getByRole("button", { name: "Apply rule to selection" });
    expect(impactOf(ruleAction)).toContain(
      "Decides 1 of the selected sets and leaves 1 of them unchanged.",
    );
    // Each action states its own shortfall beside its own count: three actions
    // fall short of the same selection for three different reasons.
    expect(
      within(panel).getByText(
        "The rule cannot rank the selected set because its comparable facts are missing.",
      ),
    ).toBeTruthy();

    rerender(
      queue(sets, {
        selectedSetIds: new Set(["ranked"]),
        onKeep,
        keepSourceByRule,
      }),
    );
    // The dialog stays open across the change, and restates its impact against
    // the selection that is live now rather than the one it opened on.
    const recomputedRule = within(
      screen.getByRole("dialog", { name: "Decide the selected sets" }),
    ).getByRole("button", { name: "Apply rule to selection" });
    expect(impactOf(recomputedRule)).toContain(
      "Decides 1 of the selected sets and leaves 0 of them unchanged.",
    );
    fireEvent.click(recomputedRule);

    expect(onKeep.mock.calls).toEqual([["ranked", sets[0].rows[1].source]]);
  });

  it("offers only source folders in the selection and reports sets with no unique match", () => {
    const sets = [
      setEntry("one", ["/camera-a/one.jpg", "/camera-b/one.jpg"]),
      setEntry("two", ["/camera-a/two.jpg", "/camera-c/two.jpg"]),
      setEntry("hidden", ["/not-selected/hidden.jpg", "/other/hidden.jpg"]),
    ];
    const onKeep = vi.fn();
    render(
      queue(sets, {
        selectedSetIds: new Set(["one", "two"]),
        onKeep,
      }),
    );

    const panel = openBulk();
    const folders = within(panel).getByRole("combobox", { name: "Preferred folder" });
    expect(within(folders).getByRole("option", { name: "/camera-a" })).toBeTruthy();
    expect(within(folders).queryByRole("option", { name: "/not-selected" })).toBeNull();
    fireEvent.change(folders, { target: { value: "/camera-a" } });
    const keepFromFolder = within(panel).getByRole("button", { name: "Keep from folder" });
    expect(impactOf(keepFromFolder)).toContain(
      "Decides 2 of the selected sets and leaves 0 of them unchanged.",
    );
    fireEvent.click(keepFromFolder);

    expect(onKeep.mock.calls).toEqual([
      ["one", "/camera-a/one.jpg"],
      ["two", "/camera-a/two.jpg"],
    ]);
  });

  it("ignores out-of-range shortcuts, queue boundaries, and text controls", () => {
    const set = setEntry("one");
    const onKeep = vi.fn();
    const onOpenSet = vi.fn();
    render(queue([set], { onKeep, onOpenSet }));

    fireEvent.keyDown(window, { key: "9" });
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    fireEvent.keyDown(window, { key: "ArrowRight" });
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Keep rule" }), { key: "1" });

    expect(onKeep).not.toHaveBeenCalled();
    expect(onOpenSet).not.toHaveBeenCalled();
  });
});

describe("a copy that cannot be kept", () => {
  it("is not offered by the button, the number key or a folder choice", () => {
    const entry = setEntry("library");
    entry.rows[1].stack!.cannotKeep = true;
    const onKeep = vi.fn();
    const { container } = render(
      queue([entry], { onKeep, selectedSetIds: new Set(["library"]) }, entry),
    );

    const copy = container.querySelector<HTMLElement>('[data-copy-row="/source-b/library.jpg"]')!;
    const button = within(copy).getByRole<HTMLButtonElement>("button", { name: /^Keep/ });
    expect(button.disabled).toBe(true);
    expect(within(copy).getByText(/already stays where it is/)).toBeTruthy();

    fireEvent.keyDown(copy, { key: "2" });
    expect(onKeep).not.toHaveBeenCalled();
    fireEvent.keyDown(copy, { key: "1" });
    expect(onKeep).toHaveBeenCalledWith("library", "/source-a/library.jpg");
    expect(folderKeeper(entry, "/source-b")).toBeNull();
    expect(folderKeeper(entry, "/source-a")).toBe("/source-a/library.jpg");
  });
});
