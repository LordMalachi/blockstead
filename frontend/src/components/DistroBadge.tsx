const DISTRO_LABELS: Record<string, string> = {
  paper: "Paper",
  fabric: "Fabric",
  vanilla: "Vanilla",
  forge: "Forge",
  neoforge: "NeoForge",
  quilt: "Quilt",
  unknown: "Unknown",
};

function distroKey(distribution: string): string {
  const normalized = distribution.trim().toLowerCase();
  return normalized in DISTRO_LABELS ? normalized : "unknown";
}

function distroLabel(distribution: string): string {
  const key = distroKey(distribution);
  return DISTRO_LABELS[key] ?? "Unknown";
}

export function DistroBadge({
  distribution,
  version,
}: {
  distribution: string;
  version?: string | null;
}) {
  const key = distroKey(distribution);
  return (
    <span className={`distro-pill distro-pill--${key}`}>
      <span>{distroLabel(distribution)}</span>
      {version && <small>{version}</small>}
    </span>
  );
}
