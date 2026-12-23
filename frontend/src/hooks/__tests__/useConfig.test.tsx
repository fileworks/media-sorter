// @vitest-environment jsdom

import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { useConfig } from "@/hooks/useConfig";
import { I18nProvider } from "@/i18n/I18nContext";
import { api } from "@/services/api";
import type { Config } from "@/types/api";

afterEach(() => vi.restoreAllMocks());

const refusal = () =>
  Object.assign(new Error("422"), { response: { status: 422, data: { error: "Not valid" } } });

async function renderConfig() {
  let stored = {
    exclude_patterns: ["a"],
    rename: false,
    max_file_size_mb: null,
  } as unknown as Config;
  vi.spyOn(api, "getConfig").mockImplementation(async () => stored);
  const save = vi.spyOn(api, "saveConfig").mockImplementation(async (patch) => {
    stored = { ...stored, ...patch };
    return stored;
  });
  const validate = vi
    .spyOn(api, "validateConfig")
    .mockImplementation(
      async () =>
        ({ errors: stored.rename ? [{ message: "bad name" }] : [], warnings: [] }) as never,
    );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <I18nProvider initialLocale="en">{children}</I18nProvider>
    </QueryClientProvider>
  );
  const { result } = renderHook(() => useConfig(), { wrapper });
  await waitFor(() => expect(result.current.config).toBeDefined());
  return { result, save, validate, read: () => stored };
}

it("does not lose the first of two quick edits to a list", async () => {
  const { result, read } = await renderConfig();
  for (const pattern of ["b", "c"]) {
    act(() =>
      result.current.updateConfig({
        exclude_patterns: [...result.current.config!.exclude_patterns, pattern],
      }),
    );
  }
  await act(async () => void (await result.current.settleConfig()));
  expect(read().exclude_patterns).toEqual(["a", "b", "c"]);
});

it("keeps showing a refused change and its error after another change is saved", async () => {
  const { result, save } = await renderConfig();
  save.mockRejectedValueOnce(refusal());
  act(() => result.current.updateConfig({ max_file_size_mb: 7 }));
  await waitFor(() => expect(result.current.saveError).not.toBeNull());
  act(() => result.current.updateConfig({ sort: false }));
  await waitFor(() => expect(result.current.config).toMatchObject({ sort: false }));
  await waitFor(() => expect(result.current.isSaving).toBe(false));
  expect(result.current.config!.max_file_size_mb).toBe(7);
  expect(result.current.saveError).not.toBeNull();

  act(() => result.current.retrySave());
  await waitFor(() => expect(result.current.saveError).toBeNull());
  expect(save).toHaveBeenLastCalledWith({ max_file_size_mb: 7 });
});

it("settles with what validation says about the saved change", async () => {
  const { result } = await renderConfig();
  await waitFor(() => expect(api.validateConfig).toHaveBeenCalled());
  act(() => result.current.updateConfig({ rename: true }));
  let issues: unknown;
  await act(async () => void (issues = await result.current.settleConfig()));
  expect(issues).toEqual([{ message: "bad name" }]);
});

it("does not settle while a change cannot be saved or checked", async () => {
  const { result, save, validate } = await renderConfig();
  save.mockRejectedValue(refusal());
  act(() => result.current.updateConfig({ max_file_size_mb: 7 }));
  let issues: unknown = "unset";
  await act(async () => void (issues = await result.current.settleConfig()));
  expect(issues).toBeNull();

  save.mockResolvedValue({} as Config);
  validate.mockRejectedValue(refusal());
  await act(async () => void (issues = await result.current.settleConfig()));
  expect(issues).toBeNull();
});
