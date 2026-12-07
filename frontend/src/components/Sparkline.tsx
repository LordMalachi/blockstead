import { useId, useState, type MouseEvent } from "react";
import { toneForPercent, type MetricTone } from "../lib/metrics";

export function MetricBar({
  value,
  tone,
}: {
  value: number;
  tone?: MetricTone;
}) {
  const clamped = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
  const resolvedTone = tone ?? toneForPercent(clamped);
  return (
    <div className={`metric-bar metric-bar--${resolvedTone}`} aria-hidden="true">
      <div className="metric-bar__fill" style={{ width: `${clamped.toFixed(1)}%` }} />
    </div>
  );
}

export interface SparklineSample {
  value: number | null;
  at?: string;
}

export function Sparkline({
  samples,
  label,
  percent = false,
  formatValue,
}: {
  samples: SparklineSample[];
  label: string;
  percent?: boolean;
  formatValue?: (value: number) => string;
}) {
  const gradId = useId();
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const present = samples.filter((sample): sample is { value: number; at?: string } => sample.value != null);

  if (!present.length) {
    return <div className="sparkline sparkline--empty"><span>No samples yet</span></div>;
  }

  const lower = percent ? 0 : Math.min(...present.map(sample => sample.value));
  const maxRaw = Math.max(...present.map(sample => sample.value));
  const upperValue = percent ? 100 : maxRaw;
  const upper = upperValue === lower ? lower + 1 : upperValue;
  const latest = present[present.length - 1].value;
  const tone = percent ? toneForPercent(latest) : "ok";

  const coords = present.map((sample, index) => {
    const x = present.length === 1 ? 80 : index * (160 / (present.length - 1));
    const y = 40 - ((sample.value - lower) / (upper - lower)) * 34;
    return { x, y, ...sample };
  });

  const polyline = coords.map(point => `${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(" ");
  const areaPath = coords.length > 1
    ? `M ${coords[0].x.toFixed(1)} 42 L ${coords.map(point => `${point.x.toFixed(1)} ${point.y.toFixed(1)}`).join(" L ")} L ${coords[coords.length - 1].x.toFixed(1)} 42 Z`
    : "";

  const active = hoverIndex != null && coords[hoverIndex] ? coords[hoverIndex] : null;
  const fmt = formatValue ?? (percent ? (value: number) => `${value.toFixed(0)}%` : (value: number) => String(value));

  function handleMove(event: MouseEvent<SVGSVGElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || coords.length <= 1) {
      setHoverIndex(0);
      return;
    }
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    setHoverIndex(Math.round(ratio * (coords.length - 1)));
  }

  return (
    <div className="sparkline-wrap">
      <svg
        className={`sparkline sparkline--${tone}`}
        viewBox="0 0 160 44"
        role="img"
        aria-label={label}
        preserveAspectRatio="none"
        onMouseMove={handleMove}
        onMouseLeave={() => setHoverIndex(null)}
      >
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopOpacity="0.28" />
            <stop offset="100%" stopOpacity="0" />
          </linearGradient>
        </defs>
        <path className="sparkline__baseline" d="M0 42 H160" />
        {areaPath && <path className="sparkline__area" d={areaPath} fill={`url(#${gradId})`} />}
        <polyline points={polyline} />
        {active && (
          <>
            <line className="sparkline__guide" x1={active.x} y1={2} x2={active.x} y2={42} />
            <circle className="sparkline__dot" cx={active.x} cy={active.y} r="3" />
          </>
        )}
      </svg>
      <div className="sparkline__meta" aria-live="off">
        {active ? (
          <span>
            <strong>{fmt(active.value)}</strong>
            {active.at ? ` · ${new Date(active.at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}` : ""}
          </span>
        ) : coords.length > 1 ? (
          <span>Peak {fmt(maxRaw)}</span>
        ) : (
          <span>Single sample</span>
        )}
      </div>
    </div>
  );
}
