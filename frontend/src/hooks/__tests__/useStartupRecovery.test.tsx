// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RecoveryNotices } from "@/components/RecoveryBanner";
import { useStartupRecovery } from "@/hooks/useStartupRecovery";
import { I18nProvider } from "@/i18n/I18nContext";
import type { RecoveryOperation } from "@/lib/startupRecovery";
import { api, type DiagnosticsResponse } from "@/services/api";

vi.mock("@/context/toast-context", () => ({ useToast: () => ({ toast: vi.fn() }) }));

function answer(
  recovery: DiagnosticsResponse["recovery"],
  operations: RecoveryOperation[] = [],
): DiagnosticsResponse {
  return { recovery, recovery_operations: operations } as unknown as DiagnosticsResponse;
}

const FAILED = answer({ state: "failed", blocks_mutations: true });
const COMPLETED = answer({ state: "completed", blocks_mutations: false });
const PASSED = answer({ state: "failed", blocks_mutations: false });

function Probe() {
  const recovery = useStartupRecovery(true);
  return (
    <>
      <output>{recovery.workBlocked ? `blocked: ${recovery.recoveryReason}` : "free"}</output>
      <RecoveryNotices recovery={recovery} onOpenReport={() => {}} />
    </>
  );
}

function show(locale: "en" | "de" = "en") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLocale={locale}>
        <Probe />
      </I18nProvider>
    </QueryClientProvider>,
  );
}

const diagnostics = vi.spyOn(api, "diagnostics");
const retry = vi.spyOn(api, "retryRecovery").mockResolvedValue();
const goOn = vi.spyOn(api, "continueWithoutRecovery").mockResolvedValue();

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("a startup check that failed", () => {
  it("blocks new work, says so and can be repeated", async () => {
    diagnostics.mockResolvedValueOnce(FAILED).mockResolvedValue(COMPLETED);
    show();

    const button = await screen.findByRole("button", { name: "Check again" });
    expect(
      screen.getByText("blocked: MediaSorter could not check for interrupted runs"),
    ).toBeTruthy();
    fireEvent.click(button);

    await waitFor(() => expect(screen.getByText("free")).toBeTruthy());
    expect(retry).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("can be passed when it keeps failing", async () => {
    diagnostics.mockResolvedValueOnce(FAILED).mockResolvedValue(PASSED);
    show("de");

    fireEvent.click(await screen.findByRole("button", { name: "Ohne Prüfung fortfahren" }));

    await waitFor(() => expect(screen.getByText("free")).toBeTruthy());
    expect(goOn).toHaveBeenCalledOnce();
    expect(retry).not.toHaveBeenCalled();
  });
});

it("lets the person confirm a run whose files are all verified", async () => {
  const acknowledge = vi.spyOn(api, "acknowledgeRecovery").mockResolvedValue();
  const kept: RecoveryOperation = {
    operation_id: "op1",
    started_at: "2026-12-23T10:00:00Z",
    state: "reconciliation_required",
    reason: "needs_decision",
    artifacts: [
      { action_id: "a:source", kind: "original", path: "/a", verified: true, redundant: true },
      { action_id: "a:destination", kind: "result", path: "/b", verified: true, redundant: true },
    ],
  };
  diagnostics
    .mockResolvedValueOnce(answer(COMPLETED.recovery, [kept]))
    .mockResolvedValue(COMPLETED);
  show();

  fireEvent.click(await screen.findByRole("button", { name: "I have checked this" }));

  await waitFor(() => expect(screen.queryByRole("button")).toBeNull());
  expect(acknowledge).toHaveBeenCalledWith("op1");
});
