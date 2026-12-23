/**
 * The marks and glyphs the design draws itself, rather than borrowing.
 *
 * Interface glyphs are strokes with round caps and joins and no fills, the
 * construction of Feather (`react-icons/fi`), which everything else here uses.
 * The logo is the one exception: it is the app icon.
 */

import type { SVGProps } from "react";

import { cn } from "@/lib/utils";

/**
 * The product mark: a photo going into a folder, on the Fileworks tile.
 *
 * The same drawing as `public/icon.svg`. A logo keeps its colours, so the
 * `brand` tokens are the same in both themes.
 */
export function AppMark({
  className,
  title,
  ...props
}: SVGProps<SVGSVGElement> & { title?: string }) {
  return (
    <svg
      viewBox="0 0 48 48"
      fill="none"
      role={title ? "img" : "presentation"}
      aria-hidden={title ? undefined : true}
      className={cn("shrink-0", className)}
      {...props}
    >
      {title && <title>{title}</title>}
      <rect width="48" height="48" rx="11.5" className="fill-brand" />
      <rect x="13" y="8" width="22" height="20" rx="3" className="fill-brand-soft" />
      <circle cx="19" cy="13" r="2" className="fill-brand" />
      <path className="fill-brand" d="m18 22 8-9.5 9 9.5z" />
      <path
        className="fill-white"
        d="M8 21a3 3 0 0 1 3-3h7.5l3.5 3.5h15a3 3 0 0 1 3 3V37a3 3 0 0 1-3 3H11a3 3 0 0 1-3-3z"
      />
      <path
        className="stroke-brand"
        strokeWidth={2.8}
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M24 26v8.5m-4-4 4 4 4-4"
      />
    </svg>
  );
}

/**
 * A padlock, for the one thing in Review that cannot be acted on: a file that
 * lives in a reference root. It reads as protection rather than as a denial,
 * which is the whole point of drawing it at all.
 */
export function ReferenceLockIcon({ className, ...props }: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 10 10"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.4}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      className={cn("shrink-0", className)}
      {...props}
    >
      <rect x="1.5" y="4.5" width="7" height="4.5" rx="1" />
      <path d="M3 4.5V3a2 2 0 014 0v1.5" />
    </svg>
  );
}

/** The two-headed arrow the design uses for "compare these copies". */
export function CompareIcon({ className, ...props }: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      className={cn("shrink-0", className)}
      {...props}
    >
      <path d="M2 5.5h12M11 2.5l3 3-3 3" />
      <path d="M14 10.5H2M5 13.5l-3-3 3-3" />
    </svg>
  );
}
