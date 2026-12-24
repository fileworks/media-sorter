import { describe, expect, it } from "vitest";

import { translate } from "@/i18n/I18nContext";
import { runRefusal } from "@/lib/runRefusal";

const refused = (details: unknown, error = "English reason") => ({
  response: { status: 409, data: { error, code: "CONFLICT", details } },
});
const de = (key: string, params?: Record<string, string | number>) => translate("de", key, params);

describe("a refused start", () => {
  it("names the full drive with both sizes", () => {
    const text = runRefusal(
      refused({
        reason: "insufficient_space",
        volumes: [
          { path: "C:\\data", required_bytes: 10, available_bytes: 20 },
          { path: "D:\\Fotos", required_bytes: 3 * 1024 ** 3, available_bytes: 1024 ** 3 },
        ],
      }),
      de,
      "de",
    );
    expect(text).toContain("Zu wenig Platz auf D:\\Fotos");
    expect(text).toMatch(/3.*GB.*1.*GB/);
  });

  it("says in the reader's language that a new preview or copying is needed", () => {
    expect(runRefusal(refused({ reason: "stale_preview" }), de, "de")).toContain("Vorschau");
    expect(runRefusal(refused({ reason: "cross_volume_move" }), de, "de")).toContain("Kopieren");
  });

  it("keeps the backend's sentence for a reason it does not know", () => {
    expect(runRefusal(refused({ reason: "something_new" }), de, "de")).toBe("English reason");
    expect(runRefusal(new Error("Network Error"), de, "de")).toBe(de("sort.startFailed"));
  });
});
