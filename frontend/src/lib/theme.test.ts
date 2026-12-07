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
  expect(getThemePreference()).toBe("system");

  setThemePreference("dark");
  expect(getThemePreference()).toBe("dark");
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(document.documentElement.style.colorScheme).toBe("dark");

  setThemePreference("light");
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(document.documentElement.style.colorScheme).toBe("light");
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
