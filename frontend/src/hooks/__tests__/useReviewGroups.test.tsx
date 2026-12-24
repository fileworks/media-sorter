// @vitest-environment jsdom

import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useReviewGroups } from "@/hooks/useReviewGroups";
import { api, type ReviewGroup } from "@/services/api";

const crossScopeGroup = {
  group_id: "exact-cross-scope",
  kind: "exact",
  members: [{ observed_path: "/phone/only.jpg" }, { observed_path: "/camera/reference.jpg" }],
} as unknown as ReviewGroup;

const ASKED = { kinds: ["exact", "similar"], planId: "plan-1" } as const;

describe("useReviewGroups", () => {
  afterEach(() => vi.restoreAllMocks());

  it("fetches full catalog groups so skipped-source copies remain disclosed", async () => {
    const list = vi.spyOn(api, "listReviewGroups").mockImplementation(async (kind) => ({
      groups: kind === "exact" ? [crossScopeGroup] : [],
      next_cursor: null,
      truncated: false,
      partial_index: false,
      kind: kind ?? "exact",
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result } = renderHook(
      () => useReviewGroups(new Set(["/phone/only.jpg"]), new Set(), ASKED),
      {
        wrapper,
      },
    );

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.tally?.outOfScope).toBe(1);
    expect(list).toHaveBeenCalledWith("exact", { limit: 500, cursor: null });
    expect(list).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ excludedRoots: expect.anything() }),
    );
  });

  it("asks only for the kinds the settings look for, and again for another plan", async () => {
    const list = vi.spyOn(api, "listReviewGroups").mockImplementation(async (kind) => ({
      groups: kind === "burst" ? [crossScopeGroup] : [],
      next_cursor: null,
      truncated: false,
      partial_index: false,
      kind: kind ?? "exact",
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result, rerender } = renderHook(
      ({ planId }) => useReviewGroups(new Set(), new Set(), { kinds: ["burst"], planId }),
      { wrapper, initialProps: { planId: "plan-1" } },
    );
    await waitFor(() => expect(result.current.groups).toHaveLength(1));
    expect(list.mock.calls.map(([kind]) => kind)).toEqual(["burst"]);

    // Sets of the plan before must not stand in while the new ones load.
    rerender({ planId: "plan-2" });
    expect(result.current.isLoading).toBe(true);
    expect(result.current.groups).toEqual([]);
    await waitFor(() => expect(result.current.isLoading).toBe(false));
  });

  it("asks for nothing when no duplicates are looked for", () => {
    const list = vi.spyOn(api, "listReviewGroups");
    const client = new QueryClient();
    const { result } = renderHook(
      () => useReviewGroups(new Set(), new Set(), { kinds: [], planId: "plan-1" }),
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    expect(list).not.toHaveBeenCalled();
    expect(result.current.isLoading).toBe(false);
  });

  /**
   * `P2-DEDUP-D7`. The list used to stop after one page and look finished, so a
   * tally drawn from it described the first 200 stacks while claiming to
   * describe the library.
   */
  describe("paging", () => {
    function wrapper() {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      return ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      );
    }

    function pageOf(ids: string[], cursor: string | null) {
      return {
        groups: ids.map(
          (id) =>
            ({
              group_id: id,
              kind: "exact",
              members: [{ observed_path: `/in/${id}-a.jpg` }, { observed_path: `/in/${id}-b.jpg` }],
            }) as unknown as ReviewGroup,
        ),
        next_cursor: cursor,
        truncated: cursor !== null,
        partial_index: false,
        kind: "exact",
      };
    }

    it("follows the cursor to the end of the list", async () => {
      const pages = [pageOf(["a", "b"], "cursor-1"), pageOf(["c"], null)];
      let call = 0;
      vi.spyOn(api, "listReviewGroups").mockImplementation(async (kind) => {
        if (kind !== "exact") return pageOf([], null);
        const page = pages[Math.min(call, pages.length - 1)];
        call += 1;
        return page;
      });

      const { result } = renderHook(() => useReviewGroups(new Set(), new Set(), ASKED), {
        wrapper: wrapper(),
      });

      await waitFor(() => expect(result.current.isLoading).toBe(false));
      expect(result.current.groups.map((group) => group.group_id)).toEqual(["a", "b", "c"]);
      expect(result.current.truncated).toBe(false);
    });

    it("passes the cursor it was given back to the server", async () => {
      const list = vi.spyOn(api, "listReviewGroups").mockImplementation(async (kind) => {
        if (kind !== "exact") return pageOf([], null);
        return list.mock.calls.filter(([k]) => k === "exact").length === 1
          ? pageOf(["a"], "cursor-1")
          : pageOf(["b"], null);
      });

      const { result } = renderHook(() => useReviewGroups(new Set(), new Set(), ASKED), {
        wrapper: wrapper(),
      });

      await waitFor(() => expect(result.current.isLoading).toBe(false));
      expect(list).toHaveBeenCalledWith("exact", { limit: 500, cursor: "cursor-1" });
    });

    it("stops at the page bound and says the list is not the whole library", async () => {
      vi.spyOn(api, "listReviewGroups").mockImplementation(async (kind) =>
        kind === "exact" ? pageOf(["endless"], "always-more") : pageOf([], null),
      );

      const { result } = renderHook(() => useReviewGroups(new Set(), new Set(), ASKED), {
        wrapper: wrapper(),
      });

      await waitFor(() => expect(result.current.isLoading).toBe(false));
      expect(result.current.truncated).toBe(true);
    });

    it("keeps the tally and the list in agreement past one page", async () => {
      const first = Array.from({ length: 200 }, (_unused, index) => `g${index}`);
      const second = Array.from({ length: 60 }, (_unused, index) => `g${200 + index}`);
      let call = 0;
      vi.spyOn(api, "listReviewGroups").mockImplementation(async (kind) => {
        if (kind !== "exact") return pageOf([], null);
        call += 1;
        return call === 1 ? pageOf(first, "cursor-1") : pageOf(second, null);
      });

      // `sets` counts sets this run acts on, so the scope has to contain them.
      const inScope = new Set(
        [...first, ...second].flatMap((id) => [`/in/${id}-a.jpg`, `/in/${id}-b.jpg`]),
      );

      const { result } = renderHook(() => useReviewGroups(inScope, new Set(), ASKED), {
        wrapper: wrapper(),
      });

      await waitFor(() => expect(result.current.isLoading).toBe(false));
      expect(result.current.groups).toHaveLength(260);
      // The tally is drawn from the same groups, so past one page it counts the
      // library rather than the first page of it.
      expect(result.current.tally?.sets).toBe(260);
      expect(result.current.truncated).toBe(false);
    });
  });
});
