import { describe, expect, it } from "vitest";

import { centerState, knownFreeBytes, operationSummaries } from "@/lib/operationCenter";
import type { OperationListItem } from "@/types/api";

describe("knownFreeBytes", () => {
  it("does not read the backend's placeholder zero as a full disk", () => {
    expect(knownFreeBytes({ destination_free_bytes: 0, free_space_known: false })).toBeNull();
    expect(knownFreeBytes(undefined)).toBeNull();
  });

  it("keeps a real zero, and a size from a backend without the flag", () => {
    expect(knownFreeBytes({ destination_free_bytes: 0, free_space_known: true })).toBe(0);
    expect(knownFreeBytes({ destination_free_bytes: 7 })).toBe(7);
  });
});

it("keeps an unrecorded outcome unknown, and still unread", () => {
  const record = {
    id: "old-run",
    started_at: "2026-01-01T00:00:00Z",
    outcome: "unknown",
    counts: { attention: 0 },
  } as unknown as OperationListItem;
  const [summary] = operationSummaries([record], null, []);
  expect(summary.outcome).toBe("unknown");
  expect(centerState([summary]).unread).toEqual(["old-run"]);
});
