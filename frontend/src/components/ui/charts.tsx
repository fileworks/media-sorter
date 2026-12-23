/**
 * The three small charts of the report and the history, in plain HTML.
 *
 * Every mark has its number in text beside it, so nothing is readable by colour
 * or length alone. Where a chart can narrow the list below it, its marks are
 * buttons that say so.
 */

import type { CSSProperties, ReactNode } from "react";

import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export interface Segment {
  id: string;
  label: string;
  value: number;
  /** A background token; it stays with the meaning, whatever else is shown. */
  className: string;
}

/** One whole, split into its parts. The parts are named and counted next to it. */
export function ProportionBar({
  segments,
  className,
}: {
  segments: readonly Segment[];
  className?: string;
}) {
  const shown = segments.filter((segment) => segment.value > 0);
  return (
    <div
      aria-hidden
      className={cn("flex h-2 w-full gap-0.5 overflow-hidden rounded-full bg-muted", className)}
    >
      {shown.map((segment) => (
        <span
          key={segment.id}
          className={cn("h-full min-w-1", segment.className)}
          style={{ flexGrow: segment.value, flexBasis: 0 }}
        />
      ))}
    </div>
  );
}

export interface Bar {
  id: string;
  label: string;
  value: number;
  /** The value as a reader writes it. */
  text: string;
  /** What the bar consists of; one plain colour without it. */
  parts?: readonly Omit<Segment, "label">[];
}

function Fill({
  bar,
  vertical = false,
  className,
  style,
}: {
  bar: Bar;
  vertical?: boolean;
  className?: string;
  style: CSSProperties;
}) {
  const parts = bar.parts?.filter((part) => part.value > 0) ?? [
    { id: "all", value: 1, className: "bg-chart-1" },
  ];
  return (
    <span
      className={cn("flex gap-px overflow-hidden", vertical && "flex-col-reverse", className)}
      style={style}
    >
      {parts.map((part) => (
        <span
          key={part.id}
          className={cn(vertical ? "min-h-0.5 w-full" : "h-full min-w-0.5", part.className)}
          style={{ flexGrow: part.value, flexBasis: 0 }}
        />
      ))}
    </span>
  );
}

/** Amounts by name, largest first. */
export function BarList({
  bars,
  selected = null,
  onSelect,
}: {
  bars: readonly Bar[];
  selected?: string | null;
  onSelect?: (id: string) => void;
}) {
  const max = Math.max(...bars.map((bar) => bar.value), 1);
  const row = (bar: Bar) => (
    <>
      <span className="flex items-baseline justify-between gap-3 text-xs">
        <span className="min-w-0 truncate text-foreground" title={bar.label}>
          {bar.label}
        </span>
        <span className="shrink-0 tabular-nums text-muted-foreground">{bar.text}</span>
      </span>
      <span aria-hidden className="mt-1 block h-2.5 rounded-full bg-muted">
        <Fill
          bar={bar}
          className={cn(
            "h-full rounded-full",
            selected !== null && selected !== bar.id && "opacity-40",
          )}
          style={{ width: `${Math.max((bar.value / max) * 100, 1)}%` }}
        />
      </span>
    </>
  );
  return (
    <ul className="space-y-1">
      {bars.map((bar) => (
        <li key={bar.id}>
          {onSelect ? (
            <button
              type="button"
              aria-pressed={selected === bar.id}
              onClick={() => onSelect(bar.id)}
              className="block w-full rounded-control px-2 py-1 text-left transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {row(bar)}
            </button>
          ) : (
            <span className="block px-2 py-1">{row(bar)}</span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Amounts along time. Labels thin out before they collide; every bar keeps its tooltip. */
export function ColumnChart({
  bars,
  selected = null,
  onSelect,
  height = 120,
}: {
  bars: readonly Bar[];
  selected?: string | null;
  onSelect?: (id: string) => void;
  height?: number;
}) {
  const max = Math.max(...bars.map((bar) => bar.value), 1);
  const every = Math.ceil(bars.length / 12);
  const barHeight = (bar: Bar) => (bar.value === 0 ? 0 : Math.max((bar.value / max) * height, 3));
  const column = (bar: Bar, index: number): ReactNode => (
    <>
      <span className="sr-only">{`${bar.label}: ${bar.text}`}</span>
      <span
        aria-hidden
        className="flex flex-col items-center justify-end border-b border-border-strong"
        style={{ height: height + 20 }}
      >
        {bars.length <= 12 && bar.value > 0 && (
          <span className="h-5 text-2xs font-medium leading-5 tabular-nums text-foreground">
            {bar.text}
          </span>
        )}
        <Fill
          bar={bar}
          vertical
          className={cn(
            "w-4/5 max-w-14 rounded-t-[4px] transition-opacity group-hover/bar:opacity-80",
            selected !== null && selected !== bar.id && "opacity-40",
          )}
          style={{ height: barHeight(bar) }}
        />
      </span>
      <span
        aria-hidden
        className={cn(
          "block h-5 whitespace-nowrap pt-1 text-center text-2xs leading-4 tabular-nums",
          selected === bar.id ? "font-semibold text-foreground" : "text-muted-foreground",
        )}
      >
        {index % every === 0 ? bar.label : ""}
      </span>
    </>
  );
  return (
    <div className="relative min-w-0">
      {/* Half and full height, so a bar can be read against something. */}
      {[0, 0.5].map((share) => (
        <span
          key={share}
          aria-hidden
          className="absolute inset-x-0 border-t border-dashed border-border"
          style={{ top: 20 + height * share }}
        />
      ))}
      <ul className="relative flex items-end">
        {bars.map((bar, index) => (
          <li key={bar.id} className="min-w-0 flex-1">
            <Tooltip label={`${bar.label}: ${bar.text}`}>
              {onSelect ? (
                <button
                  type="button"
                  aria-pressed={selected === bar.id}
                  onClick={() => onSelect(bar.id)}
                  className="group/bar block w-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                >
                  {column(bar, index)}
                </button>
              ) : (
                <span className="group/bar block w-full">{column(bar, index)}</span>
              )}
            </Tooltip>
          </li>
        ))}
      </ul>
    </div>
  );
}
