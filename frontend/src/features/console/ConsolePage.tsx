import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Button } from "../../components/Button";
import { useServerScope } from "../servers/scope";
import { CommandCenter } from "./CommandCenter";
import { useLiveLogStream } from "./useLiveLogs";

type LevelFilter = "all" | "issues" | "chat";
type LineKind = "error" | "warn" | "chat" | "info";

function classifyLogLine(line: string): LineKind {
  if (/\[[^\]]*\/(?:ERROR|FATAL)\b|\b(?:ERROR|FATAL)\b:|Exception:|Caused by:/i.test(line)) {
    return "error";
  }
  if (/\[[^\]]*\/WARN\b|\bWARN\b:/i.test(line)) {
    return "warn";
  }
  if (/:\s*(?:<[^>]+>|\[Server\])/.test(line)) {
    return "chat";
  }
  return "info";
}

export function ConsolePage() {
  const scope = useServerScope();
  const client = useQueryClient();
  const { lines: allLogs, connected } = useLiveLogStream();
  const [command, setCommand] = useState("");
  const [notice, setNotice] = useState("");
  const [quickFeedback, setQuickFeedback] = useState("");
  const [broadcastOpen, setBroadcastOpen] = useState(false);
  const [broadcastMessage, setBroadcastMessage] = useState("");
  const [search, setSearch] = useState("");
  const [levelFilter, setLevelFilter] = useState<LevelFilter>("all");
  const [stickToBottom, setStickToBottom] = useState(true);
  const [wrapLines, setWrapLines] = useState(true);
  const [copied, setCopied] = useState(false);

  const logRef = useRef<HTMLDivElement | null>(null);
  const historyRef = useRef<string[]>([]);
  const [historyIndex, setHistoryIndex] = useState(-1);

  const send = useMutation({
    mutationFn: (line: string) =>
      api<unknown>("/server/command", { method: "POST", body: JSON.stringify({ command: line }) }),
    onSuccess: (_data, line) => {
      setNotice("");
      setQuickFeedback(`Sent: ${line}`);
      window.setTimeout(() => setQuickFeedback(""), 2200);
      void client.invalidateQueries({ queryKey: ["state"] });
    },
    onError: error => setNotice(error.message),
  });

  function sendQuickCommand(line: string) {
    if (!scope.running || send.isPending) return;
    send.mutate(line);
  }

  function submitBroadcast(event: FormEvent) {
    event.preventDefault();
    const message = broadcastMessage.trim();
    if (!message || !scope.running || send.isPending) return;
    send.mutate(`say ${message}`);
    setBroadcastMessage("");
    setBroadcastOpen(false);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = command.trim();
    if (!trimmed) return;
    historyRef.current = [trimmed, ...historyRef.current.filter(item => item !== trimmed)].slice(0, 50);
    setHistoryIndex(-1);
    send.mutate(command);
    setCommand("");
  }

  function handleCommandKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const history = historyRef.current;
    if (!history.length) return;
    if (event.key === "ArrowUp") {
      event.preventDefault();
      const nextIndex = Math.min(historyIndex + 1, history.length - 1);
      setHistoryIndex(nextIndex);
      setCommand(history[nextIndex]);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      if (historyIndex <= 0) {
        setHistoryIndex(-1);
        setCommand("");
      } else {
        const nextIndex = historyIndex - 1;
        setHistoryIndex(nextIndex);
        setCommand(history[nextIndex]);
      }
    }
  }

  // One rolling buffer serves every run, so it still holds lines from profiles that ran
  // earlier. Match on the profile that produced each line, not on who holds the process
  // now, or a previous server's output would be attributed to this one.
  const profileLines = useMemo(
    () => allLogs.filter(entry => entry.profile_id === scope.profile.id),
    [allLogs, scope.profile.id],
  );

  const { issueCount, chatCount } = useMemo(() => {
    let issues = 0;
    let chat = 0;
    for (const entry of profileLines) {
      const kind = classifyLogLine(entry.line);
      if (kind === "error" || kind === "warn") issues += 1;
      else if (kind === "chat") chat += 1;
    }
    return { issueCount: issues, chatCount: chat };
  }, [profileLines]);

  const visibleLines = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return profileLines.filter(entry => {
      if (needle && !entry.line.toLowerCase().includes(needle)) return false;
      if (levelFilter === "all") return true;
      const kind = classifyLogLine(entry.line);
      if (levelFilter === "issues") return kind === "error" || kind === "warn";
      return kind === "chat";
    });
  }, [profileLines, search, levelFilter]);

  useEffect(() => {
    const container = logRef.current;
    if (!container || !stickToBottom) return;
    container.scrollTop = container.scrollHeight;
  }, [visibleLines.length, stickToBottom]);

  function handleLogScroll() {
    const container = logRef.current;
    if (!container) return;
    const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight <= 32;
    setStickToBottom(nearBottom);
  }

  function jumpToLatest() {
    const container = logRef.current;
    if (container) container.scrollTop = container.scrollHeight;
    setStickToBottom(true);
  }

  async function copyVisibleLogs() {
    const text = visibleLines.map(entry => `${entry.timestamp} ${entry.line}`).join("\n");
    try {
      await navigator.clipboard?.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setNotice("Clipboard access was blocked by the browser.");
    }
  }

  function downloadVisibleLogs() {
    const text = visibleLines.map(entry => `${entry.timestamp} ${entry.line}`).join("\n");
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${scope.profile.name.toLowerCase().replace(/[^a-z0-9]+/g, "-") || "server"}.log`;
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <section className="card console" id="console">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{scope.profile.name}</p>
          <h2>Live server log</h2>
        </div>
        <span className={`live-count${connected ? "" : " live-count--offline"}`}>
          <i />
          {visibleLines.length}
          {visibleLines.length !== profileLines.length ? ` / ${profileLines.length}` : ""} lines
        </span>
      </div>

      <div className="console-toolbar">
        <input
          type="search"
          aria-label="Filter console logs"
          placeholder="Filter console logs…"
          value={search}
          onChange={event => setSearch(event.target.value)}
        />
        <div className="console-chips" role="group" aria-label="Log severity filter">
          <button
            type="button"
            className={levelFilter === "all" ? "active" : ""}
            aria-pressed={levelFilter === "all"}
            onClick={() => setLevelFilter("all")}
          >
            All
          </button>
          <button
            type="button"
            className={levelFilter === "issues" ? "active" : ""}
            aria-label="Warnings & Errors"
            aria-pressed={levelFilter === "issues"}
            onClick={() => setLevelFilter("issues")}
          >
            Warnings &amp; Errors
            {issueCount > 0 && <span className="console-chip-count" aria-hidden="true">{issueCount}</span>}
          </button>
          <button
            type="button"
            className={levelFilter === "chat" ? "active" : ""}
            aria-label="Chat"
            aria-pressed={levelFilter === "chat"}
            onClick={() => setLevelFilter("chat")}
          >
            Chat
            {chatCount > 0 && <span className="console-chip-count" aria-hidden="true">{chatCount}</span>}
          </button>
        </div>
        <div className="console-actions">
          <Button
            type="button"
            className="button--quiet button--small"
            aria-pressed={wrapLines}
            onClick={() => setWrapLines(wrap => !wrap)}
          >
            {wrapLines ? "No wrap" : "Wrap lines"}
          </Button>
          <Button
            type="button"
            className="button--quiet button--small"
            disabled={visibleLines.length === 0}
            onClick={() => void copyVisibleLogs()}
          >
            {copied ? "Copied" : "Copy"}
          </Button>
          <Button
            type="button"
            className="button--quiet button--small"
            disabled={visibleLines.length === 0}
            onClick={downloadVisibleLogs}
          >
            Download .log
          </Button>
        </div>
      </div>

      <div className="console-viewport">
        <div
          ref={logRef}
          className={`log${wrapLines ? "" : " log--nowrap"}`}
          role="log"
          aria-live="polite"
          onScroll={handleLogScroll}
        >
          {visibleLines.length ? (
            visibleLines.map(entry => {
              const kind = classifyLogLine(entry.line);
              return (
                <div key={entry.sequence} className={`console-line console-line--${kind}`}>
                  <time>{new Date(entry.timestamp).toLocaleTimeString()}</time>
                  <span>{entry.line}</span>
                </div>
              );
            })
          ) : (
            <p className="empty">
              {profileLines.length ? (
                <>
                  No log lines match the current filter.{" "}
                  <button
                    type="button"
                    className="console-clear"
                    onClick={() => {
                      setSearch("");
                      setLevelFilter("all");
                    }}
                  >
                    Clear filter
                  </button>
                </>
              ) : scope.occupant ? (
                `The log belongs to ${scope.occupant.name}, which is the server running right now.`
              ) : (
                "Start this server to see its logs here."
              )}
            </p>
          )}
        </div>
        {!stickToBottom && visibleLines.length > 0 && (
          <button type="button" className="console-jump" onClick={jumpToLatest}>
            Jump to latest
          </button>
        )}
      </div>

      <div className="console-quickbar" role="region" aria-label="Quick world actions">
        <div className="console-quickbar__buttons">
          <span className="console-quickbar__label">Quick world</span>
          <Button
            type="button"
            className="button--secondary button--small"
            disabled={!scope.running || send.isPending}
            onClick={() => sendQuickCommand("time set day")}
          >
            Set day
          </Button>
          <Button
            type="button"
            className="button--secondary button--small"
            disabled={!scope.running || send.isPending}
            onClick={() => sendQuickCommand("weather clear")}
          >
            Clear weather
          </Button>
          <Button
            type="button"
            className="button--secondary button--small"
            disabled={!scope.running || send.isPending}
            onClick={() => sendQuickCommand("save-all")}
          >
            Save world
          </Button>
          <Button
            type="button"
            className="button--quiet button--small"
            aria-expanded={broadcastOpen}
            disabled={!scope.running || send.isPending}
            onClick={() => setBroadcastOpen(open => !open)}
          >
            Broadcast
          </Button>
          {quickFeedback && <span className="console-quickbar__feedback">{quickFeedback}</span>}
        </div>
        {broadcastOpen && (
          <form className="console-broadcast-form" onSubmit={submitBroadcast}>
            <input
              aria-label="Broadcast message"
              placeholder="Announce to all online players…"
              value={broadcastMessage}
              onChange={event => setBroadcastMessage(event.target.value)}
              disabled={!scope.running}
            />
            <Button type="submit" className="button--small" disabled={!scope.running || !broadcastMessage.trim() || send.isPending}>
              Send say
            </Button>
          </form>
        )}
      </div>

      <CommandCenter profileId={scope.profile.id} running={scope.running} />
      <details className="raw-command">
        <summary>Advanced raw command</summary>
        <form className="command" onSubmit={submit}>
          <label htmlFor="command">Minecraft console command</label>
          <div>
            <input
              id="command"
              value={command}
              onChange={event => setCommand(event.target.value)}
              onKeyDown={handleCommandKeyDown}
              disabled={!scope.running}
              placeholder="give PlayerName minecraft:diamond 64"
            />
            <Button disabled={!scope.running}>Send command</Button>
          </div>
          <small>
            Any one-line Minecraft server command is sent to {scope.profile.name}—not to an
            operating-system shell. Raw commands do not receive guided validation or warnings.
          </small>
        </form>
      </details>
      {notice && <p className="error" role="alert">{notice}</p>}
    </section>
  );
}
