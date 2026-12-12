"use client";

import { useSyncExternalStore } from "react";
import { MoonIcon, SunIcon } from "@/components/shared/icons";

/** The per-tab key the header's choice is kept under. sessionStorage only:
 *  it lasts for this tab and is never a record of the visitor (AGENTS.md
 *  section 8). */
export const THEME_KEY = "civitas-theme";

/** Applies a choice made earlier in this tab before the first paint, so the
 *  page never flashes the other theme. First in <body>, so it runs before any
 *  of the page is drawn (app/layout.tsx says why not in <head>). */
export const THEME_BOOT = `try{var t=sessionStorage.getItem("${THEME_KEY}");if(t==="light"||t==="dark")document.documentElement.dataset.theme=t}catch(e){}`;

type Theme = "light" | "dark";

function current(): Theme {
  const chosen = document.documentElement.dataset.theme;
  if (chosen === "light" || chosen === "dark") return chosen;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

const CHANGED = "civitas-theme-change";

function subscribe(onChange: () => void): () => void {
  const media = window.matchMedia?.("(prefers-color-scheme: dark)");
  media?.addEventListener("change", onChange);
  window.addEventListener(CHANGED, onChange);
  return () => {
    media?.removeEventListener("change", onChange);
    window.removeEventListener(CHANGED, onChange);
  };
}

/**
 * Light (the default) or dark, overriding the system preference for this
 * tab. A button whose label names the theme it switches to, with its icon
 * (a moon for dark, a sun for light); `iconOnly` (the desktop header) shows
 * just the icon and says the words to screen readers.
 */
export default function ThemeToggle({
  className = "",
  iconOnly = false,
}: {
  className?: string;
  iconOnly?: boolean;
}) {
  // Null on the server: the system preference is only known in the browser.
  const theme = useSyncExternalStore<Theme | null>(subscribe, current, () => null);
  if (!theme) return null;
  const next: Theme = theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      onClick={() => {
        document.documentElement.dataset.theme = next;
        try {
          window.sessionStorage.setItem(THEME_KEY, next);
        } catch {
          // Storage refused (a private window): the choice holds for this page.
        }
        window.dispatchEvent(new Event(CHANGED));
      }}
      aria-label={iconOnly ? `Switch to ${next} theme` : undefined}
      className={`inline-flex items-center gap-2 text-ink-lo hover:text-ink-hi ${
        iconOnly ? "justify-center" : "underline decoration-white/30 underline-offset-4"
      } ${className || "min-h-11"}`}
    >
      {next === "dark" ? <MoonIcon /> : <SunIcon />}
      {!iconOnly && (next === "dark" ? "Dark theme" : "Light theme")}
    </button>
  );
}
