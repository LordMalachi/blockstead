import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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

function renderConsole(
  fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const body = url.endsWith("/players")
      ? {
          allowlist: { present: false, readable: false, players: [] },
          operators: { present: false, readable: false, players: [] },
          bans: { present: false, readable: false, players: [] },
        }
      : { commands: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  }),
) {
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

test("toggles line wrap and clears empty search filters cleanly", () => {
  renderConsole();
  const log = screen.getByRole("log");
  expect(log).not.toHaveClass("log--nowrap");

  fireEvent.click(screen.getByRole("button", { name: "No wrap" }));
  expect(log).toHaveClass("log--nowrap");
  expect(screen.getByRole("button", { name: "Wrap lines" })).toBeVisible();

  fireEvent.change(screen.getByRole("searchbox", { name: "Filter console logs" }), {
    target: { value: "definitely-not-in-logs" },
  });
  expect(screen.getByText(/No log lines match/i)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Clear filter" }));
  expect(screen.getByRole("log")).toHaveTextContent("Done!");
});

test("sends quick world commands and inline broadcasts cleanly", async () => {
  const { fetchMock } = renderConsole();

  fireEvent.click(screen.getByRole("button", { name: "Set day" }));
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/server/command",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ command: "time set day" }),
      }),
    ),
  );

  await waitFor(() => expect(screen.getByRole("button", { name: "Broadcast" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Broadcast" }));
  fireEvent.change(screen.getByLabelText("Broadcast message"), {
    target: { value: "Backup starting in 1 minute" },
  });
  fireEvent.submit(screen.getByLabelText("Broadcast message").closest("form")!);
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/server/command",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ command: "say Backup starting in 1 minute" }),
      }),
    ),
  );
});
