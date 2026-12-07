import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { vi } from "vitest";
import type { LogEvent } from "../../api/client";
import { ConsolePage } from "./ConsolePage";

const mockLogs: LogEvent[] = [
  { sequence: 1, timestamp: "2026-09-22T12:00:00Z", line: "[12:00:00] [Server thread/INFO]: Done!", profile_id: "profile-1" },
  { sequence: 2, timestamp: "2026-09-22T12:00:01Z", line: "[12:00:01] [Server thread/WARN]: Can't keep up!", profile_id: "profile-1" },
  { sequence: 3, timestamp: "2026-09-22T12:00:02Z", line: "[12:00:02] [Server thread/INFO]: <Alex> Hello world", profile_id: "profile-1" },
  { sequence: 4, timestamp: "2026-09-22T12:00:03Z", line: "[12:00:03] [Server thread/ERROR]: Something failed", profile_id: "profile-1" },
  { sequence: 5, timestamp: "2026-09-22T12:00:04Z", line: "other profile line", profile_id: "profile-2" },
];

vi.mock("./useLiveLogs", () => ({
  useLiveLogStream: () => ({ lines: mockLogs, connected: true }),
  useLiveLogs: () => mockLogs,
}));

vi.mock("../servers/scope", () => ({
  useServerScope: () => ({
    profile: {
      id: "profile-1",
      name: "Survival",
      server_directory: "/srv/survival",
      distribution: "paper",
      minecraft_version: "1.21.4",
      loader_version: null,
      is_fixture: false,
    },
    running: true,
    stopped: false,
    occupant: null,
  }),
}));

function renderConsole(fetchMock = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ commands: [] }), { status: 200 })))) {
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return {
    fetchMock,
    ...render(
      <QueryClientProvider client={client}>
        <ConsolePage />
      </QueryClientProvider>,
    ),
  };
}

test("filters console output by search text and severity chips", () => {
  renderConsole();
  expect(screen.getByRole("log")).toHaveTextContent("Done!");
  expect(screen.getByRole("log")).not.toHaveTextContent("other profile line");

  fireEvent.click(screen.getByRole("button", { name: "Warnings & Errors" }));
  expect(screen.getByRole("log")).toHaveTextContent("Can't keep up!");
  expect(screen.getByRole("log")).toHaveTextContent("Something failed");
  expect(screen.getByRole("log")).not.toHaveTextContent("<Alex>");

  fireEvent.click(screen.getByRole("button", { name: "Chat" }));
  expect(screen.getByRole("log")).toHaveTextContent("<Alex> Hello world");
  expect(screen.getByRole("log")).not.toHaveTextContent("Something failed");

  const severityGroup = screen.getByRole("group", { name: "Log severity filter" });
  fireEvent.click(
    Array.from(severityGroup.querySelectorAll("button")).find(btn => btn.textContent === "All")!,
  );
  fireEvent.change(screen.getByRole("searchbox", { name: "Filter console logs" }), {
    target: { value: "keep up" },
  });
  expect(screen.getByRole("log")).toHaveTextContent("Can't keep up!");
  expect(screen.getByRole("log")).not.toHaveTextContent("Something failed");
});

test("navigates sent raw command history with ArrowUp and ArrowDown", () => {
  renderConsole();
  const input = screen.getByLabelText("Minecraft console command");
  fireEvent.change(input, { target: { value: "say first" } });
  fireEvent.submit(input.closest("form")!);
  fireEvent.change(input, { target: { value: "say second" } });
  fireEvent.submit(input.closest("form")!);

  fireEvent.keyDown(input, { key: "ArrowUp" });
  expect(input).toHaveValue("say second");
  fireEvent.keyDown(input, { key: "ArrowUp" });
  expect(input).toHaveValue("say first");
  fireEvent.keyDown(input, { key: "ArrowDown" });
  expect(input).toHaveValue("say second");
  fireEvent.keyDown(input, { key: "ArrowDown" });
  expect(input).toHaveValue("");
});
