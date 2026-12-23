import { expect, test } from "@playwright/test";
import { openSurface, stubBackend } from "./support";

test("a preview waits for settings that could not be saved, and sends them first", async ({
  page,
}) => {
  await stubBackend(page);
  const requests: string[] = [];
  let refuse = true;
  await page.route("**/127.0.0.1:8000/api/config", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const patch = route.request().postDataJSON() as Record<string, unknown>;
    if (refuse && "recursive_scan" in patch) {
      return route.fulfill({ status: 422, json: { error: "Not saved", code: "invalid" } });
    }
    requests.push(`saved ${Object.keys(patch).join()}`);
    return route.fallback();
  });
  await page.route(/\/api\/(analysis|preview)\/start/, async (route) => {
    requests.push("start");
    return route.fallback();
  });

  await page.goto("/");
  await openSurface(page, "configure");
  await page.locator("#recursive-scan").click();
  await expect(page.getByText("Settings were not saved")).toBeVisible();

  // A number still being typed counts too: leaving the field saves it.
  await page.getByLabel("Minimum file size (KB)").fill("500");
  const preview = page.getByRole("button", { name: "Preview the result" });
  await preview.click();
  await expect(page.getByText(/could not be saved and checked/i)).toBeVisible();
  expect(requests).toEqual(["saved min_file_size_kb"]);

  refuse = false;
  await openSurface(page, "configure");
  await preview.click();
  await expect
    .poll(() => requests)
    .toEqual(["saved min_file_size_kb", "saved recursive_scan", "start"]);
});
