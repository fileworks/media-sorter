// @vitest-environment jsdom

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

import { UnscannedPaths } from "@/components/screens/review/UnscannedPaths";
import { I18nProvider } from "@/i18n/I18nContext";
import type { PreviewResult } from "@/types/api";

afterEach(cleanup);

describe("paths a scan could not reach", () => {
  const renderPlan = (extra: Partial<PreviewResult>) =>
    render(
      <I18nProvider initialLocale="en">
        <UnscannedPaths result={{ issues: [], ...extra } as unknown as PreviewResult} />
      </I18nProvider>,
    );

  it("lists skipped folders and unreadable paths with their reason", () => {
    renderPlan({
      issues: [{ path: "D:/in/too-long.jpg", error_class: "FileNotFoundError", message: "" }],
      skipped_directories: [
        { path: "D:/in/.phone", reason: "hidden" },
        { path: "D:/$RECYCLE.BIN", reason: "windows_system" },
        { path: "D:/in/link", reason: "configured_folder" },
      ],
    });

    expect(screen.getByText("4 paths were not scanned")).toBeTruthy();
    expect(screen.getByText("D:/in/too-long.jpg")).toBeTruthy();
    expect(screen.getByText("D:/in/.phone")).toBeTruthy();
    expect(screen.getByText("Hidden folder")).toBeTruthy();
    expect(screen.getByText("Windows system folder")).toBeTruthy();
    expect(screen.getByText("Link into another folder of this library")).toBeTruthy();
  });

  it("explains a folder behind a path Windows cannot open", () => {
    const path = `D:\\in\\${"long folder name\\".repeat(16)}x`;
    renderPlan({ issues: [{ path, error_class: "FileNotFoundError", message: "" }] });
    expect(screen.getByText(/too long for Windows/)).toBeTruthy();
  });

  it("says nothing when the scan reached everything", () => {
    renderPlan({});
    expect(screen.queryByText(/not scanned/)).toBeNull();
  });
});
