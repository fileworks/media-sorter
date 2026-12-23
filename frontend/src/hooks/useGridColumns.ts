import { useSyncExternalStore } from "react";

/** Tiles per row from each window width up: Tailwind's `sm`, `lg` and `xl`. */
const STEPS = [
  { query: "(min-width: 1280px)", columns: 5 },
  { query: "(min-width: 1024px)", columns: 4 },
  { query: "(min-width: 640px)", columns: 3 },
] as const;
const NARROW_COLUMNS = 2;

const canMatch = () => typeof window !== "undefined" && typeof window.matchMedia === "function";

function subscribe(listener: () => void): () => void {
  if (!canMatch()) return () => undefined;
  const queries = STEPS.map((step) => window.matchMedia(step.query));
  for (const query of queries) query.addEventListener("change", listener);
  return () => {
    for (const query of queries) query.removeEventListener("change", listener);
  };
}

function currentColumns(): number {
  if (!canMatch()) return NARROW_COLUMNS;
  return STEPS.find((step) => window.matchMedia(step.query).matches)?.columns ?? NARROW_COLUMNS;
}

/** How many tiles the review grid puts in a row; windowing needs it as a number. */
export function useGridColumns(): number {
  return useSyncExternalStore(subscribe, currentColumns);
}
