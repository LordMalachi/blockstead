import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { api, getCsrf, setOnAuthExpired, type AppRole, type Session } from "./api/client";
import { OverviewSkeleton, PageSkeleton } from "./components/Skeleton";
import { AuthPage } from "./features/auth/AuthPage";
import { WalkthroughProvider } from "./features/help/Walkthrough";
import { ServerLayout } from "./features/servers/ServerLayout";
import {
  BackupsPage,
  FilesPage,
  MaintenancePage,
  ModsPage,
  PlayersPage,
  SchedulePage,
  SettingsPage,
  WorldCarePage,
} from "./features/servers/ServerPages";
import { ServersPage } from "./features/servers/ServersPage";
import { AppShell } from "./features/shell/AppShell";
import { useRole } from "./features/shell/role";

const OverviewPage = lazy(() =>
  import("./features/servers/OverviewPage").then(mod => ({ default: mod.OverviewPage })),
);
const ConsolePage = lazy(() =>
  import("./features/console/ConsolePage").then(mod => ({ default: mod.ConsolePage })),
);
const SystemPage = lazy(() =>
  import("./features/system/SystemPage").then(mod => ({ default: mod.SystemPage })),
);
const AccountPage = lazy(() =>
  import("./features/system/AccountPage").then(mod => ({ default: mod.AccountPage })),
);
const ActivityPage = lazy(() =>
  import("./features/activity/ActivityPage").then(mod => ({ default: mod.ActivityPage })),
);
const HelpPage = lazy(() =>
  import("./features/help/HelpPage").then(mod => ({ default: mod.HelpPage })),
);

function LazyRoute({ children }: { children: ReactNode }) {
  return <Suspense fallback={<PageSkeleton />}>{children}</Suspense>;
}

type View = "loading" | "setup" | "login" | "dashboard";
function OwnerRoute({ children }: { children: ReactNode }) {
  return useRole() === "owner" ? children : <Navigate to="/servers" replace />;
}
export default function App() {
  const client = useQueryClient();
  const [view, setView] = useState<View>("loading");
  const [role, setRole] = useState<AppRole>("viewer");
  useEffect(() => {
    api<{ needs_setup: boolean }>("/setup/status")
      .then(result => {
        if (result.needs_setup) {
          setView("setup");
        } else if (getCsrf()) {
          api<Session>("/auth/me")
            .then(session => {
              setRole(session.role ?? "owner");
              setView("dashboard");
            })
            .catch(() => setView("login"));
        } else {
          setView("login");
        }
      })
      .catch(() => setView("login"));
  }, []);
  // A session that expires mid-use must return the user to sign-in and clear
  // cached data so a subsequent viewer login never inherits cached owner state.
  useEffect(() => {
    setOnAuthExpired(() => {
      client.clear();
      setRole("viewer");
      setView(current => (current === "dashboard" ? "login" : current));
    });
    return () => setOnAuthExpired(null);
  }, [client]);
  if (view === "loading") return <main className="loading"><p>Opening Blockstead…</p></main>;
  if (view === "setup" || view === "login") {
    return (
      <AuthPage
        setup={view === "setup"}
        onSuccess={session => {
          if (session?.role) {
            setRole(session.role);
            setView("dashboard");
            return;
          }
          void api<Session>("/auth/me")
            .then(current => {
              setRole(current.role ?? "owner");
              setView("dashboard");
            })
            .catch(() => {
              setRole("viewer");
              setView("login");
            });
        }}
      />
    );
  }
  return <WalkthroughProvider><Routes>
    <Route element={<AppShell role={role} onLogout={() => { client.clear(); setRole("viewer"); setView("login"); }} />}>
      <Route index element={<Navigate to="/servers" replace />} />
      <Route path="servers" element={<ServersPage />} />
      <Route path="servers/:profileId" element={<ServerLayout />}>
        <Route index element={<Navigate to="overview" replace />} />
        <Route path="overview" element={<Suspense fallback={<OverviewSkeleton />}><OverviewPage /></Suspense>} />
        <Route path="console" element={<OwnerRoute><LazyRoute><ConsolePage /></LazyRoute></OwnerRoute>} />
        <Route path="players" element={<PlayersPage />} />
        <Route path="mods" element={<OwnerRoute><ModsPage /></OwnerRoute>} />
        <Route path="backups" element={<BackupsPage />} />
        <Route path="maintenance" element={<OwnerRoute><MaintenancePage /></OwnerRoute>} />
        <Route path="schedule" element={<OwnerRoute><SchedulePage /></OwnerRoute>} />
        <Route path="settings" element={<OwnerRoute><SettingsPage /></OwnerRoute>} />
        <Route path="files" element={<OwnerRoute><FilesPage /></OwnerRoute>} />
        <Route path="world-care" element={<WorldCarePage />} />
      </Route>
      <Route path="system" element={<OwnerRoute><LazyRoute><SystemPage /></LazyRoute></OwnerRoute>} />
      <Route path="account" element={<LazyRoute><AccountPage /></LazyRoute>} />
      <Route path="activity" element={<LazyRoute><ActivityPage /></LazyRoute>} />
      <Route path="help" element={<LazyRoute><HelpPage /></LazyRoute>} />
      <Route path="*" element={<Navigate to="/servers" replace />} />
    </Route>
  </Routes></WalkthroughProvider>;
}
