import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import {
  getThemePreference,
  initTheme,
  setThemePreference,
  useTheme,
} from "./theme";

beforeEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.themePreference;
  document.documentElement.style.colorScheme = "";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("persists explicit light and dark theme preferences", () => {
  const meta = document.createElement("meta");
  meta.name = "theme-color";
  meta.content = "#2f684d";
  document.head.appendChild(meta);

  expect(getThemePreference()).toBe("system");

  setThemePreference("dark");
  expect(getThemePreference()).toBe("dark");
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(document.documentElement.style.colorScheme).toBe("dark");
  expect(meta.getAttribute("content")).toBe("#0c1410");

  setThemePreference("light");
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(document.documentElement.style.colorScheme).toBe("light");
  expect(meta.getAttribute("content")).toBe("#2f684d");

  setThemePreference("nether");
  expect(document.documentElement.dataset.theme).toBe("nether");
  expect(document.documentElement.style.colorScheme).toBe("dark");
  expect(meta.getAttribute("content")).toBe("#1a0f0e");

  setThemePreference("end");
  expect(document.documentElement.dataset.theme).toBe("end");
  expect(document.documentElement.style.colorScheme).toBe("dark");
  expect(meta.getAttribute("content")).toBe("#120e1b");

  meta.remove();
});

test("follows prefers-color-scheme when set to system", () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
  const cleanup = initTheme();
  expect(document.documentElement.dataset.theme).toBe("dark");
  cleanup();
});

test("useTheme updates hook subscribers cleanly", () => {
  const { result } = renderHook(() => useTheme());
  expect(result.current[0]).toBe("system");

  act(() => {
    result.current[1]("dark");
  });
  expect(result.current[0]).toBe("dark");
  expect(document.documentElement.dataset.theme).toBe("dark");
});
