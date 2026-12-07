import { useEffect, useState } from "react";

export type ThemePreference = "system" | "light" | "dark" | "nether" | "end";
export type ResolvedTheme = "light" | "dark" | "nether" | "end";

const STORAGE_KEY = "blockstead-theme";
const listeners = new Set<(pref: ThemePreference) => void>();

const THEME_META_COLORS: Record<ResolvedTheme, string> = {
  light: "#2f684d",
  dark: "#0c1410",
  nether: "#1a0f0e",
  end: "#120e1b",
};

function readStoredPreference(): ThemePreference {
  try {
    const raw = window.localStorage?.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "nether" || raw === "end" || raw === "system") {
      return raw;
    }
  } catch {
    // Ignore storage access errors in restricted browser contexts.
  }
  return "system";
}

function writeStoredPreference(pref: ThemePreference): void {
  try {
    window.localStorage?.setItem(STORAGE_KEY, pref);
  } catch {
    // Ignore storage write errors.
  }
}

export function resolveTheme(pref: ThemePreference): ResolvedTheme {
  if (pref === "light" || pref === "dark" || pref === "nether" || pref === "end") return pref;
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

export function applyTheme(pref: ThemePreference): ResolvedTheme {
  const resolved = resolveTheme(pref);
  if (typeof document !== "undefined") {
    document.documentElement.dataset.theme = resolved;
    document.documentElement.dataset.themePreference = pref;
    document.documentElement.style.colorScheme = resolved === "light" ? "light" : "dark";
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) {
      themeMeta.setAttribute("content", THEME_META_COLORS[resolved]);
    }
  }
  return resolved;
}

export function getThemePreference(): ThemePreference {
  return readStoredPreference();
}

export function setThemePreference(pref: ThemePreference): ResolvedTheme {
  writeStoredPreference(pref);
  const resolved = applyTheme(pref);
  for (const listener of listeners) listener(pref);
  return resolved;
}

export function initTheme(): () => void {
  applyTheme(readStoredPreference());
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return () => undefined;
  }
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const onChange = () => {
    if (readStoredPreference() === "system") {
      applyTheme("system");
    }
  };
  media.addEventListener?.("change", onChange);
  return () => media.removeEventListener?.("change", onChange);
}

export function useTheme(): [ThemePreference, (next: ThemePreference) => void] {
  const [preference, setPreference] = useState<ThemePreference>(() => readStoredPreference());

  useEffect(() => {
    const listener = (next: ThemePreference) => setPreference(next);
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }, []);

  return [
    preference,
    (next: ThemePreference) => {
      setThemePreference(next);
    },
  ];
}
