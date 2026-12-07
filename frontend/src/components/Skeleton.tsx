export function SkeletonLine({ width = "100%", height = ".9rem" }: { width?: string; height?: string }) {
  return <span className="skeleton-line" style={{ width, height }} aria-hidden="true" />;
}

export function PageSkeleton({ label = "Loading…" }: { label?: string }) {
  return (
    <section className="card skeleton-card" aria-busy="true">
      <p className="empty-note">{label}</p>
      <div className="skeleton-stack" aria-hidden="true">
        <SkeletonLine width="34%" height=".75rem" />
        <SkeletonLine width="62%" height="1.35rem" />
        <SkeletonLine width="92%" />
        <SkeletonLine width="78%" />
      </div>
    </section>
  );
}

export function OverviewSkeleton({ error }: { error?: Error | null }) {
  return (
    <>
      <section className="card skeleton-card" aria-busy={!error}>
        <p className="empty-note">Building the server overview…</p>
        {error ? (
          <p className="error">{error.message}</p>
        ) : (
          <div className="skeleton-grid" aria-hidden="true">
            <div className="skeleton-tile"><SkeletonLine width="45%" height=".7rem" /><SkeletonLine width="75%" height="1.15rem" /></div>
            <div className="skeleton-tile"><SkeletonLine width="55%" height=".7rem" /><SkeletonLine width="85%" height="1.15rem" /></div>
            <div className="skeleton-tile"><SkeletonLine width="40%" height=".7rem" /><SkeletonLine width="60%" height="1.15rem" /></div>
            <div className="skeleton-tile"><SkeletonLine width="50%" height=".7rem" /><SkeletonLine width="70%" height="1.15rem" /></div>
          </div>
        )}
      </section>
    </>
  );
}
