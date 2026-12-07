import { formatBytes, formatRelativeTime, formatUptime } from "./format";

test("formats byte sizes cleanly", () => {
  expect(formatBytes(512)).toBe("512 B");
  expect(formatBytes(1536)).toBe("1.5 KB");
  expect(formatBytes(800_000_000)).toBe("763 MB");
});

test("formats uptime durations cleanly", () => {
  expect(formatUptime(42)).toBe("42s");
  expect(formatUptime(125)).toBe("2m 5s");
  expect(formatUptime(3725)).toBe("1h 2m");
});

test("formats past and future relative timestamps cleanly", () => {
  const now = Date.parse("2026-07-19T15:00:00Z");
  expect(formatRelativeTime("invalid-date", now)).toBe("");
  expect(formatRelativeTime("2026-07-19T14:59:35Z", now)).toBe("Just now");
  expect(formatRelativeTime("2026-07-19T14:55:00Z", now)).toBe("5m ago");
  expect(formatRelativeTime("2026-07-19T12:00:00Z", now)).toBe("3h ago");
  expect(formatRelativeTime("2026-07-17T15:00:00Z", now)).toBe("2d ago");
  expect(formatRelativeTime("2026-05-01T15:00:00Z", now)).toMatch(/May/);

  expect(formatRelativeTime("2026-07-19T15:00:20Z", now)).toBe("Soon");
  expect(formatRelativeTime("2026-07-19T15:25:00Z", now)).toBe("in 25m");
  expect(formatRelativeTime("2026-07-19T19:00:00Z", now)).toBe("in 4h");
  expect(formatRelativeTime("2026-07-21T15:00:00Z", now)).toBe("in 2d");
});
