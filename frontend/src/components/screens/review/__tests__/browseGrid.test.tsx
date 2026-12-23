// @vitest-environment jsdom

/** The grid draws only the rows near the viewport, and never drops the focused one. */

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { BrowsePane, type ViewMode } from "@/components/screens/review/BrowsePane";
import { I18nProvider } from "@/i18n/I18nContext";
import type { BrowseEntry } from "@/lib/reviewBrowse";
import type { ReviewRow } from "@/lib/reviewRows";

vi.mock("@/components/ui/thumbnail", () => ({ Thumbnail: () => null }));

afterEach(cleanup);

const FILES = 5_000;

function file(index: number): BrowseEntry {
  const name = `IMG_${String(index).padStart(5, "0")}.jpg`;
  return {
    kind: "file",
    key: `file:${name}`,
    folder: "2024",
    row: {
      source: `/in/${name}`,
      name,
      folder: "/in",
      destination: `/out/2024/${name}`,
      status: "organize",
      flags: [],
      tags: [],
      companionCount: 0,
      reason: { key: "review.reason.organize", params: {} },
      setAsideCategory: null,
    } as unknown as ReviewRow,
  };
}

const entries = Array.from({ length: FILES }, (_, index) => file(index));
const noop = () => undefined;

function renderPane(view: ViewMode) {
  render(
    <I18nProvider initialLocale="en">
      <BrowsePane
        entries={entries}
        view={view}
        selectedPath="2024"
        onSelectPath={noop}
        folderLabel={(_, name) => name}
        selected={new Set()}
        selectedSetIds={new Set()}
        expandedSets={new Set()}
        onToggleSet={noop}
        onToggleSetSelection={noop}
        onToggle={noop}
        sort="name"
        onOpenDetail={noop}
        onEnlarge={noop}
        onResolveSet={noop}
        onKeep={noop}
        onKeepAll={noop}
        onCompare={noop}
        destinationRoot="/out"
      />
    </I18nProvider>,
  );
  const scroller = screen.getByRole("group", { name: /./ });
  const names = () =>
    screen
      .getAllByRole("checkbox")
      .map((box) => /IMG_\d+/.exec(box.getAttribute("aria-label") ?? "")?.[0]);
  const scrollTo = (top: number) => {
    scroller.scrollTop = top;
    fireEvent.scroll(scroller);
  };
  return { names, scrollTo };
}

it("renders a bounded part of a large folder, and all of it by scrolling", () => {
  const { names, scrollTo } = renderPane("grid");
  expect(names()[0]).toBe("IMG_00000");
  expect(names().length).toBeLessThan(60);

  scrollTo(10_000_000);
  expect(names().pop()).toBe(`IMG_0${FILES - 1}`);
  expect(names().length).toBeLessThan(60);
});

it.each(["grid", "list"] as const)(
  "keeps the focused file and its neighbours in the %s while it is scrolled away",
  (view) => {
    const { names, scrollTo } = renderPane(view);
    const focused = screen.getAllByRole("checkbox")[1];
    act(() => focused.focus());
    scrollTo(100_000);
    expect(document.activeElement).toBe(focused);
    // Tab goes on with the next file, not with whatever is on screen.
    expect(names().slice(0, 3)).toEqual(["IMG_00000", "IMG_00001", "IMG_00002"]);
    expect(names().length).toBeLessThan(70);

    act(() => focused.blur());
    expect(names()).not.toContain("IMG_00001");
  },
);
