// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { HistoryPanel } from "@/components/HistoryPanel";
import { I18nProvider, translate } from "@/i18n/I18nContext";

const listReports = vi.hoisted(() => vi.fn());
vi.mock("@/services/api", () => ({ api: { listReports } }));

const run = (id: string, source: string) => ({
  id,
  execution_date: "2026-08-09T10:01:00Z",
  finished_at: null,
  outcome: "completed",
  run_mode: "organize",
  source_path: source,
  source_roots: [],
  dest_path: "/sorted",
  duration_seconds: 1,
  files_sorted: 0,
  duplicates_found: 0,
  future_dates: 0,
  unknown_dates: 0,
  corrupted_files: 0,
  junk_files: 0,
  files_skipped: 0,
  already_in_destination: 0,
  files_failed: 0,
  incomplete_units: 0,
  unmatched_companions: 0,
  remaining_files: 0,
  counts: { sorted: 0, duplicates: 0, quarantined: 0, skipped: 0, attention: 0 },
});

function field(): HTMLInputElement {
  return screen.getByLabelText(translate("en", "history.searchLabel"));
}

beforeEach(() => {
  // 25 runs on the server; only the oldest one, on page three, came from the phone.
  listReports.mockReset().mockImplementation(async (limit: number, offset: number, search = "") => {
    const all = Array.from({ length: 25 }, (_, i) => run(`run-${i}`, i === 24 ? "/phone" : "/cam"));
    const matches = all.filter((item) => item.source_path.includes(search));
    return { operations: matches.slice(offset, offset + limit), total: matches.length };
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <I18nProvider initialLocale="en">
        <HistoryPanel />
      </I18nProvider>
    </QueryClientProvider>,
  );
});

afterEach(cleanup);

it("finds a run that is not on the loaded page and restarts paging", async () => {
  await screen.findAllByText("cam → sorted");
  fireEvent.click(screen.getByText(translate("en", "history.next")));
  await waitFor(() => expect(listReports).toHaveBeenCalledWith(10, 10, "", {}));

  const input = field();
  fireEvent.change(input, { target: { value: " phone " } });

  expect(await screen.findByText("phone → sorted")).toBeTruthy();
  expect(listReports).toHaveBeenLastCalledWith(10, 0, "phone", {});
  expect(field()).toBe(input);
});

it("keeps the search field when nothing matches and when the search is cleared again", async () => {
  await screen.findAllByText("cam → sorted");
  const input = field();

  fireEvent.change(input, { target: { value: "nowhere" } });
  expect(await screen.findByText(translate("en", "history.noMatches"))).toBeTruthy();
  expect(screen.queryByText(translate("en", "history.empty"))).toBeNull();

  fireEvent.change(input, { target: { value: "" } });
  await screen.findAllByText("cam → sorted");
  expect(field()).toBe(input);
});

it("filters by result and period from the first page and resets both", async () => {
  await screen.findAllByText("cam → sorted");
  fireEvent.click(screen.getByText(translate("en", "history.next")));
  fireEvent.change(screen.getByLabelText(translate("en", "history.result")), {
    target: { value: "attention" },
  });
  fireEvent.change(screen.getByLabelText(translate("en", "history.period")), {
    target: { value: "30" },
  });
  await waitFor(() =>
    expect(listReports).toHaveBeenLastCalledWith(10, 0, "", { result: "attention", days: 30 }),
  );
  fireEvent.click(screen.getByRole("button", { name: translate("en", "filter.reset") }));
  expect(
    (screen.getByLabelText(translate("en", "history.result")) as HTMLSelectElement).value,
  ).toBe("all");
});
