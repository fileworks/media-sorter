import { useEffect, useRef, useState, type ComponentProps } from "react";

import { Input } from "@/components/ui/input";

type NumberInputProps = Omit<
  ComponentProps<typeof Input>,
  "type" | "value" | "onChange" | "onBlur" | "onKeyDown"
> & {
  value: number | null;
  /** Bring what was typed into range; null when it is not a number. */
  parse: (raw: string) => number | null;
  onCommit: (value: number) => void;
  /** Called when the field is emptied. Without it, empty returns to the saved value. */
  onClear?: () => void;
};

/**
 * A number setting that is saved when it is finished, not while it is typed.
 *
 * "500" passes through 5 and 50, and each of those is a valid setting. Enter, or
 * leaving the field in any way, commits; Escape returns to the saved value.
 */
export function NumberInput({ value, parse, onCommit, onClear, ...props }: NumberInputProps) {
  // A browser reports text it cannot read, such as "1e", as an empty value.
  const [draft, setDraft] = useState<{ raw: string; unreadable: boolean } | null>(null);

  const commit = () => {
    if (draft === null) return;
    setDraft(null);
    if (draft.raw.trim() === "") {
      if (!draft.unreadable && value !== null) onClear?.();
      return;
    }
    const next = parse(draft.raw);
    if (next !== null && next !== value) onCommit(next);
  };

  // Removing a focused field fires no blur, and what was typed still counts.
  const commitDraftRef = useRef<() => void>(() => undefined);
  useEffect(() => {
    commitDraftRef.current = commit;
  });
  useEffect(() => () => commitDraftRef.current(), []);

  return (
    <Input
      {...props}
      type="number"
      value={draft?.raw ?? value ?? ""}
      onChange={(event) =>
        setDraft({ raw: event.target.value, unreadable: event.target.validity.badInput })
      }
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === "Enter") commit();
        if (event.key === "Escape") setDraft(null);
      }}
    />
  );
}
