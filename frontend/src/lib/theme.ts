import { useEffect, useState } from "react";

export type ThemePreference = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

const STORAGE_KEY = "blockstead-theme";
const listeners = new Set<(pref: ThemePreference) => void>();

function readStoredPreference(): ThemePreference {
  try {
    const raw = window.localStorage?.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "system") return raw;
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
  if (pref === "light" || pref === "dark") return pref;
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
    document.documentElement.style.colorScheme = resolved;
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
