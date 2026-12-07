export function TpsGauge({ tps }: { tps: number }) {
  const clamped = Math.min(20, Math.max(0, tps));
  const ratio = clamped / 20;
  const radius = 24;
  const circumference = Math.PI * radius;
  const dashOffset = circumference * (1 - ratio);
  const tone = clamped >= 19.5 ? "ok" : clamped >= 17 ? "warn" : "danger";

  return (
    <svg
      className={`tps-gauge tps-gauge--${tone}`}
      width="64"
      height="38"
      viewBox="0 0 64 38"
      role="img"
      aria-label={`TPS gauge ${tps.toFixed(2)} of 20.00`}
    >
      <path
        className="tps-gauge__track"
        d="M 8 32 A 24 24 0 0 1 56 32"
        fill="none"
        strokeWidth="6"
        strokeLinecap="round"
      />
      <path
        className="tps-gauge__fill"
        d="M 8 32 A 24 24 0 0 1 56 32"
        fill="none"
        strokeWidth="6"
        strokeLinecap="round"
        strokeDasharray={circumference}
        strokeDashoffset={dashOffset}
      />
    </svg>
  );
}
