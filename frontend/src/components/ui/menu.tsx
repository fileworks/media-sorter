/**
 * A small menu behind one icon: secondary actions of a row, or the filters of a
 * table column. Choices carry a check; everything else about the two is the same.
 */

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { IconType } from "react-icons";
import { FiCheck, FiMoreHorizontal } from "react-icons/fi";

import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export interface MenuAction {
  label: string;
  onSelect: () => void;
  disabled?: boolean;
  tone?: "default" | "error";
  /** Set on a choice, true on the one in force. Left out on an action. */
  checked?: boolean;
}

export interface MenuGroup {
  /** Said above the group when a menu has more than one. */
  label?: string;
  actions: readonly MenuAction[];
}

const WIDTH = 208;
const MAX_HEIGHT = 320;

export function Menu({
  label,
  actions = [],
  groups = [{ actions }],
  icon: Icon = FiMoreHorizontal,
  active = false,
  compact = false,
  disabled = false,
}: {
  label: string;
  actions?: readonly MenuAction[];
  groups?: readonly MenuGroup[];
  icon?: IconType;
  /** One of its choices is narrowing something right now. */
  active?: boolean;
  compact?: boolean;
  disabled?: boolean;
}) {
  const [place, setPlace] = useState<{ top: number; left: number } | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const open = place !== null;

  const items = () =>
    Array.from(
      list.current?.querySelectorAll<HTMLButtonElement>('[role^="menuitem"]:not(:disabled)') ?? [],
    );
  const close = (restore: boolean) => {
    setPlace(null);
    if (restore) trigger.current?.focus();
  };

  useEffect(() => {
    if (!open) return;
    const all = items();
    (all.find((item) => item.getAttribute("aria-checked") === "true") ?? all[0])?.focus();
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!list.current?.contains(target) && !trigger.current?.contains(target)) setPlace(null);
    };
    const onMove = (event: Event) => {
      if (event.target instanceof Node && list.current?.contains(event.target)) return;
      setPlace(null);
    };
    document.addEventListener("pointerdown", onPointer);
    window.addEventListener("scroll", onMove, true);
    window.addEventListener("resize", onMove);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("scroll", onMove, true);
      window.removeEventListener("resize", onMove);
    };
  }, [open]);

  const toggle = () => {
    if (open) return close(false);
    const box = trigger.current?.getBoundingClientRect();
    if (!box) return;
    const rows = groups.reduce(
      (total, group) => total + group.actions.length * 36 + (group.label ? 28 : 0),
      10,
    );
    const height = Math.min(rows, MAX_HEIGHT);
    setPlace({
      top: box.bottom + height + 8 > window.innerHeight ? box.top - height - 4 : box.bottom + 4,
      left: Math.max(8, box.right - WIDTH),
    });
  };

  return (
    <>
      <Tooltip label={label}>
        <button
          ref={trigger}
          type="button"
          aria-label={label}
          aria-haspopup="menu"
          aria-expanded={open}
          disabled={disabled}
          onClick={toggle}
          className={cn(
            "grid shrink-0 place-items-center rounded-control transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:text-faint",
            compact ? "h-6 w-6" : "h-8 w-8",
            active
              ? "bg-tint-primary text-primary"
              : "text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          <Icon className={compact ? "h-3.5 w-3.5" : "h-4 w-4"} aria-hidden />
        </button>
      </Tooltip>
      {place &&
        createPortal(
          <div
            ref={list}
            role="menu"
            tabIndex={-1}
            aria-label={label}
            style={{ position: "fixed", ...place, width: WIDTH, maxHeight: MAX_HEIGHT }}
            className="z-[190] overflow-y-auto rounded-window border border-border bg-popover p-1 shadow-card"
            onKeyDown={(event) => {
              const all = items();
              const at = all.indexOf(document.activeElement as HTMLButtonElement);
              if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                close(true);
              } else if (event.key === "Tab") close(true);
              else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                const step = event.key === "ArrowDown" ? 1 : -1;
                all[(at + step + all.length) % all.length]?.focus();
              }
            }}
          >
            {groups.map((group, index) => (
              <div key={group.label ?? index} role="group" aria-label={group.label}>
                {group.label && (
                  <p
                    aria-hidden
                    className="flex h-7 items-end px-3 pb-1 text-3xs font-semibold text-muted-foreground"
                  >
                    {group.label}
                  </p>
                )}
                {group.actions.map((action) => (
                  <button
                    key={action.label}
                    type="button"
                    role={action.checked === undefined ? "menuitem" : "menuitemradio"}
                    aria-checked={action.checked}
                    disabled={action.disabled}
                    onClick={() => {
                      close(true);
                      action.onSelect();
                    }}
                    className={cn(
                      "flex h-9 w-full items-center gap-2 rounded-control px-3 text-left text-xs hover:bg-muted focus-visible:bg-muted focus-visible:outline-none disabled:cursor-not-allowed disabled:text-faint",
                      action.tone === "error" ? "text-error" : "text-foreground",
                      action.checked && "font-semibold",
                    )}
                  >
                    <span className="min-w-0 flex-1 truncate">{action.label}</span>
                    {action.checked && (
                      <FiCheck className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden />
                    )}
                  </button>
                ))}
              </div>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}
