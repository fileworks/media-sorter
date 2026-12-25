import { describe, expect, it } from "vitest";

import { translate } from "@/i18n/I18nContext";
import { destinationText, plannedStatusLabel } from "@/lib/evidenceLabels";
import { operationSummaries } from "@/lib/operationCenter";
import { liveParts } from "@/lib/runParts";
import type { OperationListItem } from "@/types/api";

const t = (key: string, params?: Record<string, string | number>) => translate("en", key, params);

describe("the counts of a running sort", () => {
  it("reads the backend's own status names", () => {
    const counts = Object.fromEntries(
      liveParts({
        success: 7,
        duplicate: 2,
        already_in_destination: 1,
        unknown_date: 1,
        corrupted: 1,
        kept_in_place: 3,
        failed: 1,
        name_collision: 4,
      }).map((part) => [part.id, part.value]),
    );
    expect(counts).toEqual({
      sorted: 7,
      duplicates: 3,
      quarantined: 2,
      skipped: 3,
      attention: 1,
      remaining: 0,
    });
  });
});

describe("a finished run in the operation center", () => {
  it("counts the same files as the report: failures, and what else needs attention", () => {
    const [summary] = operationSummaries(
      [
        {
          id: "run",
          files_failed: 1,
          incomplete_units: 0,
          unmatched_companions: 1,
          counts: { sorted: 1, duplicates: 0, quarantined: 0, skipped: 0, attention: 3 },
        } as OperationListItem,
      ],
      null,
      [],
    );
    expect(summary.counts).toMatchObject({ failed: 1, warnings: 2 });
  });
});

describe("where a file goes", () => {
  it.each(["already_there", "already_in_destination"])(
    "names a compared folder instead of the destination for %s",
    (status) => {
      expect(plannedStatusLabel(status, t, "reference")).toContain("Compare only");
      expect(plannedStatusLabel(status, t, "destination")).toContain("destination");
    },
  );

  it("says why a file is going nowhere instead of calling it unknown", () => {
    expect(destinationText({ destination: "/o/a.jpg", status: "organize" }, t)).toBe("/o/a.jpg");
    expect(
      destinationText(
        { destination: null, status: "already_there", coveredPath: "/o/2025/a.jpg" },
        t,
      ),
    ).toBe("Stays in its folder. It, or a file made from it, is already at /o/2025/a.jpg");
    expect(destinationText({ destination: null, status: "keep_in_place" }, t)).toBe(
      "Stays in its folder",
    );
    expect(destinationText({ destination: null, destinationPending: true }, t)).toContain("…");
  });
});
