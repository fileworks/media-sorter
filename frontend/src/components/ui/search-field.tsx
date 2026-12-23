/** The one search field: icon, clear on Escape, same height as the selects beside it. */

import { FiSearch } from "react-icons/fi";

import { cn } from "@/lib/utils";

export function SearchField({
  value,
  onChange,
  label,
  placeholder = label,
  className,
}: {
  value: string;
  onChange: (value: string) => void;
  label: string;
  placeholder?: string;
  className?: string;
}) {
  return (
    <label className={cn("relative block min-w-0", className)}>
      <span className="sr-only">{label}</span>
      <FiSearch
        className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint"
        aria-hidden
      />
      <input
        type="search"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== "Escape" || value === "") return;
          event.preventDefault();
          event.stopPropagation();
          onChange("");
        }}
        placeholder={placeholder}
        className="h-8 w-full rounded-control border border-input bg-card py-1 pl-8 pr-3 text-xs text-foreground transition-colors placeholder:text-faint hover:border-border-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      />
    </label>
  );
}
