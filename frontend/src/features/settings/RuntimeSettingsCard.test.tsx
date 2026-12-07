import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";
import type { ProfileRuntimeSettings } from "../../api/client";
import { RuntimeSettingsCard } from "./RuntimeSettingsCard";

const runtimeFixture: ProfileRuntimeSettings = {
  profile_id: "profile-1",
  jvm_min_memory_mb: 1024,
  jvm_max_memory_mb: 4096,
  jvm_gc_preset: "default",
  java_executable: null,
  auto_restart_on_crash: false,
  auto_restart_max_retries: 3,
  required_java_major: 21,
  recommended_java_executable: "/opt/java21/bin/java",
  available_java_runtimes: [
    { path: "/opt/java17/bin/java", version: "17.0.10", major: 17 },
    { path: "/opt/java21/bin/java", version: "21.0.5", major: 21 },
  ],
  host_total_memory_mb: 16384,
  safe_max_memory_mb: 13926,
  restart_required: false,
  restart_detail: "",
};

function jsonResponse(body: object) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function renderCard(fetchMock = vi.fn().mockResolvedValue(jsonResponse(runtimeFixture))) {
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    fetchMock,
    ...render(
      <QueryClientProvider client={client}>
        <RuntimeSettingsCard profileId="profile-1" running={false} />
      </QueryClientProvider>,
    ),
  };
}

test("loads runtime settings, validates RAM guardrails, and saves updates", async () => {
  const updatedFixture: ProfileRuntimeSettings = {
    ...runtimeFixture,
    jvm_min_memory_mb: 2048,
    jvm_max_memory_mb: 6144,
    jvm_gc_preset: "aikar_g1gc",
    java_executable: "/opt/java21/bin/java",
    auto_restart_on_crash: true,
    auto_restart_max_retries: 4,
  };
  const fetchMock = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PUT") return jsonResponse(updatedFixture);
    return jsonResponse(runtimeFixture);
  });
  renderCard(fetchMock);

  expect(await screen.findByLabelText(/Minimum heap/i)).toHaveValue(1024);
  expect(screen.getByLabelText(/Maximum heap/i)).toHaveValue(4096);
  expect(screen.getByLabelText("Host memory budget")).toHaveTextContent(/1,024.*4,096 MB/);
  expect(screen.getByRole("button", { name: "Save runtime settings" })).toBeDisabled();

  fireEvent.change(screen.getByLabelText(/Maximum heap/i), { target: { value: "15000" } });
  fireEvent.click(screen.getByRole("button", { name: "Save runtime settings" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/exceeds the safe host limit/i);

  fireEvent.change(screen.getByLabelText(/Minimum heap/i), { target: { value: "2048" } });
  fireEvent.change(screen.getByLabelText(/Maximum heap/i), { target: { value: "6144" } });
  fireEvent.change(screen.getByLabelText(/Garbage collector preset/i), {
    target: { value: "aikar_g1gc" },
  });
  fireEvent.change(screen.getByLabelText(/Java runtime/i), {
    target: { value: "/opt/java21/bin/java" },
  });
  fireEvent.click(screen.getByLabelText(/Automatically restart after unexpected crashes/i));
  fireEvent.change(screen.getByLabelText(/Max retries in 10 minutes/i), {
    target: { value: "4" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save runtime settings" }));

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/profiles/profile-1/runtime",
      expect.objectContaining({ method: "PUT" }),
    );
  });
  expect(await screen.findByRole("status")).toHaveTextContent(/Runtime settings saved/i);
});
