import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getProfileRuntime,
  type ProfileRuntimeSettings,
  type ProfileRuntimeUpdate,
  type Session,
  updateProfileRuntime,
} from "../../api/client";
import { Button } from "../../components/Button";

interface RuntimeDraft {
  minMemory: string;
  maxMemory: string;
  gcPreset: "default" | "aikar_g1gc";
  javaExecutable: string;
  autoRestartOnCrash: boolean;
  autoRestartMaxRetries: number;
}

function draftFrom(runtime: ProfileRuntimeSettings): RuntimeDraft {
  return {
    minMemory: runtime.jvm_min_memory_mb == null ? "" : String(runtime.jvm_min_memory_mb),
    maxMemory: runtime.jvm_max_memory_mb == null ? "" : String(runtime.jvm_max_memory_mb),
    gcPreset: runtime.jvm_gc_preset,
    javaExecutable: runtime.java_executable ?? "",
    autoRestartOnCrash: runtime.auto_restart_on_crash,
    autoRestartMaxRetries: runtime.auto_restart_max_retries,
  };
}

function parseOptionalMemory(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (!/^\d+$/.test(trimmed)) return Number.NaN;
  return Number(trimmed);
}

export function RuntimeSettingsCard({
  profileId,
  running,
}: {
  profileId: string;
  running: boolean;
}) {
  const cache = useQueryClient();
  const runtimeQuery = useQuery({
    queryKey: ["runtime", profileId],
    queryFn: () => getProfileRuntime(profileId),
  });
  const [draft, setDraft] = useState<RuntimeDraft | null>(null);
  const [problem, setProblem] = useState("");
  const [savedNote, setSavedNote] = useState("");

  useEffect(() => {
    setDraft(null);
    setProblem("");
    setSavedNote("");
  }, [profileId]);

  const current = runtimeQuery.data;
  const form = draft ?? (current ? draftFrom(current) : null);
  const dirty = Boolean(current && form && JSON.stringify(form) !== JSON.stringify(draftFrom(current)));
  const isViewer = cache.getQueryData<Session>(["session"])?.role === "viewer";

  const save = useMutation({
    mutationFn: (payload: ProfileRuntimeUpdate) => updateProfileRuntime(profileId, payload),
    onSuccess: updated => {
      setDraft(draftFrom(updated));
      setProblem("");
      setSavedNote(
        running
          ? "Runtime settings saved. Restart the server to apply launch changes."
          : "Runtime settings saved for future server starts.",
      );
      cache.setQueryData(["runtime", profileId], updated);
      void cache.invalidateQueries({ queryKey: ["state"] });
      void cache.invalidateQueries({ queryKey: ["activity"] });
    },
  });

  function updateForm(patch: Partial<RuntimeDraft>) {
    if (!form) return;
    setProblem("");
    setSavedNote("");
    save.reset();
    setDraft({ ...form, ...patch });
  }

  function submit() {
    if (!current || !form) return;
    const minMb = parseOptionalMemory(form.minMemory);
    const maxMb = parseOptionalMemory(form.maxMemory);
    if (Number.isNaN(minMb) || Number.isNaN(maxMb)) {
      setProblem("Enter whole megabytes for JVM heap sizes, or leave blank for automatic defaults.");
      return;
    }
    if ((minMb !== null && minMb < 256) || (maxMb !== null && maxMb < 256)) {
      setProblem("Heap memory must be at least 256 MB when specified.");
      return;
    }
    if (minMb !== null && maxMb !== null && minMb > maxMb) {
      setProblem("Minimum heap memory cannot exceed maximum heap memory.");
      return;
    }
    if (
      (minMb !== null && minMb > current.safe_max_memory_mb) ||
      (maxMb !== null && maxMb > current.safe_max_memory_mb)
    ) {
      setProblem(
        `Requested heap memory exceeds the safe host limit (${current.safe_max_memory_mb} MB of ${current.host_total_memory_mb} MB total RAM).`,
      );
      return;
    }
    save.mutate({
      jvm_min_memory_mb: minMb,
      jvm_max_memory_mb: maxMb,
      jvm_gc_preset: form.gcPreset,
      java_executable: form.javaExecutable || null,
      auto_restart_on_crash: form.autoRestartOnCrash,
      auto_restart_max_retries: form.autoRestartMaxRetries,
    });
  }

  return (
    <section className="card runtime-card" aria-labelledby="runtime-settings-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">JVM &amp; Recovery</p>
          <h2 id="runtime-settings-heading">Runtime &amp; crash protection</h2>
        </div>
        {current && (
          <span>
            Host RAM limit: {current.safe_max_memory_mb} / {current.host_total_memory_mb} MB
          </span>
        )}
      </div>

      {runtimeQuery.isPending && <p className="muted-note">Loading runtime settings…</p>}
      {runtimeQuery.error && <p className="error" role="alert">{runtimeQuery.error.message}</p>}

      {current && form && (
        <>
          {running && current.restart_required && (
            <p className="warning" role="status">{current.restart_detail}</p>
          )}
          <div className="runtime-grid">
            <label>
              Minimum heap (-Xms, MB)
              <input
                type="number"
                min={256}
                max={current.safe_max_memory_mb}
                step={256}
                placeholder="Auto"
                value={form.minMemory}
                onChange={event => updateForm({ minMemory: event.target.value })}
              />
            </label>
            <label>
              Maximum heap (-Xmx, MB)
              <input
                type="number"
                min={256}
                max={current.safe_max_memory_mb}
                step={256}
                placeholder="Auto"
                value={form.maxMemory}
                onChange={event => updateForm({ maxMemory: event.target.value })}
              />
            </label>
            <label>
              Garbage collector preset
              <select
                value={form.gcPreset}
                onChange={event =>
                  updateForm({ gcPreset: event.target.value as "default" | "aikar_g1gc" })
                }
              >
                <option value="default">Default JVM</option>
                <option value="aikar_g1gc">Aikar&apos;s G1GC (recommended for Paper/modded)</option>
              </select>
            </label>
            <label>
              Java runtime
              <select
                value={form.javaExecutable}
                onChange={event => updateForm({ javaExecutable: event.target.value })}
              >
                <option value="">
                  Auto-select recommended
                  {current.required_java_major ? ` (Java ${current.required_java_major}+)` : ""}
                </option>
                {current.available_java_runtimes.map(rt => (
                  <option key={rt.path} value={rt.path}>
                    Java {rt.major} ({rt.version}) — {rt.path}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {current.host_total_memory_mb > 0 && (() => {
            const parsedMin = parseOptionalMemory(form.minMemory);
            const parsedMax = parseOptionalMemory(form.maxMemory);
            const hasExplicit = (parsedMin !== null && !Number.isNaN(parsedMin)) || (parsedMax !== null && !Number.isNaN(parsedMax));
            const effectiveMax = parsedMax !== null && !Number.isNaN(parsedMax)
              ? parsedMax
              : parsedMin !== null && !Number.isNaN(parsedMin)
                ? parsedMin
                : 0;
            const effectiveMin = parsedMin !== null && !Number.isNaN(parsedMin)
              ? Math.min(parsedMin, effectiveMax || parsedMin)
              : 0;
            const total = current.host_total_memory_mb;
            const minPct = Math.min(100, Math.max(0, (effectiveMin / total) * 100));
            const maxPct = Math.min(100, Math.max(minPct, (effectiveMax / total) * 100));
            const ceilingPct = Math.min(100, Math.max(0, (current.safe_max_memory_mb / total) * 100));
            const headroomMb = Math.max(0, total - effectiveMax);
            const ramTone = effectiveMax > current.safe_max_memory_mb
              ? "danger"
              : effectiveMax > current.safe_max_memory_mb * 0.85
                ? "warn"
                : "ok";
            return (
              <div className="ram-budget" aria-label="Host memory budget">
                <div className="ram-budget__head">
                  <span>Host memory budget</span>
                  <small>
                    {hasExplicit
                      ? `Heap: ${effectiveMin.toLocaleString()}–${effectiveMax.toLocaleString()} MB · OS headroom: ${headroomMb.toLocaleString()} MB · Safe ceiling: ${current.safe_max_memory_mb.toLocaleString()} MB`
                      : `Automatic heap sizing · Safe ceiling: ${current.safe_max_memory_mb.toLocaleString()} of ${total.toLocaleString()} MB`}
                  </small>
                </div>
                <div className="ram-budget__track">
                  {maxPct > 0 && <div className={`ram-budget__max ram-budget__max--${ramTone}`} style={{ width: `${maxPct}%` }} />}
                  {minPct > 0 && <div className="ram-budget__min" style={{ width: `${minPct}%` }} />}
                  <span className="ram-budget__ceiling" style={{ left: `${ceilingPct}%` }} title={`Safe ceiling: ${current.safe_max_memory_mb} MB`} />
                </div>
              </div>
            );
          })()}

          <div className="runtime-recovery-row">
            <label className="setting-toggle">
              <input
                type="checkbox"
                checked={form.autoRestartOnCrash}
                onChange={event => updateForm({ autoRestartOnCrash: event.target.checked })}
              />
              <span>Automatically restart after unexpected crashes</span>
            </label>
            {form.autoRestartOnCrash && (
              <label className="runtime-retry-input">
                Max retries in 10 minutes
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={form.autoRestartMaxRetries}
                  onChange={event =>
                    updateForm({
                      autoRestartMaxRetries: Math.min(5, Math.max(1, Number(event.target.value) || 1)),
                    })
                  }
                />
              </label>
            )}
          </div>

          <p className="muted-note">
            Memory and Java changes apply on the next server start. Crash recovery uses exponential
            backoff and stops automatically if the server crashes repeatedly within 10 minutes.
          </p>

          {(problem || save.error) && (
            <p className="error" role="alert">{problem || save.error?.message}</p>
          )}
          {savedNote && !problem && !save.error && (
            <p className="feedback" role="status">{savedNote}</p>
          )}

          <div className="settings-actions">
            <Button
              disabled={isViewer || !dirty || save.isPending}
              onClick={submit}
            >
              {save.isPending ? "Saving…" : "Save runtime settings"}
            </Button>
            {dirty && (
              <Button
                className="button--quiet"
                disabled={save.isPending}
                onClick={() => {
                  setDraft(draftFrom(current));
                  setProblem("");
                  save.reset();
                }}
              >
                Reset
              </Button>
            )}
          </div>
        </>
      )}
    </section>
  );
}
