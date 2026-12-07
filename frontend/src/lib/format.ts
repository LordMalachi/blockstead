export function formatBytes(bytes: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes, unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

export function formatUptime(seconds: number): string {
  const whole = Math.floor(seconds);
  const hours = Math.floor(whole / 3600), minutes = Math.floor((whole % 3600) / 60);
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${whole % 60}s`;
  return `${whole}s`;
}

export function formatRelativeTime(iso: string, now: number = Date.now()): string {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const diffSeconds = Math.round((now - ts) / 1000);
  if (diffSeconds >= 0) {
    if (diffSeconds < 45) return "Just now";
    if (diffSeconds < 3600) return `${Math.max(1, Math.round(diffSeconds / 60))}m ago`;
    if (diffSeconds < 86400) return `${Math.round(diffSeconds / 3600)}h ago`;
    if (diffSeconds < 86400 * 30) return `${Math.round(diffSeconds / 86400)}d ago`;
    return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(new Date(ts));
  }
  const abs = -diffSeconds;
  if (abs < 45) return "Soon";
  if (abs < 3600) return `in ${Math.max(1, Math.round(abs / 60))}m`;
  if (abs < 86400) return `in ${Math.round(abs / 3600)}h`;
  return `in ${Math.round(abs / 86400)}d`;
}
