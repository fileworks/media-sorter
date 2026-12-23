// @vitest-environment jsdom

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, within } from "@testing-library/react";
import axe from "axe-core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";
import type { PreviewResult } from "@/types/api";
import { comparableFromMember, type GroupMember } from "@/lib/reviewWorkbench";

import { CompareModal } from "@/components/screens/review/CompareModal";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ConfigureScreen } from "@/components/screens/ConfigureScreen";
import { FolderBrowserDialog } from "@/components/FolderBrowserDialog";
import { ResetDialog } from "@/components/config/ResetDialog";
import { ReviewScreen } from "@/components/screens/ReviewScreen";
import { ExecutePreflight } from "@/components/OperationCenter";
import { ExecuteScreen } from "@/components/screens/ExecuteScreen";
import { RunLog } from "@/components/screens/RunLog";
import { DestinationTree } from "@/components/screens/review/DestinationTree";
import { destinationTree } from "@/lib/reviewPlan";
import { RecipeScreen } from "@/components/screens/RecipeScreen";
import { SourcesScreen } from "@/components/screens/SourcesScreen";
import { StageShell } from "@/components/StageShell";
import { StateView } from "@/components/StateView";
import { TEST_CONFIG } from "@/lib/__tests__/configFixture";
import { I18nProvider, translate, type Locale } from "@/i18n/I18nContext";
import { type StageState } from "@/lib/stageModel";
import { api } from "@/services/api";

const ACCESSIBILITY_CONFIG = TEST_CONFIG;

const SOURCES_PROPS = {
  cards: [],
  excludedForRun: [],
  analysis: null,
  config: ACCESSIBILITY_CONFIG,
  savedRecipes: [],
  onChange: () => undefined,
  onExcludeForRun: () => undefined,
  onAddFolder: () => undefined,
  onChangeFolder: () => undefined,
  onRemove: () => undefined,
  onApplyConfig: () => undefined,
  onDeleteRecipe: () => undefined,
};

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.spyOn(api, "listReviewGroups").mockResolvedValue({
    groups: [],
    next_cursor: null,
    truncated: false,
    partial_index: false,
    kind: "exact",
  });
  vi.spyOn(api, "savePlanReviewState").mockImplementation(async (_planId, state) => state);
  vi.spyOn(api, "getConfig").mockResolvedValue(ACCESSIBILITY_CONFIG);
  vi.spyOn(api, "validateConfig").mockResolvedValue({
    valid: true,
    errors: [],
    warnings: [],
  });
  vi.spyOn(api, "getConfigSections").mockResolvedValue([]);
  vi.spyOn(api, "getConfigDefaults").mockResolvedValue(ACCESSIBILITY_CONFIG);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function expectNoViolations(container: HTMLElement): Promise<void> {
  const result = await axe.run(container, {
    rules: {
      // jsdom cannot render layout or icon-font ligatures. Both rules run in
      // the Playwright suite, where canvas and computed pixels are available.
      "color-contrast": { enabled: false },
      "label-content-name-mismatch": { enabled: false },
    },
  });
  expect(
    result.violations.map((violation) => ({
      id: violation.id,
      targets: violation.nodes.map((node) => node.target),
    })),
  ).toEqual([]);
  expectKeyboardReachable(container);
}

function expectKeyboardReachable(container: HTMLElement): void {
  const controls = [
    ...container.querySelectorAll<HTMLElement>(
      "button, input, select, textarea, a[href], [tabindex], [role='option']",
    ),
  ].filter(
    (element) =>
      !element.matches(":disabled") &&
      element.getAttribute("aria-hidden") !== "true" &&
      element.tabIndex >= 0,
  );

  for (const control of controls) {
    control.focus();
    expect(document.activeElement).toBe(control);

    // Native controls keep the browser outline. Any component that suppresses
    // it must provide an explicit Tailwind focus/focus-visible replacement.
    const classes = control.className;
    if (typeof classes === "string" && classes.includes("outline-none")) {
      expect(classes).toMatch(/focus(?:-visible)?:/);
    }
  }
}

/**
 * Both themes, for real: the palette is a `dark` class on the document root, so
 * a component that hard-codes a colour instead of using a token renders
 * identically in both and a component that branches on the theme renders twice.
 * jsdom computes no colour, so axe's contrast rule stays off and the token
 * palette is what carries that guarantee; what this sweep does catch is a
 * theme-conditional branch that produces broken markup in one of the two.
 */
function useTheme(theme: "light" | "dark") {
  beforeEach(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
  });
  afterEach(() => {
    document.documentElement.classList.remove("dark");
  });
}

function renderWithProviders(element: ReactElement, locale: Locale) {
  const queryClient = new QueryClient({
    // Do not leave React Query's five-minute cache timer alive after the
    // accessibility fixture has been unmounted.
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <I18nProvider initialLocale={locale}>{element}</I18nProvider>
    </QueryClientProvider>,
  );
}

function renderShell(locale: Locale, planExists = false) {
  return renderWithProviders(
    <StageShell
      inputs={{
        rootsReady: true,
        rootsReason: null,
        scanned: true,
        planned: true,
        plannedReason: null,
        duplicateReviewReady: true,
        duplicateReviewReason: null,
        reviewStateDurable: true,
        executionActive: false,
        blocked: false,
        blockedReason: null,
      }}
      stageKey={{
        profileId: "accessibility",
        catalogGeneration: 1,
        planVersion: 1,
        taskId: null,
      }}
      titleBar={(steps) => <header>{steps}</header>}
      planExists={planExists}
      onUnlock={() => undefined}
    >
      {(state: StageState) => (
        <StateView
          variant="empty"
          title={`${translate(locale, `stage.${state.stage}.label`)} · ${translate(
            locale,
            `view.${state.view}`,
          )}`}
        />
      )}
    </StageShell>,
    locale,
  );
}

/** A dry run with one ordinary file, one duplicate stack and one warning. */
const PREVIEW_RESULT = {
  issues: [],
  config_fingerprint: "fp",
  plan_id: "plan-1",
  impact: {
    actionable_groups: 2,
    copy_count: 2,
    move_count: 0,
    quarantine_count: 1,
    quarantine_bytes: 1_000,
    skip_count: 0,
    source_mutations: 0,
    required_bytes: 3_000,
    conversion_without_originals: 0,
    companions_left_in_place: 0,
    embedded_tag_count: 0,
    unresolved_count: 0,
  },
  items: [
    {
      source: "/in/IMG_0001.jpg",
      destination: "/out/2025/07/IMG_0001.jpg",
      extracted_date: "2025-07-14",
      metadata_source: "exif",
      tags: [],
      status: "sort",
      file_size: 1_000,
    },
    {
      source: "/in/IMG_0002.jpg",
      destination: "/out/_duplicates/IMG_0002.jpg",
      extracted_date: "2025-07-14",
      metadata_source: "exif",
      tags: [],
      status: "duplicate",
      file_size: 1_000,
    },
    {
      source: "/in/broken.jpg",
      destination: null,
      extracted_date: null,
      metadata_source: "none",
      tags: [],
      status: "unknown_date",
      file_size: 1_000,
    },
  ],
  stats: {
    total: 3,
    will_sort: 1,
    will_fail: 0,
    will_quarantine_unknown: 1,
    will_quarantine_future: 0,
    will_skip_duplicate: 1,
    will_quarantine_junk: 0,
    will_skip_already_in_destination: 0,
    uncategorized: 0,
  },
} as unknown as PreviewResult;

const COMPARE_MEMBER = (id: string, name: string) =>
  ({
    member_id: id,
    root_id: "input-a",
    role: "input" as const,
    relative_path: name,
    observed_path: `/in/${name}`,
    facts: {
      size_bytes: 1_000,
      modified_at: { known: true, value: 1 },
      captured_at: { known: true, value: "2025-07-14T10:00:00" },
      width: { known: true, value: 4032 },
      height: { known: true, value: 3024 },
      duration_seconds: { known: false, value: null },
      codec: { known: false, value: null },
      media_kind: "image",
    },
    evidence: { confidence: "high" as const },
  }) as unknown as GroupMember;

/**
 * Every dialog the application can open, so axe sees each one rather than only
 * the screens that open them. A dialog is where the focus trap, the labelling
 * and the escape route all live, which makes it the part most worth checking.
 */
const DIALOG_CASES: ReadonlyArray<readonly [string, () => ReactElement]> = [
  [
    "confirmation",
    () => (
      <ConfirmDialog
        open
        title="Go back?"
        description="The computed plan will be discarded."
        confirmLabel="Go back"
        cancelLabel="Cancel"
        onClose={() => undefined}
        onConfirm={() => undefined}
      />
    ),
  ],
  [
    "reset",
    () => (
      <ResetDialog
        open
        title="Reset Sort to defaults"
        destinations={[
          {
            id: "baseline",
            label: "recipe Safe sort",
            rows: [
              {
                key: "copy_instead_of_move",
                setting: "Copy instead of move",
                current: "On",
                result: "Off",
              },
            ],
            patch: { copy_instead_of_move: false },
          },
          {
            id: "defaults",
            label: "the application defaults",
            rows: [],
            patch: {},
            unavailable: "Nothing to do — everything here already matches the defaults.",
          },
        ]}
        onClose={() => undefined}
        onConfirm={() => undefined}
      />
    ),
  ],
  [
    "folder browser",
    () => (
      <FolderBrowserDialog
        open
        initialPath="/"
        requireWritable={false}
        onSelect={() => undefined}
        onClose={() => undefined}
      />
    ),
  ],
  [
    "compare",
    () => (
      <CompareModal
        a={comparableFromMember(COMPARE_MEMBER("m1", "a.jpg"))}
        b={comparableFromMember(COMPARE_MEMBER("m2", "b.jpg"))}
        keeperId="m1"
        setId="set-1"
        onKeep={() => undefined}
        onKeepBoth={() => undefined}
        onClose={() => undefined}
      />
    ),
  ],
  [
    "comparison of three copies",
    () => {
      const members = ["a", "b", "c"].map((name) => ({
        file: comparableFromMember(COMPARE_MEMBER(name, `${name}.jpg`)),
        letter: name.toUpperCase(),
      }));
      return (
        <CompareModal
          a={members[0].file}
          b={members[2].file}
          letterA="A"
          letterB="C"
          keeperId={null}
          setId="set-1"
          setMemberCount={3}
          onKeep={() => undefined}
          onKeepBoth={() => undefined}
          onClose={() => undefined}
          contest={{
            members,
            compared: new Set([members[1].file.path]),
            onBetter: () => undefined,
            onShow: () => undefined,
          }}
        />
      );
    },
  ],
];

const PANEL_CASES: ReadonlyArray<readonly [string, () => ReactElement]> = [
  ["Sources", () => <SourcesScreen {...SOURCES_PROPS} />],
  [
    "destination tree",
    () => (
      <DestinationTree
        root={destinationTree(
          [
            {
              source: "/in/a.jpg",
              destination: "/out/2025/07/a.jpg",
              extracted_date: null,
              metadata_source: "exif",
              tags: [],
              status: "sort",
            },
          ],
          "Sorted",
          { rootPath: "/out" },
        )}
        selectedPath={null}
        onSelect={() => undefined}
        outOfScopeSets={2}
      />
    ),
  ],
  [
    "run in progress",
    () => (
      <ExecuteScreen
        status="running"
        progress={{
          current: 7172,
          total: 11206,
          percentage: 64,
          phase: "sorting",
          estimated_time_remaining_seconds: 540,
          outcomes: { success: 7172, duplicate: 964, junk: 312, name_collision: 3 },
        }}
        outcomes={{ success: 7172, duplicate: 964, junk: 312, name_collision: 3 }}
        error={null}
        config={ACCESSIBILITY_CONFIG}
        onCancel={() => undefined}
        onRetry={() => undefined}
      >
        <RunLog
          entries={[
            {
              timestamp: "2026-08-02T18:42:07Z",
              level: "info",
              message: "Camera/IMG_7204.heic → 2025/07/…jpg · verified",
            },
          ]}
          running
        />
      </ExecuteScreen>
    ),
  ],
  [
    "execute preflight",
    () => (
      <ExecutePreflight
        input={{
          impactState: "ready",
          actionableGroups: 1,
          quarantineCount: 0,
          quarantineBytes: 0,
          copyCount: 1,
          moveCount: 0,
          skipCount: 0,
          referenceFolders: 0,
          sourceMutations: 0,
          acknowledgedSourceMutations: false,
          unresolvedFiles: 0,
          freeBytes: null,
          requiredBytes: 1,
          conversionWithoutOriginals: 0,
          companionsLeftInPlace: 0,
          embeddedTagCount: 0,
        }}
        onAcknowledge={() => undefined}
      />
    ),
  ],
];

describe.each(["light", "dark"] as const)("in the %s theme", (theme) => {
  useTheme(theme);

  describe.each(["en", "de"] as const)("every dialog in %s", (locale) => {
    it.each(DIALOG_CASES)("%s has no automated violations", async (_name, makeDialog) => {
      const rendered = renderWithProviders(makeDialog(), locale);
      // A dialog is portalled to the body, so the render container is empty and
      // the sweep has to look at the document.
      await expectNoViolations(document.body);
      rendered.unmount();
    });
  });

  it("covers both halves of Review, the one screen every dialog is opened from", async () => {
    const rendered = renderWithProviders(
      <ReviewScreen
        result={PREVIEW_RESULT}
        config={ACCESSIBILITY_CONFIG}
        onOpenSetting={() => undefined}
        onRerunPreview={() => undefined}
      />,
      "en",
    );

    for (const mode of ["resolve", "browse"] as const) {
      fireEvent.click(
        await within(rendered.container).findByRole("tab", {
          name: new RegExp(`^${translate("en", `review.mode.${mode}`)}`),
        }),
      );
      await expectNoViolations(rendered.container);
    }
    expect(
      within(rendered.container).getByRole("group", { name: translate("en", "review.items") }),
    ).toBeTruthy();
  });

  it("gives every screen at most one primary action", async () => {
    // The primary is the one thing a screen exists for. Two of them is two
    // answers to "what do I do here", which is none.
    for (const makeScreen of [
      () => <SourcesScreen {...SOURCES_PROPS} />,
      () => (
        <ReviewScreen
          result={PREVIEW_RESULT}
          config={ACCESSIBILITY_CONFIG}
          onOpenSetting={() => undefined}
          onRerunPreview={() => undefined}
        />
      ),
    ]) {
      const rendered = renderWithProviders(makeScreen(), "en");
      const primaries = [...rendered.container.querySelectorAll("button")].filter((button) =>
        /(^|\s)bg-primary(\s|$)/.test(button.className),
      );
      expect(primaries.map((button) => button.textContent)).toHaveLength(
        primaries.length > 1 ? 1 : primaries.length,
      );
      rendered.unmount();
    }
  });
});

describe.each(["en", "de"] as const)("WCAG structure in %s", (locale) => {
  it("offers one entry point for sources and one for the destination", () => {
    const rendered = renderWithProviders(<SourcesScreen {...SOURCES_PROPS} />, locale);

    // Every folder that is read shares one section; its role is chosen on the
    // folder. The destination remains its own write boundary.
    for (const role of ["input", "destination"] as const) {
      expect(
        within(rendered.container).getAllByText(translate(locale, `sources.empty.${role}`)),
      ).toHaveLength(1);
    }
    expect(rendered.container.querySelector("#sources-references")).toBeNull();
  });

  it("has no automated violations in the navigation shell", async () => {
    const rendered = renderShell(locale);
    await expectNoViolations(rendered.container);

    for (const stage of ["configure", "review", "execute"] as const) {
      fireEvent.click(
        within(rendered.container).getByRole("button", {
          name: (name) => name.includes(translate(locale, `stage.${stage}.label`)),
        }),
      );
      await expectNoViolations(rendered.container);
    }
  });

  it("keeps the lock banner and its action reachable while the stages are locked", async () => {
    const rendered = renderShell(locale, true);

    // Standing on a locked stage: the banner explains, and its action is the
    // one control the inert region does not swallow.
    const unlock = within(rendered.container).getByRole("button", {
      name: translate(locale, "stage.locked.action"),
    });
    expect(unlock.closest("[inert]")).toBeNull();
    unlock.focus();
    expect(document.activeElement).toBe(unlock);

    await expectNoViolations(rendered.container);
  });

  it("has no automated violations on the recipe stage", async () => {
    const rendered = renderWithProviders(
      <RecipeScreen
        config={ACCESSIBILITY_CONFIG}
        savedRecipes={[]}
        onApply={() => undefined}
        onDelete={() => undefined}
        onOpenSetting={() => undefined}
      />,
      locale,
    );

    await expectNoViolations(rendered.container);
  });

  it("covers the configuration surface, rail and all three groups", async () => {
    const rendered = renderWithProviders(
      <ConfigureScreen
        onSaveConfig={() => undefined}
        onSaveRecipe={async () => undefined}
        savedRecipes={[]}
        onEditRecipe={() => undefined}
      />,
      locale,
    );

    // Every group renders at once, so one pass covers all of them.
    for (const group of ["sort", "clean", "enrich"] as const) {
      await within(rendered.container).findByRole("heading", {
        name: translate(locale, `config.group.${group}.label`),
      });
    }
    await expectNoViolations(rendered.container);
  });

  describe.each(PANEL_CASES)("%s panel", (_name, makePanel) => {
    it("has no automated violations", async () => {
      const rendered = renderWithProviders(makePanel(), locale);
      await expectNoViolations(rendered.container);
    });
  });
});
