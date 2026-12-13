import { useEffect, useState } from "react";
import { Navigate, Outlet, useLocation, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ProcessState, type Profile } from "../../api/client";
import { useEventsConnected } from "../../api/useServerEvents";
import { Button } from "../../components/Button";
import { DistroBadge } from "../../components/DistroBadge";
import { NavIcon } from "../../components/NavIcon";
import { PageSkeleton } from "../../components/Skeleton";
import { formatRelativeTime, formatUptime } from "../../lib/format";
import { useRole } from "../shell/role";
import { scopeFor } from "./scope";
import { serverSoftwareIdentity } from "./server-version";

export function ServerLayout() {
  const { profileId = "" } = useParams();
  const navigate = useNavigate();
  const client = useQueryClient();
  const location = useLocation();
  const section = location.pathname.split("/")[3] ?? "overview";
  const [notice, setNotice] = useState("");
  const role = useRole();
  const owner = role === "owner";
  const eventsConnected = useEventsConnected();
  const state = useQuery({ queryKey: ["state"], queryFn: () => api<ProcessState>("/server/state"), refetchInterval: eventsConnected ? false : 1000 });
  const profiles = useQuery({ queryKey: ["profiles"], queryFn: () => api<Profile[]>("/profiles") });
  const [now, setNow] = useState(() => Date.now());
  const startedAt = state.data?.started_at;
  const isStateRunning = state.data?.state === "RUNNING" && Boolean(startedAt);
  useEffect(() => {
    if (!isStateRunning) return;
    const id = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, [isStateRunning, startedAt]);

  const action = useMutation({
    mutationFn: ({ endpoint, body }: { endpoint: string; body?: object }) => api<unknown>(endpoint, { method: "POST", body: body ? JSON.stringify(body) : undefined }),
    onSuccess: () => {
      setNotice("");
      void client.invalidateQueries({ queryKey: ["state"] });
      void client.invalidateQueries({ queryKey: ["profiles"] });
      void client.invalidateQueries({ queryKey: ["overview", profileId] });
    },
    onError: error => setNotice(error.message),
  });

  const profile = profiles.data?.find(entry => entry.id === profileId);
  if (!profiles.data) return <PageSkeleton label="Opening this server…" />;
  if (!profile) return <Navigate to="/servers" replace />;

  const snapshot = state.data ?? { state: "UNKNOWN" as const, pid: null, exit_code: null, reason: "Checking server state" };
  const scope = scopeFor(profile, snapshot, profiles.data);
  const uptimeSeconds = scope.isActive && scope.running && snapshot.started_at && !Number.isNaN(Date.parse(snapshot.started_at))
    ? Math.max(0, Math.floor((now - Date.parse(snapshot.started_at)) / 1000))
    : null;

  return <>
    <section className={`hero hero--${scope.state.toLowerCase()}${section === "mods" ? " hero--workshop" : ""}`}>
      <div className="hero-copy">
        <p className="eyebrow">{serverSoftwareIdentity(profile)} · Minecraft {profile.minecraft_version ?? "version not recorded"}</p>
        <h1>{profile.name}</h1>
        <p>{scope.reason}</p>
        <div className="hero-status">
          <span className="hero-state"><i aria-hidden="true" />Server {scope.state.toLowerCase()}</span>
          <DistroBadge distribution={profile.distribution} version={profile.minecraft_version} />
          {uptimeSeconds != null && <span>Up {formatUptime(uptimeSeconds)}</span>}
          {scope.isActive && snapshot.started_at && <span>Started {formatRelativeTime(snapshot.started_at, now)}</span>}
          {scope.pid != null && <span>PID {scope.pid}</span>}
          {scope.exitCode != null && <span>Exit {scope.exitCode}</span>}
        </div>
      </div>
      <div className="hero-actions">
        {owner && location.state === "first-server" && scope.state === "STOPPED" &&
          <p className="eyebrow">Step 3 of 3 · Review and launch</p>}
        <label><span>Active server</span><select value={profile.id} onChange={event => { void navigate(`/servers/${event.target.value}/${section}`); }}>{profiles.data.map(entry => <option key={entry.id} value={entry.id}>{entry.name} · {entry.distribution}</option>)}</select></label>
        {owner ? <div className="control-actions" aria-busy={action.isPending}>
          <Button disabled={action.isPending || !scope.canStart} onClick={() => action.mutate({ endpoint: "/server/start", body: { profile_id: profile.id, mode: "normal" } })}><NavIcon name="play" />Start server</Button>
          <Button className="button--secondary" disabled={action.isPending || !scope.isActive || !["RUNNING", "STARTING", "DEGRADED"].includes(scope.state)} onClick={() => action.mutate({ endpoint: "/server/stop" })}><NavIcon name="stop" />Stop safely</Button>
          <Button className="button--secondary" disabled={action.isPending || !scope.isActive || !scope.running} onClick={() => action.mutate({ endpoint: "/server/restart", body: { profile_id: profile.id, mode: "normal" } })}><NavIcon name="restart" />Restart</Button>
          {scope.isActive && scope.state === "STOPPING" && <Button className="button--danger" disabled={action.isPending} onClick={() => action.mutate({ endpoint: "/server/force-stop" })}>{action.isPending ? "Force stopping…" : "Force stop"}</Button>}
        </div> : <p className="muted-note">View-only account: server controls and raw files are hidden.</p>}
      </div>
    </section>
    {notice && <div className="error page-notice" role="alert">{notice}</div>}
    <Outlet context={scope} />
  </>;
}
