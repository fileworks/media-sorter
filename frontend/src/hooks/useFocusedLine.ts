import { useMemo, useState, type FocusEvent } from "react";

/**
 * The line of a windowed list that holds focus, by its own key.
 *
 * Pass `pinnedIndex` to `useVirtualWindow` and spread `trackFocus` on the
 * scroller: the line then stays rendered while it is scrolled out of view.
 * Removing it would drop focus to the page and end the list's shortcuts.
 */
export function useFocusedLine(lines: readonly { key: string }[]) {
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const index = useMemo(
    () => (focusedKey === null ? -1 : lines.findIndex((line) => line.key === focusedKey)),
    [focusedKey, lines],
  );
  return {
    pinnedIndex: index === -1 ? null : index,
    trackFocus: {
      onFocus: (event: FocusEvent<HTMLElement>) => {
        const line = (event.target as HTMLElement).closest<HTMLElement>("[data-virtual-index]");
        setFocusedKey(lines[Number(line?.dataset.virtualIndex)]?.key ?? null);
      },
      onBlur: (event: FocusEvent<HTMLElement>) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setFocusedKey(null);
      },
    },
  };
}
