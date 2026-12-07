import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import type { ProfileOverview } from "../../api/client";
import { OverviewPage } from "./OverviewPage";

vi.mock("./scope", () => ({
  useServerScope: () => ({
    profile: { id: "profile-1", name: "Home", distribution: "paper", minecraft_version: "1.21.8", loader_version: null, paper_build: 205 },
    state: "RUNNING",
    running: true,
    pid: 4321,
    exitCode: null,
  }),
}));

vi.mock("../extensions/PrerequisitesPanel", () => ({
  PrerequisitesPanel: () => <section aria-label="Server readiness" />,
}));

const overview: ProfileOverview = {
  state: { value: "RUNNING", reason: "Server reported ready", uptime_seconds: 3725 },
  join: {
    host: "192.168.1.24",
    port: 25570,
    address: "192.168.1.24:25570",
    bind_address: null,
    candidate_hosts: ["192.168.1.24"],
    local_only: false,
    public: {
      state: "port_unverified",
      detected_ip: "8.8.8.8",
      server_port: 25570,
      address: null,
      detail: "Blockstead detected this network's public IP. It cannot verify the router-facing Minecraft port from inside the network.",
    },
  },
  players: { online: 2, max: 20, sample: ["Alex", "Steve"], available: true, status_outcome: "responded", status_detail: "Minecraft returned a valid local server-list status response." },
  metrics: {
    current: { at: "2026-07-19T15:00:00Z", cpu_percent: 18, memory_percent: 42, disk_percent: 35, process_memory_bytes: 800_000_000, world_size_bytes: 2_000_000_000, memory_used_bytes: 8_000_000_000, memory_total_bytes: 16_000_000_000, disk_used_bytes: 35_000_000_000, disk_total_bytes: 100_000_000_000 },
    history: [
      { at: "2026-07-19T14:59:00Z", cpu_percent: 10, memory_percent: 40, disk_percent: 35, process_memory_bytes: 790_000_000, world_size_bytes: 1_990_000_000 },
      { at: "2026-07-19T15:00:00Z", cpu_percent: 18, memory_percent: 42, disk_percent: 35, process_memory_bytes: 800_000_000, world_size_bytes: 2_000_000_000 },
    ],
  },
  performance: {
    state: "available",
    available: true,
    source: "Paper console /tps and /mspt commands",
    sampling_period_seconds: 60,
    sampled_at: "2026-07-19T15:00:00Z",
    tps: { one_minute: 20, five_minutes: 20, fifteen_minutes: 20 },
    mspt: { five_seconds: 2, ten_seconds: 2, sixty_seconds: 2 },
    detail: "Paper returned labelled TPS and MSPT evidence.",
  },
  last_backup: null,
  next_operation: { label: "Back up and stop", at: "2026-07-20T03:00:00Z" },
  warnings: [{ code: "backup-missing", title: "This world has not been backed up", detail: "Create a verified backup.", to: "/servers/profile-1/backups", severity: "warning" }],
  activity: [{ id: "event-1", category: "server_start", result: "accepted", detail: "Started Paper profile Home", created_at: "2026-07-19T14:00:00Z", to: "/servers/profile-1/console" }],
  capabilities: { tps: false, mspt: false, distribution_label: "Paper" },
  daily_summary: {
    playable: { state: "playable", label: "Playable now", detail: "Minecraft answered the local status check.", evidence: "Observed local status response" },
    join: { address: "192.168.1.24:25570", label: "192.168.1.24:25570", detail: "For devices on this local network.", evidence: "Detected local address and configured port" },
    players: { online: 2, max: 20, label: "2 of 20 online", detail: "Alex and Steve are connected.", evidence: "Observed local status response" },
    backup: { state: "missing", label: "No verified backup", detail: "Create the first recovery point.", created_at: null, to: "/servers/profile-1/backups", evidence: "No completed backup record" },
    next_operation: { label: "Back up and stop", detail: "Scheduled for tomorrow at 10:00 PM.", at: "2026-07-20T03:00:00Z", to: "/servers/profile-1/schedule", evidence: "Recorded automation schedule" },
    focus: { kind: "warning", title: "Protect this world first", detail: "Create a verified backup before making important changes.", to: "/servers/profile-1/backups", severity: "warning", evidence: "No completed backup record" },
  },
};

test("shows owner health, join address, trends, warnings, and diagnostics", async () => {
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(overview), { status: 200, headers: { "Content-Type": "application/json" } }))));
  const writeText = vi.fn(() => Promise.resolve());
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(<MemoryRouter><QueryClientProvider client={client}><OverviewPage /></QueryClientProvider></MemoryRouter>);

  const daily = await screen.findByRole("region", { name: "Today on this server" });
  expect(within(daily).getByText("Playable now")).toBeVisible();
  expect(within(daily).getByText("192.168.1.24:25570")).toBeVisible();
  expect(within(daily).getByText("2 of 20 online")).toBeVisible();
  expect(within(daily).getByText("No verified backup")).toBeVisible();
  expect(within(daily).getByText("Back up and stop")).toBeVisible();
  expect(within(daily).getByText("Protect this world first")).toBeVisible();
  expect(within(daily).getByText("Up 1h 2m")).toBeVisible();
  expect(within(daily).getByText("JVM 763 MB")).toBeVisible();
  expect(within(within(daily).getByLabelText("Online players sample")).getByText("Alex")).toBeVisible();
  expect(within(within(daily).getByLabelText("Online players sample")).getByText("Steve")).toBeVisible();
  expect(within(daily).getAllByRole("link")).toHaveLength(1);
  expect(within(daily).getByRole("link", { name: "Review warning" })).toHaveAttribute("href", "/servers/profile-1/backups");
  expect(screen.getByText("192.168.1.24")).toBeVisible();
  expect(screen.getByText("Public IP detected:")).toBeVisible();
  expect(screen.getByText("8.8.8.8")).toBeVisible();
  expect(screen.getByText("Port").parentElement).toHaveTextContent("25570");
  expect(screen.getByRole("img", { name: "Host CPU recent history" })).toBeVisible();
  expect(screen.getByText("Tick performance")).toBeVisible();
  expect(screen.getByText("Smooth")).toBeVisible();
  expect(screen.getByRole("img", { name: "TPS gauge 20.00 of 20.00" })).toBeVisible();
  expect(screen.getByLabelText("Minecraft server list preview")).toHaveTextContent("2/20");
  expect(screen.getByText("TPS · 1 minute").parentElement).toHaveTextContent("20.00");
  expect(screen.getByRole("link", { name: "Resolve" })).toHaveAttribute("href", "/servers/profile-1/backups");
  expect(screen.getByText("Process ID")).toBeInTheDocument();
  expect(screen.getByText("4321")).toBeInTheDocument();
  expect(screen.getByText("Minecraft version").parentElement).toHaveTextContent("1.21.8");
  expect(screen.getByText("Server software").parentElement).toHaveTextContent("Paper");
  expect(screen.getByText("Server software version").parentElement).toHaveTextContent("Build 205");

  await userEvent.click(screen.getByRole("button", { name: "Copy address" }));
  await waitFor(() => expect(writeText).toHaveBeenCalledWith("192.168.1.24:25570"));
  expect(screen.getByRole("button", { name: "Copied" })).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: "Copy invite" }));
  await waitFor(() => expect(writeText).toHaveBeenCalledWith("Join Home (Paper 1.21.8) at 192.168.1.24:25570"));
  expect(screen.getByRole("button", { name: "Invite copied" })).toBeVisible();
});

test("offers nearby recovery help when public IP discovery fails", async () => {
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({
    ...overview,
    join: {
      ...overview.join,
      public: {
        state: "unavailable",
        detected_ip: null,
        server_port: 25570,
        address: null,
        detail: "Blockstead could not detect this network's public IP. No public Minecraft address is being shown.",
      },
    },
  }), { status: 200, headers: { "Content-Type": "application/json" } }))));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(<MemoryRouter><QueryClientProvider client={client}><OverviewPage /></QueryClientProvider></MemoryRouter>);

  expect(await screen.findByRole("alert")).toHaveTextContent("Public address unavailable");
  await userEvent.click(screen.getByRole("button", { name: "How to fix this" }));
  expect(screen.getByRole("complementary", { name: "Public connection troubleshooting" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Open full help guide" })).toHaveAttribute("href", "/help#connection-troubleshooting");
  expect(screen.getByRole("button", { name: "Check public IP again" })).toBeVisible();
});

test("offers a bounded local Spark profile capture for supported Paper servers", async () => {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const payload = url.endsWith("/diagnostic-captures")
      ? []
      : { ...overview, capabilities: { tps: true, mspt: true, distribution_label: "Paper" } };
    return Promise.resolve(new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(<MemoryRouter><QueryClientProvider client={client}><OverviewPage /></QueryClientProvider></MemoryRouter>);

  expect(await screen.findByRole("button", { name: "Capture local profile" })).toBeVisible();
  expect(screen.getByText(/no viewer link is requested or uploaded/i)).toBeVisible();
});
