// @vitest-environment jsdom

import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ToastProvider } from "@/context/ToastContext";
import { useAnalysis } from "@/hooks/useAnalysis";
import { usePreview } from "@/hooks/usePreview";
import { useSorting } from "@/hooks/useSorting";
import { I18nProvider } from "@/i18n/I18nContext";
import { api } from "@/services/api";

function wrapper() {
  const client = new QueryClient();
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <I18nProvider initialLocale="en">
        <ToastProvider>{children}</ToastProvider>
      </I18nProvider>
    </QueryClientProvider>
  );
}

function status(state: string, result: unknown = null) {
  return {
    task_id: "task",
    status: state,
    progress: null,
    last_event_sequence: 1,
    result,
    error: null,
    failure: null,
  } as never;
}

const unknownTask = Object.assign(new Error("404"), {
  response: { status: 404, data: { error: "Task not found" } },
});

/** In steps, because React renders and starts the next query only when `act` ends. */
async function advance(ms: number) {
  for (let elapsed = 0; elapsed <= ms; elapsed += 250) {
    await act(async () => void (await vi.advanceTimersByTimeAsync(250)));
  }
}

let release: ReturnType<typeof vi.fn<() => void>>;

beforeEach(() => {
  vi.useFakeTimers();
  const memory = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => memory.get(key) ?? null,
    setItem: (key: string, value: string) => memory.set(key, value),
    removeItem: (key: string) => memory.delete(key),
    key: (index: number) => [...memory.keys()][index] ?? null,
    get length() {
      return memory.size;
    },
  });
  release = vi.fn();
  vi.spyOn(api, "beginOperation").mockReturnValue(release);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const operations = [
  {
    name: "analysis",
    poll: "getAnalysisStatus" as const,
    render: () => {
      vi.spyOn(api, "startAnalysis").mockResolvedValue("task");
      const hook = renderHook(() => useAnalysis(), { wrapper: wrapper() });
      return {
        start: () => void hook.result.current.runAnalysis(),
        read: () => ({
          running: hook.result.current.loading,
          lost: hook.result.current.connectionLost,
          error: hook.result.current.error?.message ?? null,
          done: hook.result.current.result !== null,
        }),
      };
    },
  },
  {
    name: "preview",
    poll: "getPreviewStatus" as const,
    render: () => {
      vi.spyOn(api, "startPreview").mockResolvedValue("task");
      const hook = renderHook(() => usePreview(), { wrapper: wrapper() });
      return {
        start: () => void hook.result.current.generatePreview(),
        read: () => ({
          running: hook.result.current.loading,
          lost: hook.result.current.connectionLost,
          error: hook.result.current.error?.message ?? null,
          done: hook.result.current.result !== null,
        }),
      };
    },
  },
  {
    name: "run",
    poll: "getSortStatus" as const,
    render: () => {
      vi.spyOn(api, "startSort").mockResolvedValue("task");
      vi.spyOn(api, "getReport").mockResolvedValue({ operation_id: "op" } as never);
      const hook = renderHook(() => useSorting(), { wrapper: wrapper() });
      return {
        start: () => void hook.result.current.startSorting(),
        read: () => ({
          running: hook.result.current.status === "running",
          lost: hook.result.current.connectionLost,
          error: hook.result.current.error,
          done: hook.result.current.report !== null,
        }),
      };
    },
  },
];

describe.each(operations)("a lost connection during a $name", ({ poll, render }) => {
  it("keeps the task, asks less often, and picks up the result", async () => {
    let answer: () => unknown = () => status("running");
    const polled = vi.spyOn(api, poll).mockImplementation((async () => answer()) as never);
    const operation = render();
    await advance(0);
    act(() => operation.start());
    await advance(2_000);
    expect(operation.read()).toEqual({ running: true, lost: false, error: null, done: false });

    answer = () => {
      throw new Error("timeout of 30000ms exceeded");
    };
    const before = polled.mock.calls.length;
    await advance(60_000);
    expect(operation.read()).toEqual({ running: true, lost: true, error: null, done: false });
    expect(release).not.toHaveBeenCalled();
    const asked = polled.mock.calls.length - before;
    expect(asked).toBeGreaterThan(5);
    expect(asked).toBeLessThan(15);

    answer = () => status("completed", { operation_id: "op", plan_id: "p" });
    await advance(12_000);
    expect(operation.read()).toEqual({ running: false, lost: false, error: null, done: true });
    expect(release).toHaveBeenCalled();
  });

  it("ends when the backend answers that it does not know the task", async () => {
    vi.spyOn(api, poll).mockRejectedValue(unknownTask);
    const operation = render();
    await advance(0);
    act(() => operation.start());
    await advance(2_000);
    expect(operation.read()).toEqual({
      running: false,
      lost: false,
      error: "Task not found",
      done: false,
    });
  });
});

describe("the report of a finished run", () => {
  async function finishedRun() {
    vi.spyOn(api, "startSort").mockResolvedValue("task");
    // The same answer every time, as a finished task gives.
    vi.spyOn(api, "getSortStatus").mockImplementation(async () =>
      status("completed", { operation_id: "op", sorted: 1, failed: 0 }),
    );
    const hook = renderHook(() => useSorting(), { wrapper: wrapper() });
    await act(async () => void (await hook.result.current.startSorting()));
    return hook;
  }

  it("is fetched again after a long outage", async () => {
    let failures = 5;
    vi.spyOn(api, "getReport").mockImplementation(async () => {
      if (failures-- > 0) throw new Error("busy");
      return { operation_id: "op" } as never;
    });
    const { result } = await finishedRun();
    await advance(5_000);
    expect(result.current.reportLoading).toBe(true);
    await advance(30_000);
    expect(result.current.report).toEqual({ operation_id: "op" });
    expect(result.current.reportLoading).toBe(false);
  });

  it("stops loading after bounded attempts and can be retried", async () => {
    const report = vi.spyOn(api, "getReport").mockRejectedValue(new Error("busy"));
    const { result } = await finishedRun();
    await advance(120_000);
    expect(result.current.status).toBe("completed");
    expect(result.current.reportLoading).toBe(false);
    expect(result.current.error).toMatch(/report could not be loaded/i);
    expect(report).toHaveBeenCalledTimes(6);

    report.mockResolvedValue({ operation_id: "op" } as never);
    act(() => result.current.retryReport());
    await advance(100);
    expect(result.current.report).toEqual({ operation_id: "op" });
    expect(result.current.error).toBeNull();
  });
});
