import { useEffect, useState } from "react";
import { api, notifyAuthExpired, type LogEvent } from "../../api/client";

const KEEP = 1000;
const FIRST_RETRY_MS = 1000;
const MAX_RETRY_MS = 30_000;
/** The server closes with this once the login session is no longer valid. */
const SESSION_ENDED = 1008;

interface BatchedReplayFrame {
  type: "replay";
  events: LogEvent[];
}

function isReplayFrame(value: unknown): value is BatchedReplayFrame {
  return (
    typeof value === "object"
    && value !== null
    && (value as { type?: unknown }).type === "replay"
    && Array.isArray((value as { events?: unknown }).events)
  );
}

/**
 * Stream the server log with batched replay, microtask coalescing, and automatic reconnect.
 */
export function useLiveLogStream(): { lines: LogEvent[]; connected: boolean } {
  const [logs, setLogs] = useState<LogEvent[]>([]);
  const [connected, setConnected] = useState(false);

  // Initial snapshot when streaming is unavailable; the WebSocket replay replaces it cleanly.
  useEffect(() => {
    api<LogEvent[]>("/server/logs")
      .then(events => setLogs(current => (current.length ? current : events.slice(-KEEP))))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (typeof WebSocket === "undefined") return;
    let socket: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let delay = FIRST_RETRY_MS;
    let disposed = false;

    function connect() {
      const protocol = location.protocol === "https:" ? "wss" : "ws";
      const current = new WebSocket(`${protocol}://${location.host}/api/v1/server/logs/ws?batch=1`);
      socket = current;
      let replaying = true;
      let pending: LogEvent[] = [];
      let replaceNextFlush = false;
      let flushScheduled = false;

      const flush = () => {
        flushScheduled = false;
        if (disposed || (!pending.length && !replaceNextFlush)) return;
        const batch = pending;
        const shouldReplace = replaceNextFlush;
        pending = [];
        replaceNextFlush = false;
        setLogs(existing => (
          shouldReplace ? batch.slice(-KEEP) : [...existing, ...batch].slice(-KEEP)
        ));
      };

      const scheduleFlush = () => {
        if (!flushScheduled) {
          flushScheduled = true;
          queueMicrotask(flush);
        }
      };

      current.onopen = () => {
        if (disposed) return;
        delay = FIRST_RETRY_MS;
        setConnected(true);
      };

      current.onmessage = event => {
        const payload: unknown = event.data;
        if (typeof payload !== "string") return;
        let parsed: unknown;
        try {
          parsed = JSON.parse(payload);
        } catch {
          return;
        }
        if (isReplayFrame(parsed)) {
          pending = [];
          replaceNextFlush = false;
          replaying = false;
          const snapshot = parsed.events.slice(-KEEP);
          setLogs(snapshot);
          return;
        }
        const entry = parsed as LogEvent;
        if (replaying) {
          replaceNextFlush = true;
          replaying = false;
        }
        pending.push(entry);
        scheduleFlush();
      };

      current.onclose = event => {
        if (disposed) return;
        setConnected(false);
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
      socket?.close();
    };
  }, []);

  return { lines: logs, connected };
}

export function useLiveLogs(): LogEvent[] {
  return useLiveLogStream().lines;
}
