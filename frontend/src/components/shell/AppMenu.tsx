/** Language, theme and connection: things set once, kept out of the workflow's way. */

import { useEffect, useRef, useState } from "react";
import { FiSettings } from "react-icons/fi";

import { Segmented } from "@/components/ui/setting-row";
import { Tooltip } from "@/components/ui/tooltip";
import { useI18n, type Locale } from "@/i18n/I18nContext";
import { cn } from "@/lib/utils";

interface AppMenuProps {
  theme: "light" | "dark";
  onToggleTheme: () => void;
  locale: Locale;
  onLocaleChange: (locale: Locale) => void;
  status: string;
}

export function AppMenu({ theme, onToggleTheme, locale, onLocaleChange, status }: AppMenuProps) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      if (!container.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setOpen(false);
      trigger.current?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  return (
    <div
      ref={container}
      className="relative"
      onBlur={(event) => {
        if (event.relatedTarget && !container.current?.contains(event.relatedTarget as Node))
          setOpen(false);
      }}
    >
      <Tooltip label={t("app.menu")}>
        <button
          ref={trigger}
          type="button"
          aria-label={t("app.menu")}
          aria-expanded={open}
          aria-controls="app-menu"
          onClick={() => setOpen((value) => !value)}
          className={cn(
            "grid h-8 w-8 place-items-center rounded-control text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            open && "bg-muted text-foreground",
          )}
        >
          <FiSettings className="h-4 w-4" aria-hidden />
        </button>
      </Tooltip>
      {open && (
        <div
          id="app-menu"
          role="group"
          aria-label={t("app.menu")}
          className="absolute right-0 top-10 z-50 w-72 space-y-3 rounded-window border border-border bg-popover p-4 shadow-card"
        >
          <div className="flex items-center justify-between gap-3 text-xs text-foreground">
            {t("config.language.label")}
            <Segmented
              name="app-language"
              label={t("config.language.label")}
              compact
              value={locale}
              options={[
                { value: "en", label: "English" },
                { value: "de", label: "Deutsch" },
              ]}
              onChange={(value) => onLocaleChange(value as Locale)}
            />
          </div>
          <div className="flex items-center justify-between gap-3 text-xs text-foreground">
            {t("app.appearance")}
            <Segmented
              name="app-theme"
              label={t("app.appearance")}
              compact
              value={theme}
              options={[
                { value: "light", label: t("app.light") },
                { value: "dark", label: t("app.dark") },
              ]}
              onChange={(value) => {
                if (value !== theme) onToggleTheme();
              }}
            />
          </div>
          <p className="border-t border-border pt-3 text-3xs text-muted-foreground">{status}</p>
        </div>
      )}
    </div>
  );
}
