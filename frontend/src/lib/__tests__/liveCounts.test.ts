import { describe, expect, it } from "vitest";

import { translate } from "@/i18n/I18nContext";
import { destinationText } from "@/lib/evidenceLabels";
import { liveParts } from "@/lib/runParts";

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

describe("where a file goes", () => {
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
