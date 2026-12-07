export type MetricTone = "ok" | "warn" | "danger";

export function toneForPercent(value: number, warnAt = 80, dangerAt = 92): MetricTone {
  if (value >= dangerAt) return "danger";
  if (value >= warnAt) return "warn";
  return "ok";
}
