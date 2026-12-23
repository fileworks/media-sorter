/**
 * The one row above the work: the four steps, then History and the app menu.
 *
 * The window keeps its native decorations, which already carry the application's
 * name, so this row does not repeat it in words. The connection is only shown
 * when something is wrong with it; "ready" is not news.
 */

import type { ReactNode } from "react";

import { AppMark } from "@/components/icons";
import { AppMenu } from "@/components/shell/AppMenu";
import { useI18n, type Locale } from "@/i18n/I18nContext";
import { cn } from "@/lib/utils";

export type BackendState = "ready" | "connecting" | "lost";

interface TitleBarProps {
  backend: BackendState;
  version: string | null;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  locale: Locale;
  onLocaleChange: (locale: Locale) => void;
  onOpenHistory: () => void;
  historyOpen?: boolean;
  /** Marks History while something there is running or needs a decision. */
  historyNotice?: string | null;
  /** Indeterminate bar across the top edge while any long operation runs. */
  busy: boolean;
  /** The workflow steps. */
  children?: ReactNode;
}

export function TitleBar({
  backend,
  version,
  theme,
  onToggleTheme,
  locale,
  onLocaleChange,
  onOpenHistory,
  historyOpen = false,
  historyNotice = null,
  busy,
  children,
}: TitleBarProps) {
  const { t } = useI18n();
  const status =
    backend === "ready"
      ? version
        ? t("app.version", { version })
        : t("backend.ready")
      : t(backend === "lost" ? "backend.lost" : "backend.connecting");

  return (
    <header className="relative z-30 shrink-0 border-b border-border bg-card">
      {busy && (
        <div className="progress-indeterminate absolute inset-x-0 top-0 h-0.5" aria-hidden />
      )}
      <div className="workspace-frame flex h-titlebar items-center gap-2 sm:gap-4">
        <AppMark className="h-6 w-6 shrink-0" />
        <div className="flex h-full min-w-0 flex-1 items-center">{children}</div>

        {backend !== "ready" && (
          <span
            role="status"
            className={cn(
              "hidden shrink-0 text-3xs font-medium md:inline",
              backend === "lost" ? "text-error" : "text-muted-foreground",
            )}
          >
            {status}
          </span>
        )}

        <button
          type="button"
          onClick={onOpenHistory}
          aria-pressed={historyOpen}
          aria-description={historyNotice ?? undefined}
          className={cn(
            "inline-flex h-8 shrink-0 items-center gap-2 rounded-control px-2 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            historyOpen && "bg-muted text-foreground",
          )}
        >
          {t("app.history")}
          {historyNotice && <span className="h-2 w-2 rounded-full bg-primary" aria-hidden />}
        </button>
        <AppMenu
          theme={theme}
          onToggleTheme={onToggleTheme}
          locale={locale}
          onLocaleChange={onLocaleChange}
          status={status}
        />
      </div>
    </header>
  );
}
