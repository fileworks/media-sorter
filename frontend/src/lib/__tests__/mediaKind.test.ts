// @ts-expect-error Vitest supplies the Node runtime used by this test.
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { mediaKind } from "@/lib/mediaKind";

const engine = readFileSync(
  new URL("../../../../backend/app/utils/media_utils.py", import.meta.url),
  "utf8",
);
const listed = (name: string) =>
  [
    ...(engine.match(new RegExp(`^${name}[^{]*{([^}]*)}`, "m"))?.[1] ?? "").matchAll(/"(\.\w+)"/g),
  ].map(([, extension]) => extension);

describe("mediaKind", () => {
  it.each([
    ["IMAGE_EXTENSIONS", "photo"],
    ["VIDEO_EXTENSIONS", "video"],
  ])("knows every format of the engine's %s", (name, kind) => {
    const extensions = listed(name);
    expect(extensions.length).toBeGreaterThan(20);
    expect(extensions.filter((extension) => mediaKind(`/in/a${extension}`) !== kind)).toEqual([]);
  });

  it("calls anything else other", () => {
    expect(mediaKind("/in/a.pdf")).toBe("other");
  });
});
