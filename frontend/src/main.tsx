import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { I18nProvider, storedLocale, translate } from "@/i18n/I18nContext";
import { installShellErrorLogging, logRenderCrash } from "@/lib/shellLog";

// ── Error boundary ────────────────────────────────────────────────────────────

function storedTheme(): "light" | "dark" | null {
  try {
    const value = localStorage.getItem("mediasort_theme");
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

/** Colours for the crash screen, chosen without touching the stylesheet.
 *
 * This boundary renders when the app has already failed, so it must not depend
 * on Tailwind, the design tokens, or the `.dark` class — any of which may be
 * part of what broke. That is why these are inline literals rather than tokens.
 *
 * It still has to respect the user's theme: the previous version hardcoded a
 * white background, so a dark-mode user got a full-screen white flash at the
 * worst possible moment. The stored choice and `matchMedia` are read directly for the
 * same reason the styles are inline.
 *
 * The values are the startup splash's, so a crash lands on the same palette the
 * application booted with. The button is the only way out of a crash screen, so
 * its text keeps well over 4.5:1 on the primary blue of either theme.
 */
function crashPalette() {
  const chosen = storedTheme();
  const dark =
    chosen === "dark" ||
    (chosen === null &&
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-color-scheme: dark)").matches);
  return dark
    ? {
        background: "#121417",
        heading: "#ebedf0",
        body: "#a7adb7",
        action: "#5ca1f9",
        actionInk: "#121417",
      }
    : {
        background: "#f3f4f6",
        heading: "#1b1f27",
        body: "#5a6372",
        action: "#105bbc",
        actionInk: "#ffffff",
      };
}

class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    logRenderCrash(error, info.componentStack);
  }

  render() {
    if (this.state.error) {
      const palette = crashPalette();
      return (
        <div
          style={{
            display: "flex",
            height: "100vh",
            alignItems: "center",
            justifyContent: "center",
            padding: "2rem",
            textAlign: "center",
            background: palette.background,
            color: palette.heading,
            fontFamily: "system-ui, sans-serif",
          }}
        >
          <div style={{ maxWidth: "28rem" }}>
            <h1 style={{ fontSize: "1.25rem", fontWeight: 700, marginBottom: "0.75rem" }}>
              {translate(storedLocale(), "app.crashed")}
            </h1>
            <p style={{ fontSize: "0.875rem", color: palette.body, marginBottom: "1.25rem" }}>
              {this.state.error.message}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              style={{
                padding: "0.5rem 1.25rem",
                borderRadius: "0.375rem",
                background: palette.action,
                color: palette.actionInk,
                border: "none",
                cursor: "pointer",
                fontSize: "0.875rem",
              }}
            >
              {translate(storedLocale(), "app.reload")}
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

// ── Query client ──────────────────────────────────────────────────────────────

const queryClient = new QueryClient({
  defaultOptions: {
    // The backend is on this machine. Without "always", a laptop that loses its
    // network pauses every request, including the progress of a running sort.
    queries: {
      networkMode: "always",
      retry: 1,
      refetchOnWindowFocus: false,
    },
    mutations: { networkMode: "always" },
  },
});

// ── Mount ─────────────────────────────────────────────────────────────────────

document.documentElement.dataset.platform = /Win/i.test(navigator.platform) ? "windows" : "other";
installShellErrorLogging();

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <ErrorBoundary>
      <I18nProvider>
        <QueryClientProvider client={queryClient}>
          <App />
        </QueryClientProvider>
      </I18nProvider>
    </ErrorBoundary>
  </React.StrictMode>,
);
