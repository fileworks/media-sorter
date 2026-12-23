// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { ExecutePreflight } from "@/components/OperationCenter";
import { StageFooter } from "@/components/shell/StageFooter";
import type { StageNav } from "@/components/StageShell";
import { I18nProvider, translate } from "@/i18n/I18nContext";
import { preflight, type PreflightInput } from "@/lib/operationCenter";

afterEach(cleanup);

const input: PreflightInput = {
  impactState: "ready",
  actionableGroups: 1,
  quarantineCount: 0,
  quarantineBytes: 0,
  copyCount: 1,
  moveCount: 0,
  skipCount: 0,
  referenceFolders: 0,
  sourceMutations: 0,
  acknowledgedSourceMutations: true,
  unresolvedFiles: 0,
  freeBytes: 1,
  requiredBytes: 2048,
  conversionWithoutOriginals: 0,
  companionsLeftInPlace: 0,
  embeddedTagCount: 0,
};

describe("preflight blocker presentation", () => {
  it.each(["en", "de"] as const)("shows the actual capacity blocker in %s", (locale) => {
    render(
      <I18nProvider initialLocale={locale}>
        <ExecutePreflight input={input} onAcknowledge={() => {}} />
      </I18nProvider>,
    );

    expect(screen.getByRole("alert").textContent).toContain(
      translate(locale, "preflight.blocking.space", { required: "2.0 KB", available: "1 B" }),
    );
    expect(
      screen.queryByText(/interrupted operation|Nothing was lost|timestamp precision/i),
    ).toBeNull();
  });

  it("keeps the start button from starting", () => {
    const onStart = vi.fn();
    const footer = (free: number) => (
      <I18nProvider initialLocale="en">
        <StageFooter
          stage="execute"
          nav={{} as StageNav}
          analysis={null}
          busy={false}
          previewReady={{ ok: true, reason: null }}
          onPreview={() => {}}
          run={{
            label: "Start copying",
            ok: preflight({ ...input, freeBytes: free }).executable,
            reason: "See above",
            onStart,
          }}
        />
      </I18nProvider>
    );
    const { rerender } = render(footer(1));
    fireEvent.click(screen.getByRole("button", { name: "Start copying" }));
    expect(onStart).not.toHaveBeenCalled();
    rerender(footer(1_000_000));
    fireEvent.click(screen.getByRole("button", { name: "Start copying" }));
    expect(onStart).toHaveBeenCalledOnce();
  });
});
