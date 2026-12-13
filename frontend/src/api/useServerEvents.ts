import { useEffect, useSyncExternalStore } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { notifyAuthExpired, type ProcessState } from "./client";

const FIRST_RETRY_MS = 1000;
const MAX_RETRY_MS = 30_000;
const SESSION_ENDED = 1008;

interface ServerEventMessage {
  type: string;
  payload?: Record<string, unknown>;
}

let eventsConnected = false;
const listeners = new Set<() => void>();

function setEventsConnected(next: boolean) {
  if (eventsConnected === next) return;
  eventsConnected = next;
  for (const listener of listeners) listener();
}

function subscribeConnected(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getConnectedSnapshot(): boolean {
  return eventsConnected;
}

/** True while `/api/v1/events/ws` is open; consumers pause 1s fallback polling automatically. */
export function useEventsConnected(): boolean {
  return useSyncExternalStore(subscribeConnected, getConnectedSnapshot, () => false);
}

/**
 * Subscribe to server-pushed dashboard events and keep TanStack Query state synchronized.
 */
export function useServerEvents(): boolean {
  const client = useQueryClient();
  const connected = useEventsConnected();

  useEffect(() => {
    if (typeof WebSocket === "undefined") {
      setEventsConnected(false);
      return;
    }

    let socket: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let delay = FIRST_RETRY_MS;
    let disposed = false;
    let hasConnectedBefore = false;

    function connect() {
      const protocol = location.protocol === "https:" ? "wss" : "ws";
      const current = new WebSocket(`${protocol}://${location.host}/api/v1/events/ws`);
      socket = current;

      current.onopen = () => {
        if (disposed) return;
        delay = FIRST_RETRY_MS;
        setEventsConnected(true);
        if (hasConnectedBefore) {
          void client.invalidateQueries({ queryKey: ["state"] });
        }
        hasConnectedBefore = true;
      };

      current.onmessage = event => {
        if (disposed || typeof event.data !== "string") return;
        let parsed: ServerEventMessage;
        try {
          parsed = JSON.parse(event.data) as ServerEventMessage;
        } catch {
          return;
        }
        const payload = parsed.payload ?? {};
        const profileId = typeof payload.profile_id === "string" ? payload.profile_id : undefined;

        switch (parsed.type) {
          case "server_state": {
            // A slower snapshot requested during restart must not overwrite
            // a newer readiness event with the old STARTING state.
            void client.cancelQueries({ queryKey: ["state"], exact: true });
            client.setQueryData<ProcessState>(["state"], payload as unknown as ProcessState);
            if (profileId) {
              void client.invalidateQueries({ queryKey: ["runtime", profileId] });
            }
            break;
          }
          case "backups_changed": {
            if (profileId) {
              void client.invalidateQueries({ queryKey: ["backups", profileId] });
              void client.invalidateQueries({ queryKey: ["backup-policy", profileId] });
              void client.invalidateQueries({ queryKey: ["world-care", profileId] });
            } else {
              void client.invalidateQueries({ queryKey: ["backups"] });
            }
            break;
          }
          case "profile": {
            void client.invalidateQueries({ queryKey: ["profiles"] });
            if (profileId) {
              void client.invalidateQueries({ queryKey: ["runtime", profileId] });
              void client.invalidateQueries({ queryKey: ["overview", profileId] });
            }
            break;
          }
          case "profiles_changed": {
            void client.invalidateQueries({ queryKey: ["profiles"] });
            break;
          }
          case "notifications_changed": {
            void client.invalidateQueries({ queryKey: ["notifications"] });
            break;
          }
          default:
            break;
        }
      };

      current.onclose = event => {
        if (disposed || socket !== current) return;
        setEventsConnected(false);
        if (event.code === SESSION_ENDED) {
          notifyAuthExpired();
          return;
        }
        retry = setTimeout(connect, delay);
        delay = Math.min(delay * 2, MAX_RETRY_MS);
      };
    }

    connect();
    return () => {
      disposed = true;
      clearTimeout(retry);
      setEventsConnected(false);
      socket?.close();
    };
  }, [client]);

  return connected;
}
