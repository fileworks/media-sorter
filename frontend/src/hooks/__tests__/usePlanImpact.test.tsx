// @vitest-environment jsdom

import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { usePlanImpact, useReviewedItems } from "@/hooks/usePlanImpact";
import { placedItems } from "@/lib/reviewRows";
import { api, type ReviewedPlacement, type ReviewedSet } from "@/services/api";
import type { PreviewItem, PreviewResult } from "@/types/api";

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

const impact = {
  actionable_groups: 1,
  copy_count: 1,
  move_count: 0,
  quarantine_count: 0,
  quarantine_bytes: 0,
  skip_count: 0,
  source_mutations: 0,
  required_bytes: 10,
  conversion_without_originals: 0,
  companions_left_in_place: 0,
  embedded_tag_count: 0,
  unresolved_count: 0,
};

afterEach(() => vi.restoreAllMocks());

describe("usePlanImpact", () => {
  it("refetches when keep-all or the demoted membership changes", async () => {
    const request = vi.spyOn(api, "planImpact").mockResolvedValue(impact);
    const first: ReviewedSet[] = [{ keep: "/a.jpg", demote: ["/b.jpg"] }];
    const distinct: ReviewedSet[] = [{ keep: "/a.jpg", demote: [], keep_all: true }];

    const { rerender } = renderHook(
      ({ sets }: { sets: ReviewedSet[] }) => usePlanImpact("plan", ["root-b", "root-a"], sets),
      { initialProps: { sets: first }, wrapper: wrapper() },
    );
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1));

    rerender({ sets: distinct });
    await waitFor(() => expect(request).toHaveBeenCalledTimes(2));

    rerender({ sets: [{ keep: "/a.jpg", demote: ["/c.jpg", "/b.jpg"] }] });
    await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  });

  it("does not refetch for semantically identical ordering", async () => {
    const request = vi.spyOn(api, "planImpact").mockResolvedValue(impact);
    const { rerender } = renderHook(
      ({ roots, sets }: { roots: string[]; sets: ReviewedSet[] }) =>
        usePlanImpact("plan", roots, sets),
      {
        initialProps: {
          roots: ["root-b", "root-a"],
          sets: [
            { keep: "/z.jpg", demote: ["/z-2.jpg"] },
            { keep: "/a.jpg", demote: ["/c.jpg", "/b.jpg"] },
          ],
        },
        wrapper: wrapper(),
      },
    );
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1));

    rerender({
      roots: ["root-a", "root-b"],
      sets: [
        { keep: "/a.jpg", demote: ["/b.jpg", "/c.jpg"] },
        { keep: "/z.jpg", demote: ["/z-2.jpg"] },
      ],
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(request).toHaveBeenCalledTimes(1);
  });
});

describe("useReviewedItems", () => {
  const item = (source: string, extra: Partial<PreviewItem>) =>
    ({
      source,
      status: "sort",
      companions: [
        {
          source: `${source}.xmp`,
          destination: "/out/old.xmp",
          role: "sidecar",
          status: "attached",
        },
      ],
      ...extra,
    }) as PreviewItem;
  const result = {
    plan_id: "plan",
    items: [
      item("/a.jpg", { destination: "/out/2024/a.webp" }),
      item("/b.jpg", {
        status: "duplicate",
        duplicate_of: "/a.jpg",
        destination: "/out/_copies/b.jpg",
      }),
      item("/c.jpg", { status: "already_in_destination", destination: null }),
    ],
  } as unknown as PreviewResult;

  it("shows the preview's own destinations while nothing was changed", () => {
    const request = vi.spyOn(api, "planPlacements");
    const { result: hook } = renderHook(() => useReviewedItems(result, []), {
      wrapper: wrapper(),
    });
    expect(hook.current).toBe(result.items);
    expect(request).not.toHaveBeenCalled();
  });

  it("shows where the files go after another one was chosen to be kept", async () => {
    const place = (source: string, destination: string, keeper: string | null) =>
      ({ source, destination, keeper }) as ReviewedPlacement;
    vi.spyOn(api, "planPlacements").mockResolvedValue([
      place("/a.jpg", "/out/_copies/a.jpg", "/b.jpg"),
      place("/a.jpg.xmp", "/out/_copies/a.jpg.xmp", null),
      place("/b.jpg", "/out/2024/b.webp", null),
      place("/b.jpg.xmp", "/out/2024/b.webp.xmp", null),
    ]);
    const sets: ReviewedSet[] = [{ keep: "/b.jpg", demote: ["/a.jpg"] }];
    const { result: hook } = renderHook(() => useReviewedItems(result, sets), {
      wrapper: wrapper(),
    });
    // Nothing rather than the destinations from before the review.
    expect(hook.current).toEqual([]);
    await waitFor(() => expect(hook.current).toHaveLength(3));
    expect(
      hook.current.map((row) => [row.status, row.destination, row.companions?.[0].destination]),
    ).toEqual([
      ["duplicate", "/out/_copies/a.jpg", "/out/_copies/a.jpg.xmp"],
      ["sort", "/out/2024/b.webp", "/out/2024/b.webp.xmp"],
      ["already_in_destination", null, "/out/old.xmp"],
    ]);
  });

  it.each([
    ["_junk", "2024-01-01", "junk"],
    ["_undated", null, "unknown_date"],
    ["_undated", "2099-01-01", "future_date"],
  ])("does not call a kept file in %s organized", (folder, extracted_date, status) => {
    const [kept] = placedItems(
      [
        item("/b.jpg", {
          status: "duplicate",
          duplicate_of: "/a.jpg",
          destination: "/out/_copies/b.jpg",
          extracted_date,
        }),
      ],
      [
        {
          source: "/b.jpg",
          destination: `/out/${folder}/b.jpg`,
          disposition: "quarantine",
          keeper: null,
        } as ReviewedPlacement,
      ],
    );
    expect(kept).toMatchObject({ status, duplicate_of: null });
  });
});
