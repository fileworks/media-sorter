import { useI18n } from "@/i18n/I18nContext";
import type { PreviewResult } from "@/types/api";

const MAX_LISTED_PATHS = 200;

const SKIPPED_REASON_KEYS = {
  hidden: "plan.unscanned.hidden",
  windows_system: "plan.unscanned.windowsSystem",
  configured_folder: "plan.unscanned.configuredFolder",
} as const;

/** Windows hides folders behind a path of about 260 characters: they are listed, then "not found". */
function tooLongForWindows(issue: Record<string, unknown>, path: string) {
  return (
    issue.error_class === "FileNotFoundError" && path.length > 247 && /^[A-Z]:\\|^\\\\/i.test(path)
  );
}

/** Every place whose files are missing from the plan, and why. */
export function UnscannedPaths({ result }: { result: PreviewResult }) {
  const { t, tCount } = useI18n();
  const rows = [
    ...result.issues.map((issue) => {
      const path = String(issue.path ?? "");
      return {
        path,
        reason: t(
          tooLongForWindows(issue, path) ? "plan.unscanned.tooLong" : "plan.unscanned.unreadable",
        ),
      };
    }),
    ...(result.skipped_directories ?? []).map((folder) => ({
      path: folder.path,
      reason: t(SKIPPED_REASON_KEYS[folder.reason]),
    })),
  ];
  if (rows.length === 0) return null;
  const unlisted = rows.length - MAX_LISTED_PATHS;
  return (
    <details className="rounded-window border border-border bg-card px-4 py-3">
      <summary className="cursor-pointer text-xs font-semibold text-foreground">
        {tCount("plan.unscanned.title", rows.length)}
      </summary>
      <p className="mt-2 text-xs text-muted-foreground">{t("plan.unscanned.detail")}</p>
      <ul className="mt-2 max-h-60 divide-y divide-border overflow-y-auto">
        {rows.slice(0, MAX_LISTED_PATHS).map((row, index) => (
          <li key={`${index}:${row.path}`} className="py-2 text-xs">
            <span className="break-all font-mono text-foreground">{row.path}</span>
            <span className="ml-2 text-faint">{row.reason}</span>
          </li>
        ))}
      </ul>
      {unlisted > 0 && (
        <p className="mt-2 text-xs text-faint">{t("plan.unscanned.more", { count: unlisted })}</p>
      )}
    </details>
  );
}
