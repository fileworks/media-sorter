// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ReportPanel } from "@/components/ReportPanel";
import { I18nProvider, translate } from "@/i18n/I18nContext";
import type { OperationReport } from "@/types/api";

const REPORT: OperationReport = {
  operation_id: "operation-1",
  execution_date: "2026-08-08T12:00:00Z",
  started_at: "2026-08-08T11:59:00Z",
  finished_at: "2026-08-08T12:00:00Z",
  outcome: "completed",
  run_mode: "organize",
  transfer_mode: "copy",
  source_path: "/library/phone",
  source_roots: [
    {
      root_id: "phone",
      role: "input",
      path: "/library/phone",
      display_name: "Phone",
    },
    {
      root_id: "archive",
      role: "reference",
      path: "/library/archive",
      display_name: null,
    },
  ],
  dest_path: "/library/sorted",
  excluded_roots: ["/library/camera"],
  duration_seconds: 0,
  summary: {
    total: 0,
    sorted: 0,
    failed: 0,
    skipped: 0,
    remaining: 0,
    duplicates: 0,
    future_dates: 0,
    unknown_dates: 0,
    corrupted: 0,
  },
  files: [],
};

afterEach(cleanup);

describe("run scope in reports", () => {
  it("names every root that the completed operation deliberately skipped", () => {
    render(
      <I18nProvider initialLocale="en">
        <ReportPanel report={REPORT} />
      </I18nProvider>,
    );

    expect(screen.getByText(translate("en", "report.excludedRoots", { count: 1 }))).toBeTruthy();
    expect(screen.getByText("/library/camera")).toBeTruthy();
  });

  it("shows outcome, actual sources, run mode, and terminal counts without calling partial success", () => {
    const partial: OperationReport = {
      ...REPORT,
      outcome: "partial",
      summary: {
        ...REPORT.summary,
        sorted: 4,
        failed: 1,
        skipped: 2,
        remaining: 3,
        incomplete_units: 1,
        unmatched_companions: 1,
      },
    };

    render(
      <I18nProvider initialLocale="en">
        <ReportPanel report={partial} />
      </I18nProvider>,
    );

    expect(screen.getByText(translate("en", "report.outcome.partial"))).toBeTruthy();
    expect(screen.getByText("Phone")).toBeTruthy();
    expect(screen.getByText("/library/archive")).toBeTruthy();
    expect(screen.getByText(translate("en", "report.runMode.organize"))).toBeTruthy();
    expect(screen.getByText(translate("en", "report.summary.skipped"))).toBeTruthy();
    expect(screen.getByText(translate("en", "report.summary.remaining"))).toBeTruthy();
  });

  it("keeps companion membership, role, placement, warning, and result visible", () => {
    const withCompanion: OperationReport = {
      ...REPORT,
      outcome: "partial",
      summary: {
        ...REPORT.summary,
        total: 2,
        sorted: 1,
        failed: 1,
        companions: 1,
        incomplete_units: 1,
      },
      files: [
        {
          id: "primary",
          operation_id: REPORT.operation_id,
          source_path: "/library/phone/IMG_0001.jpg",
          dest_path: "/library/sorted/2026/IMG_0001.jpg",
          extracted_date: "2026-08-08",
          metadata_source: "exif",
          action: "copy",
          status: "success",
          error_message: null,
          file_size: 100,
          file_type: ".jpg",
          tags: [],
          unit_id: "unit-1",
          companion_role: null,
          unit_primary_path: "/library/phone/IMG_0001.jpg",
        },
        {
          id: "sidecar",
          operation_id: REPORT.operation_id,
          source_path: "/library/phone/IMG_0001.xmp",
          dest_path: "/library/sorted/2026/IMG_0001.xmp",
          extracted_date: null,
          metadata_source: null,
          action: "copy",
          status: "incomplete_unit",
          error_message: "The primary changed; this sidecar was retained.",
          file_size: 20,
          file_type: ".xmp",
          tags: [],
          unit_id: "unit-1",
          companion_role: "xmp_sidecar",
          unit_primary_path: "/library/phone/IMG_0001.jpg",
        },
      ],
    };

    render(
      <I18nProvider initialLocale="en">
        <ReportPanel report={withCompanion} />
      </I18nProvider>,
    );

    expect(screen.getByText(translate("en", "report.unit.primary"))).toBeTruthy();
    expect(
      screen.getByText("Companion: Unknown companion role (xmp_sidecar) · Belongs to IMG_0001.jpg"),
    ).toBeTruthy();
    expect(screen.getByText("The primary changed; this sidecar was retained.")).toBeTruthy();
    expect(screen.getAllByText("2026/")[0].title).toBe("/library/sorted/2026/IMG_0001.jpg");
    expect(screen.getByText(translate("en", "report.status.incompleteUnit"))).toBeTruthy();
  });
});

describe("filtering a report", () => {
  const file = (id: string, over: Partial<OperationReport["files"][number]>) =>
    ({
      id,
      operation_id: "operation-1",
      source_path: `/library/phone/${id}`,
      dest_path: null,
      extracted_date: "2024-01-01",
      metadata_source: "exif",
      action: "copy",
      status: "success",
      error_message: null,
      file_size: 10,
      file_type: "",
      tags: [],
      ...over,
    }) as OperationReport["files"][number];

  const renderFiles = () =>
    render(
      <I18nProvider initialLocale="en">
        <ReportPanel
          report={{
            ...REPORT,
            files: [
              file("a.jpg", { camera_model: "Fuji" }),
              file("b.JPG", { extracted_date: "2022-01-01", tags: ["beach"] }),
              file("c.mp4", { status: "duplicate" }),
              file("d.jpg", { status: "kept_in_place", camera_model: "unknown" }),
            ],
          }}
        />
      </I18nProvider>,
    );
  it("names every file behind a warning in the heading", () => {
    render(
      <I18nProvider initialLocale="en">
        <ReportPanel
          report={{
            ...REPORT,
            outcome: "completed_with_warnings",
            files: [
              file("new.jpg", {}),
              file("odd.jpg", { error_message: "This file could not be converted." }),
              file("a.xmp", { status: "companion_left_in_place", error_message: "It stays." }),
              file("broken.jpg", { status: "corrupted" }),
              file("kept.jpg", { status: "kept_in_place" }),
            ],
          }}
        />
      </I18nProvider>,
    );
    expect(
      screen.getByText(
        translate("en", "report.outcome.completed_with_warnings.detail", {
          changed: "3",
          noted: "3",
        }),
      ),
    ).toBeTruthy();
  });

  it("says when only a compared folder has a photo, and what a warning without a note means", () => {
    render(
      <I18nProvider initialLocale="en">
        <ReportPanel
          report={{
            ...REPORT,
            outcome: "completed_with_warnings",
            files: [
              file("a.jpg", { status: "already_in_destination", covered_by: "reference" }),
              file("b.jpg", { status: "already_in_destination", covered_by: "destination" }),
            ],
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getAllByText(translate("en", "report.status.inReference"))).toHaveLength(1);
    expect(screen.getAllByText(translate("en", "report.status.inDestination"))).toHaveLength(1);
    expect(screen.getByText(/Part of the input could not be read/)).toBeTruthy();
  });

  it("does not call a photo safe elsewhere because another one looks like it", () => {
    render(
      <I18nProvider initialLocale="en">
        <ReportPanel
          report={{
            ...REPORT,
            files: [
              file("full.jpg", {
                status: "kept_in_place",
                duplicate_type: "perceptual",
                duplicate_similarity: 100,
                duplicate_of: "/library/sorted/export.jpg",
              }),
              file("gone.jpg", { status: "failed", error_message: "It is gone." }),
              file("late.mov", {
                status: "incomplete_unit",
                dest_path: "/library/sorted/2024/late-target.mov",
              }),
            ],
          }}
        />
      </I18nProvider>,
    );
    expect(screen.queryByText(translate("en", "report.sameFileAt"))).toBeNull();
    expect(screen.queryByText("export.jpg")).toBeNull();
    expect(screen.queryByText("late-target.mov")).toBeNull();
    expect(screen.getByText("100% similar")).toBeTruthy();
    expect(screen.getAllByText(translate("en", "review.destination.stays"))).toHaveLength(1);
  });

  const listed = () =>
    within(screen.getByRole("table"))
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell")[0].firstElementChild?.textContent);

  it("opens exactly the files a number counts", () => {
    renderFiles();
    expect(listed()).toHaveLength(4);
    fireEvent.click(screen.getByRole("button", { name: /^Sorted\s*2$/ }));
    expect(listed()).toEqual(["a.jpg", "b.JPG"]);
    fireEvent.click(screen.getByRole("button", { name: /^Left in place\s*1$/ }));
    expect(listed()).toEqual(["d.jpg"]);
  });

  it("counts in its tiles what the other filters leave", () => {
    renderFiles();
    fireEvent.click(screen.getByRole("button", { name: "2024: 3" }));
    expect(screen.queryByRole("button", { name: /^Sorted\s*2$/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Sorted\s*1$/ }));
    expect(listed()).toEqual(["a.jpg"]);
  });

  it("combines charts, dropdowns and search, and resets them together", () => {
    renderFiles();
    fireEvent.click(screen.getByRole("button", { name: "2024: 3" }));
    expect(listed()).toEqual(["a.jpg", "c.mp4", "d.jpg"]);
    fireEvent.click(screen.getByRole("button", { name: "Filter: File" }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: "JPEG" }));
    expect(listed()).toEqual(["a.jpg", "d.jpg"]);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "FUJI" } });
    expect(listed()).toEqual(["a.jpg"]);
    fireEvent.click(screen.getByRole("button", { name: translate("en", "filter.reset") }));
    expect(listed()).toHaveLength(4);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "beach" } });
    expect(listed()).toEqual(["b.JPG"]);
  });
});
