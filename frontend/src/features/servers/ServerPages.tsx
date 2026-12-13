import { lazy, Suspense } from "react";
import { PageSkeleton } from "../../components/Skeleton";
import { useServerScope } from "./scope";

const BackupsPanel = lazy(() =>
  import("../backups/BackupsPanel").then(mod => ({ default: mod.BackupsPanel })),
);
const ExtensionsPanel = lazy(() =>
  import("../extensions/ExtensionsPanel").then(mod => ({ default: mod.ExtensionsPanel })),
);
const FilesPanel = lazy(() =>
  import("../files/FilesPanel").then(mod => ({ default: mod.FilesPanel })),
);
const MaintenancePanel = lazy(() =>
  import("../maintenance/MaintenancePanel").then(mod => ({ default: mod.MaintenancePanel })),
);
const PlayersPanel = lazy(() =>
  import("../players/PlayersPanel").then(mod => ({ default: mod.PlayersPanel })),
);
const SchedulePanel = lazy(() =>
  import("../schedule/SchedulePanel").then(mod => ({ default: mod.SchedulePanel })),
);
const MinecraftVersionCard = lazy(() =>
  import("../settings/MinecraftVersionCard").then(mod => ({ default: mod.MinecraftVersionCard })),
);
const RuntimeSettingsCard = lazy(() =>
  import("../settings/RuntimeSettingsCard").then(mod => ({ default: mod.RuntimeSettingsCard })),
);
const SettingsPanel = lazy(() =>
  import("../settings/SettingsPanel").then(mod => ({ default: mod.SettingsPanel })),
);
const WorldCareWorkspace = lazy(() =>
  import("../worldcare/WorldCarePage").then(mod => ({ default: mod.WorldCarePage })),
);

function SectionFallback() {
  return <PageSkeleton label="Loading section…" />;
}

export function PlayersPage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><PlayersPanel key={scope.profile.id} profileId={scope.profile.id} running={scope.running} /></Suspense>;
}

export function ModsPage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><ExtensionsPanel distribution={scope.profile.distribution} minecraftVersion={scope.profile.minecraft_version} key={scope.profile.id} profileId={scope.profile.id} stopped={scope.stopped} /></Suspense>;
}

export function SchedulePage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><SchedulePanel key={scope.profile.id} profileId={scope.profile.id} /></Suspense>;
}

export function BackupsPage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><BackupsPanel key={scope.profile.id} profileId={scope.profile.id} running={scope.running} serverState={scope.state} /></Suspense>;
}

export function SettingsPage() {
  const scope = useServerScope();
  // The recorded Minecraft version belongs to the profile rather than to
  // server.properties, so it stays visible even when that file cannot be read.
  return <Suspense fallback={<SectionFallback />}>
    <MinecraftVersionCard key={`ver-${scope.profile.id}`} profile={scope.profile} />
    <RuntimeSettingsCard key={`rt-${scope.profile.id}`} profileId={scope.profile.id} running={scope.running} />
    <SettingsPanel key={`cfg-${scope.profile.id}`} profileId={scope.profile.id} running={scope.running} />
  </Suspense>;
}

export function MaintenancePage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><MaintenancePanel key={scope.profile.id} profileId={scope.profile.id} /></Suspense>;
}

export function FilesPage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><FilesPanel key={scope.profile.id} profileId={scope.profile.id} distribution={scope.profile.distribution} stopped={scope.stopped} /></Suspense>;
}

export function WorldCarePage() {
  const scope = useServerScope();
  return <Suspense fallback={<SectionFallback />}><WorldCareWorkspace key={scope.profile.id} /></Suspense>;
}
