import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, vi } from "vitest";
import { setOnAuthExpired } from "./client";
import { useServerEvents } from "./useServerEvents";

class FakeEventSocket {
  static instances: FakeEventSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  closed = false;

  constructor(public url: string) {
    FakeEventSocket.instances.push(this);
  }

  close() { this.closed = true; }

  open() {
    act(() => { this.onopen?.(); });
  }

  emit(type: string, payload: Record<string, unknown>) {
    act(() => { this.onmessage?.({ data: JSON.stringify({ type, payload }) }); });
  }

  drop(code = 1006) {
    act(() => { this.onclose?.({ code }); });
  }
}

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  FakeEventSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeEventSocket);
});

afterEach(() => {
  setOnAuthExpired(null);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("updates cached server state and targeted queries from pushed events", () => {
  const client = new QueryClient();
  const invalidateSpy = vi.spyOn(client, "invalidateQueries");
  const { result } = renderHook(() => useServerEvents(), { wrapper: wrapperFor(client) });
  expect(result.current).toBe(false);

  const socket = FakeEventSocket.instances[0];
  socket.open();
  expect(result.current).toBe(true);

  socket.emit("server_state", { state: "RUNNING", pid: 123, exit_code: null, reason: "Started", profile_id: "p1" });
  expect(client.getQueryData(["state"])).toMatchObject({ state: "RUNNING", pid: 123 });

  socket.emit("backups_changed", { profile_id: "p1" });
  expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["backups", "p1"] });
});

test("stops reconnecting and expires auth on session end 1008", () => {
  const onExpired = vi.fn();
  setOnAuthExpired(onExpired);
  vi.useFakeTimers();
  const client = new QueryClient();
  renderHook(() => useServerEvents(), { wrapper: wrapperFor(client) });

  FakeEventSocket.instances[0].drop(1008);
  expect(onExpired).toHaveBeenCalledTimes(1);
  act(() => { vi.advanceTimersByTime(60_000); });
  expect(FakeEventSocket.instances).toHaveLength(1);
});

test("ignores stale socket onclose after StrictMode cleanup and reconnect", () => {
  const client = new QueryClient();
  const first = renderHook(() => useServerEvents(), { wrapper: wrapperFor(client) });
  const staleSocket = FakeEventSocket.instances[0];
  first.unmount();

  const second = renderHook(() => useServerEvents(), { wrapper: wrapperFor(client) });
  const liveSocket = FakeEventSocket.instances[1];
  liveSocket.open();
  expect(second.result.current).toBe(true);

  staleSocket.drop(1006);
  expect(second.result.current).toBe(true);
});

test("a late restart response cannot replace the live running state", async () => {
  const client = new QueryClient();
  renderHook(() => useServerEvents(), { wrapper: wrapperFor(client) });
  const socket = FakeEventSocket.instances[0];
  socket.open();
  const snapshot = client.fetchQuery({
    queryKey: ["state"],
    queryFn: () => Promise.resolve({ state: "STARTING" }),
  });
  socket.emit("server_state", { state: "RUNNING", profile_id: "p1" });
  await Promise.allSettled([snapshot]);
  expect(client.getQueryData(["state"])).toMatchObject({ state: "RUNNING" });
});
