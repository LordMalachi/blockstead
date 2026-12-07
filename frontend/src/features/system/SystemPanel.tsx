import { useQuery } from "@tanstack/react-query";
import { api, type SystemMetrics } from "../../api/client";
import { CopyableText } from "../../components/CopyableText";
import { SkeletonLine } from "../../components/Skeleton";
import { MetricBar } from "../../components/Sparkline";
import { Tooltip } from "../../components/Tooltip";
import { formatBytes, formatUptime } from "../../lib/format";

export function SystemPanel() {
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: () => api<SystemMetrics>("/system/metrics"), refetchInterval: 2000 });
  const data = metrics.data;
  return (
    <section className="card" id="system">
      <div className="section-heading">
        <div>
          <p className="eyebrow">This computer</p>
          <div className="heading-with-help">
            <h2>System health</h2>
            <Tooltip label="What these measurements include">
              CPU and memory cover the whole computer. Data disk covers the storage volume holding Blockstead’s data. Uptime and process memory cover only this Minecraft server.
            </Tooltip>
          </div>
        </div>
        <span>{data ? "Live" : "Waiting"}</span>
      </div>
      {!data ? (
        <div className="skeleton-stack">
          <p className="empty-note">Collecting the first sample…</p>
          <div className="skeleton-grid" aria-hidden="true">
            <div className="skeleton-tile"><SkeletonLine width="45%" height=".7rem" /><SkeletonLine width="75%" height="1.2rem" /></div>
            <div className="skeleton-tile"><SkeletonLine width="55%" height=".7rem" /><SkeletonLine width="85%" height="1.2rem" /></div>
            <div className="skeleton-tile"><SkeletonLine width="40%" height=".7rem" /><SkeletonLine width="65%" height="1.2rem" /></div>
            <div className="skeleton-tile"><SkeletonLine width="50%" height=".7rem" /><SkeletonLine width="60%" height="1.2rem" /></div>
          </div>
        </div>
      ) : (
        <>
          <div className="metrics metrics--panel" aria-label="Host metrics">
            <article><span>Host CPU</span><strong>{data.cpu_percent.toFixed(0)}%</strong><MetricBar value={data.cpu_percent} /></article>
            <article><span>Host memory</span><strong>{data.memory.percent.toFixed(0)}%</strong><small>{formatBytes(data.memory.used_bytes)} of {formatBytes(data.memory.total_bytes)}</small><MetricBar value={data.memory.percent} /></article>
            <article><span>Data disk</span><strong>{data.disk.percent.toFixed(0)}%</strong><small>{formatBytes(data.disk.used_bytes)} of {formatBytes(data.disk.total_bytes)}</small><MetricBar value={data.disk.percent} /></article>
            <article><span>Server uptime</span><strong>{data.process.uptime_seconds != null ? formatUptime(data.process.uptime_seconds) : "—"}</strong>{data.process.memory_bytes != null && <small>{formatBytes(data.process.memory_bytes)} in use</small>}</article>
          </div>
          <div className="storage-paths">
            <CopyableText label="Data lives at" value={data.storage.data_dir} />
            <CopyableText label="Servers live at" value={data.storage.server_root} />
          </div>
        </>
      )}
      <small className="muted-note">CPU and memory describe the Blockstead computer. Data disk describes the storage volume holding Blockstead’s private data; server uptime tracks only Minecraft.</small>
    </section>
  );
}
