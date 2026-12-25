/**
 * The live log, on the page rather than in a drawer.
 *
 * During a long run this is the difference between "working" and "hung", so it
 * belongs where the user already is. Auto-scroll follows the tail until they
 * scroll up — at which point it stops and says so, because yanking somebody
 * back to the bottom while they are reading is the fastest way to make a log
 * useless.
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { FiChevronDown, FiChevronUp } from "react-icons/fi";

import { FileStatusBadge } from "@/components/FileStatusBadge";
import { FilterSelect } from "@/components/ui/filter-select";
import { SearchField } from "@/components/ui/search-field";
import { useI18n } from "@/i18n/I18nContext";
import { leaf } from "@/lib/formatters";
import { placeOf } from "@/lib/reportStatuses";
import { relativeDestination } from "@/lib/reviewRows";
import { fileLine, isProblem, matchesLog, recordNote, runLine, type FileLine } from "@/lib/runLog";
import { cn } from "@/lib/utils";
import type { LogEntry } from "@/types/api";

const LEVEL_CLASS: Record<string, string> = {
  warning: "text-warning",
  error: "text-error",
  critical: "text-error",
};

/** One file: what became of it, its name, and where it is now. */
function FileEntry({ line, destinationRoot }: { line: FileLine; destinationRoot: string }) {
  const { t } = useI18n();
  const target = placeOf(line.status, line.destination, line.duplicateOf);
  return (
    <>
      <span className="w-36 shrink-0">
        <FileStatusBadge status={line.status} coveredBy={line.coveredBy} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="break-all font-medium text-foreground" title={line.source}>
          {leaf(line.source)}
        </span>
        {target !== null && (
          <span className="break-all text-muted-foreground" title={target}>
            {line.destination === null ? " · " : " → "}
            {line.destination === null
              ? t("execute.log.sameAs", { path: relativeDestination(target, destinationRoot) })
              : relativeDestination(target, destinationRoot)}
          </span>
        )}
        {line.error !== null && (
          <span
            className={cn(
              "block break-words",
              line.status === "success" ? "text-warning" : "text-error",
            )}
          >
            {recordNote(line.error, t)}
          </span>
        )}
      </span>
    </>
  );
}

function RunEntry({ entry }: { entry: LogEntry }) {
  const { t, formatNumber } = useI18n();
  const { key, detail } = runLine(entry);
  const total = entry.context?.total;
  return (
    <span
      className={cn("min-w-0 flex-1 break-words", LEVEL_CLASS[entry.level] ?? "text-foreground")}
    >
      {key === null ? entry.message : t(key)}
      {entry.message === "run.phase" &&
        typeof total === "number" &&
        ` (${t("execute.log.files", { count: formatNumber(total) })})`}
      {detail !== null && <span className="text-muted-foreground">{` · ${detail}`}</span>}
    </span>
  );
}

export function RunLog({
  entries,
  running,
  destinationRoot = "",
}: {
  entries: LogEntry[];
  running: boolean;
  destinationRoot?: string;
}) {
  const { t, locale } = useI18n();
  const [collapsed, setCollapsed] = useState(false);
  const [following, setFollowing] = useState(true);
  const [search, setSearch] = useState("");
  const [show, setShow] = useState<"all" | "problems">("all");
  const scrollRef = useRef<HTMLDivElement>(null);
  const shown = useMemo(
    () =>
      entries.filter((entry) => (show === "all" || isProblem(entry)) && matchesLog(entry, search)),
    [entries, search, show],
  );

  // Only re-pin to the tail when the user has not scrolled away.
  useLayoutEffect(() => {
    if (!following || collapsed) return;
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [shown, following, collapsed]);

  useEffect(() => {
    const node = scrollRef.current;
    if (!node) return;
    const onScroll = () => {
      const atBottom = node.scrollHeight - node.scrollTop - node.clientHeight < 24;
      setFollowing(atBottom);
    };
    node.addEventListener("scroll", onScroll);
    return () => node.removeEventListener("scroll", onScroll);
  }, [collapsed]);

  return (
    <section className="overflow-hidden rounded-window border border-border bg-card">
      <header className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-3">
        <h2 className="text-xs font-bold text-foreground">{t("execute.log")}</h2>
        <SearchField
          value={search}
          onChange={setSearch}
          label={t("execute.log.search")}
          className="min-w-40 max-w-xs flex-1"
        />
        <FilterSelect
          label={t("execute.log.show")}
          value={show}
          options={[
            { value: "all", label: t("execute.log.show.all") },
            { value: "problems", label: t("execute.log.show.problems") },
          ]}
          onChange={setShow}
        />
        <span className="flex-1" />
        <button
          type="button"
          onClick={() => setFollowing((value) => !value)}
          aria-pressed={following}
          className={cn(
            "rounded-full px-3 py-1 text-3xs font-semibold transition-colors",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            following ? "bg-muted text-muted-foreground" : "text-faint hover:text-foreground",
          )}
        >
          {t(following ? "execute.autoScrollOn" : "execute.autoScrollOff")}
        </button>
        <button
          type="button"
          onClick={() => setCollapsed((value) => !value)}
          aria-expanded={!collapsed}
          className="inline-flex items-center gap-1 rounded-panel px-2 py-1 text-3xs text-faint transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {t(collapsed ? "execute.expand" : "execute.collapse")}
          {collapsed ? (
            <FiChevronDown className="h-3 w-3" aria-hidden />
          ) : (
            <FiChevronUp className="h-3 w-3" aria-hidden />
          )}
        </button>
      </header>

      {!collapsed && (
        <div
          ref={scrollRef}
          tabIndex={0}
          role="log"
          aria-live={running ? "polite" : "off"}
          aria-label={t("execute.log")}
          className="h-80 overflow-y-auto bg-background px-4 py-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        >
          {shown.length === 0 ? (
            <p className="py-1 text-faint">
              {t(entries.length === 0 ? "execute.logEmpty" : "execute.log.noMatch")}
            </p>
          ) : (
            shown.map((entry, index) => {
              const line = fileLine(entry);
              return (
                <div
                  key={`${entry.timestamp}-${index}`}
                  className="flex items-start gap-3 border-b border-border/60 py-1 last:border-0"
                >
                  <time className="shrink-0 pt-0.5 tabular-nums text-faint">
                    {new Date(entry.timestamp).toLocaleTimeString(locale, { hour12: false })}
                  </time>
                  {line ? (
                    <FileEntry line={line} destinationRoot={destinationRoot} />
                  ) : (
                    <RunEntry entry={entry} />
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </section>
  );
}
