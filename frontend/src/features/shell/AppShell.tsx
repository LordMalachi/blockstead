import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation, useMatch } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, clearCsrf, type AppRole, type LocalNotifications, type ProcessState, type Profile } from "../../api/client";
import { useServerEvents } from "../../api/useServerEvents";
import { BrandMark } from "../../components/BrandMark";
import { Button } from "../../components/Button";
import { NavIcon } from "../../components/NavIcon";
import { StatusBadge } from "../../components/StatusBadge";
import { useTheme, type ThemePreference } from "../../lib/theme";
import { scopeFor } from "../servers/scope";
import { QuickJumpModal } from "./QuickJumpModal";
import { UpdateNotice } from "./UpdateNotice";
import { RoleContext } from "./role";

const workspaceNav = [
  { to: "/servers", label: "Servers", icon: "server", end: true },
  { to: "/system", label: "System", icon: "pulse", end: false },
  { to: "/activity", label: "Activity", icon: "history", end: false },
  { to: "/account", label: "Account", icon: "users", end: false },
  { to: "/help", label: "Help", icon: "help", end: false },
];
const serverNav = [
  { path: "overview", label: "Overview", icon: "grid" },
  { path: "console", label: "Console", icon: "terminal" },
  { path: "players", label: "Players", icon: "users" },
  { path: "mods", label: "Mods and plugins", icon: "blocks" },
  { path: "backups", label: "Backups", icon: "package" },
  { path: "maintenance", label: "Maintenance", icon: "shield" },
  { path: "files", label: "Files", icon: "folder" },
  { path: "world-care", label: "World Care", icon: "leaf" },
  { path: "schedule", label: "Schedule", icon: "clock" },
  { path: "settings", label: "Settings", icon: "sliders" },
];

export function AppShell({ onLogout, role = "owner" }: { onLogout: () => void; role?: AppRole }) {
  const { pathname } = useLocation();
  const match = useMatch("/servers/:profileId/*");
  const profileId = match?.params.profileId ?? "";
  const navRef = useRef<HTMLElement>(null);
  // Each page is its own route now, so it should open at the top rather than inherit
  // the scroll position of the page the owner came from.
  useEffect(() => { window.scrollTo({ top: 0, behavior: "instant" }); }, [pathname]);
  // Keep the open server's tools reachable from Servers and System too, so leaving a
  // workspace is never a one-way trip.
  const [recentId, setRecentId] = useState("");
  useEffect(() => { if (profileId) setRecentId(profileId); }, [profileId]);
  const eventsConnected = useServerEvents();
  const [themePref, setThemePref] = useTheme();
  const [quickJumpOpen, setQuickJumpOpen] = useState(false);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setQuickJumpOpen(open => !open);
        return;
      }
      if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        const target = event.target as HTMLElement | null;
        const tag = target?.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target?.isContentEditable) return;
        event.preventDefault();
        setQuickJumpOpen(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const state = useQuery({ queryKey: ["state"], queryFn: () => api<ProcessState>("/server/state"), refetchInterval: eventsConnected ? false : 1000 });
  const profiles = useQuery({ queryKey: ["profiles"], queryFn: () => api<Profile[]>("/profiles") });
  const notifications = useQuery({ queryKey: ["notifications"], queryFn: () => api<LocalNotifications>("/notifications"), refetchInterval: eventsConnected ? 60_000 : 30_000 });
  const profile = profiles.data?.find(entry => entry.id === (profileId || recentId));
  // On narrow screens the sidebar becomes a horizontally scrolling row; without
  // this, landing on a page whose nav item sits off-screen gives no clue where
  // you are or that there is more to scroll to. The server nav only exists once
  // `profile` resolves, which can happen after `pathname` already settled, so
  // this must also re-run once that nav actually appears.
  useEffect(() => {
    navRef.current?.querySelector<HTMLElement>("a.active")?.scrollIntoView({
      behavior: "instant" as ScrollBehavior, inline: "center", block: "nearest",
    });
  }, [pathname, profile]);
  const snapshot = state.data ?? { state: "UNKNOWN" as const, pid: null, exit_code: null, reason: "Checking server state" };
  const scope = profileId && profile ? scopeFor(profile, snapshot, profiles.data ?? []) : null;

  async function logout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      // Sign out locally even if the backend request fails.
    } finally {
      clearCsrf();
      onLogout();
    }
  }

  const visibleWorkspaceNav = role === "owner" ? workspaceNav : workspaceNav.filter(item => item.to !== "/system");
  const visibleServerNav = role === "owner" ? serverNav : serverNav.filter(item => ["overview", "players", "backups", "world-care"].includes(item.path));
  return <RoleContext.Provider value={role}><div className="app-shell">
    <header className="topbar">
      <NavLink className="brand" to="/servers" aria-label="Blockstead home"><BrandMark /><span className="brand-copy">Blockstead<small>Minecraft server care</small></span></NavLink>
      {scope && <div className="server-summary"><span className="summary-label">{scope.profile.name}</span><StatusBadge state={scope.state} /></div>}
      <div className={`topbar-tools${scope ? "" : " topbar-tools--alone"}`}>
        <button
          type="button"
          className="quick-jump-trigger"
          aria-label="Quick jump"
          onClick={() => setQuickJumpOpen(true)}
        >
          <span>Quick jump</span>
          <kbd>Ctrl K</kbd>
        </button>
        <span
          className={`live-pill${eventsConnected ? " live-pill--on" : ""}`}
          title={eventsConnected ? "Live push updates connected" : "Using periodic polling"}
        >
          <i aria-hidden="true" />
          {eventsConnected ? "Live" : "Sync"}
        </span>
        <label className="theme-control">
          <span className="sr-only">Color theme</span>
          <select
            aria-label="Color theme"
            className="theme-select"
            value={themePref}
            onChange={event => setThemePref(event.target.value as ThemePreference)}
          >
            <option value="system">Theme: System</option>
            <option value="light">Theme: Overworld Paper</option>
            <option value="dark">Theme: Dark Forest</option>
            <option value="nether">Theme: Nether Ember</option>
            <option value="end">Theme: End Amethyst</option>
          </select>
        </label>
        <Button className="button--quiet sign-out" onClick={() => void logout()}>Sign out</Button>
      </div>
    </header>
    <div className="layout">
      <aside className="sidebar">
        <nav aria-label="Main navigation" ref={navRef}>
          <p className="nav-heading">Workspace</p>
          {visibleWorkspaceNav.map(item => <NavLink key={item.to} to={item.to} end={item.end} data-walkthrough={item.label.toLowerCase()} className={({ isActive }) => isActive ? "active" : ""}><NavIcon name={item.icon} /><span>{item.label}</span>{item.to === "/activity" && !!notifications.data?.unread_count && <small className="nav-count" aria-label={`${notifications.data.unread_count} notifications`}>{notifications.data.unread_count}</small>}</NavLink>)}
          {profile && <>
            <p className="nav-heading nav-heading--server" title={profile.name}>{profile.name}</p>
            {visibleServerNav.map(item => <NavLink key={item.path} to={`/servers/${profile.id}/${item.path}`} className={({ isActive }) => isActive ? "active" : ""}><NavIcon name={item.icon} /><span>{item.label}</span></NavLink>)}
          </>}
          <span className="sidebar-scroll-hint" aria-hidden="true" />
        </nav>
        <div className="privacy-card" data-walkthrough="privacy"><span className="privacy-card__icon" aria-hidden="true">◆</span><div><strong>Local by design</strong><small>Your server data stays on this machine.</small></div></div>
      </aside>
      <main id="main">
        <UpdateNotice />
        <Outlet />
        <footer className="app-footer"><BrandMark small /><p><strong>Blockstead</strong><br />Quiet, local care for your Minecraft world.</p></footer>
      </main>
    </div>
    <QuickJumpModal
      open={quickJumpOpen}
      onClose={() => setQuickJumpOpen(false)}
      role={role}
      profiles={profiles.data ?? []}
      onSelectTheme={setThemePref}
    />
  </div></RoleContext.Provider>;
}
