import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiUpload, type ImportScan, type ImportUploadResult, type ImportUploadStartResult, type PlayersView, type ProcessState, type Profile, type ProfileDeleteResult, type ProfileRemovalReview, type Schedule } from "../../api/client";
import { useEventsConnected } from "../../api/useServerEvents";
import { Button } from "../../components/Button";
import { FieldNotice, useFieldErrors } from "../../components/FieldError";
import { StatusBadge } from "../../components/StatusBadge";
import { formatBytes } from "../../lib/format";
import { uploadBatches } from "../../lib/upload";
import { ModpacksPanel } from "../extensions/ModpacksPanel";
import { FirstServerChooser, type FirstServerPath } from "./FirstServerChooser";
import { scopeFor, type ServerScope } from "./scope";
import { ProvisionPanel } from "./ProvisionPanel";
import { SavedSetupsPanel } from "./SavedSetupsPanel";
import { useRole } from "../shell/role";
import { normalizeServerDirectoryName } from "../../lib/server-directory";

const folderInputProps: Record<string, string> = { webkitdirectory: "" };

function nextScheduled(schedule: Schedule | undefined): string {
  const upcoming = schedule?.next_executions[0];
  if (!upcoming) return "No schedule";
  const at = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" }).format(new Date(upcoming.at));
  return `${upcoming.label} ${at}`;
}

function ServerCard({ scope, allowlist, schedule, onAction, onRemove, owner }: { scope: ServerScope; allowlist: number | null; schedule: Schedule | undefined; onAction: (endpoint: string, body?: object) => void; onRemove: (profile: Profile) => void; owner: boolean }) {
  const { profile } = scope;
  return <article className="server-card">
    <div className="server-card__head">
      <div><h3><Link to={`/servers/${profile.id}/overview`}>{profile.name}</Link></h3><p>{profile.distribution}{profile.loader_version ? ` ${profile.loader_version}` : ""} · {profile.minecraft_version ?? "version unknown"}</p></div>
      <StatusBadge state={scope.state} />
    </div>
    <dl className="server-card__facts">
      <div><dt>Allowlist</dt><dd>{allowlist ?? "—"}</dd></div>
      <div><dt>Next schedule</dt><dd>{nextScheduled(schedule)}</dd></div>
      <div><dt>Last backup</dt><dd>No history yet</dd></div>
    </dl>
    {owner && <div className="server-card__actions">
      {scope.isActive && ["RUNNING", "STARTING", "DEGRADED"].includes(scope.state)
        ? <Button className="button--secondary" onClick={() => onAction("/server/stop")}>Stop safely</Button>
        : <Button disabled={!scope.canStart} onClick={() => onAction("/server/start", { profile_id: profile.id, mode: "normal" })}>Start server</Button>}
      <Link className="button button--quiet" to={`/servers/${profile.id}/overview`}>Open workspace</Link>
      <Button className="button--quiet button--small" disabled={scope.isActive} onClick={() => onRemove(profile)}>Remove server</Button>
    </div>}
    {profile.distribution === "unknown" && <small className="warning-note">Blockstead could not identify a launchable server in this folder. Re-import the complete server folder before starting or migrating it.</small>}
    {scope.occupant && <small className="muted-note">{scope.reason}</small>}
  </article>;
}

export function ServersPage() {
  const client = useQueryClient();
  const navigate = useNavigate();
  const role = useRole();
  const owner = role === "owner";
  const [path, setPath] = useState("");
  const [importName, setImportName] = useState("My Server");
  const [firstServerPath, setFirstServerPath] = useState<FirstServerPath>("create");
  const [scan, setScan] = useState<ImportScan | null>(null);
  const [uploadFiles, setUploadFiles] = useState<File[]>([]);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  // Overrides the folder name Blockstead would otherwise derive from the chosen folder
  // (or the profile name). There's no free-text "folder name" control for a directory
  // picker to type into, so a rejected upload's suggested name lands here instead —
  // "Use suggested name" is still a one-click fix, it just aims at this instead of a
  // text input's value.
  const [uploadDirectoryOverride, setUploadDirectoryOverride] = useState<string | null>(null);
  const uploadFieldErrors = useFieldErrors();
  const [notice, setNotice] = useState("");
  const [removing, setRemoving] = useState<Profile | null>(null);
  const [removeFiles, setRemoveFiles] = useState(false);
  const [removeConfirmation, setRemoveConfirmation] = useState("");
  const eventsConnected = useEventsConnected();
  const state = useQuery({ queryKey: ["state"], queryFn: () => api<ProcessState>("/server/state"), refetchInterval: eventsConnected ? false : 1000 });
  const profiles = useQuery({ queryKey: ["profiles"], queryFn: () => api<Profile[]>("/profiles") });
  const removalReview = useQuery({
    queryKey: ["profile-removal", removing?.id],
    queryFn: () => {
      if (!removing) throw new Error("Choose a server to review.");
      return api<ProfileRemovalReview>(`/profiles/${removing.id}/removal-review`);
    },
    enabled: removing != null,
  });
  const schedules = useQuery({ queryKey: ["schedules"], queryFn: () => api<Schedule[]>("/schedules") });
  const rosters = useQueries({
    queries: (profiles.data ?? []).map(profile => ({ queryKey: ["players", profile.id], queryFn: () => api<PlayersView>(`/profiles/${profile.id}/players`) })),
  });
  const action = useMutation({
    mutationFn: ({ endpoint, body }: { endpoint: string; body?: object }) => api<unknown>(endpoint, { method: "POST", body: body ? JSON.stringify(body) : undefined }),
    onSuccess: () => {
      setNotice("");
      void client.invalidateQueries({ queryKey: ["state"] });
      void client.invalidateQueries({ queryKey: ["profiles"] });
    },
    onError: error => setNotice(error.message),
  });
  const remove = useMutation({
    mutationFn: ({ profile, deleteFiles }: { profile: Profile; deleteFiles: boolean }) => api<ProfileDeleteResult>(`/profiles/${profile.id}`, {
      method: "DELETE",
      body: JSON.stringify({ confirm_name: profile.name, delete_files: deleteFiles }),
    }),
    onSuccess: async result => {
      setRemoving(null);
      setRemoveConfirmation("");
      setRemoveFiles(false);
      setNotice(result.detail);
      client.setQueryData<Profile[]>(["profiles"], current => current?.filter(profile => profile.id !== result.id));
      await Promise.all([
        client.invalidateQueries({ queryKey: ["profiles"] }),
        client.invalidateQueries({ queryKey: ["schedules"] }),
        client.invalidateQueries({ queryKey: ["activity"] }),
        client.invalidateQueries({ predicate: query => query.queryKey.includes(result.id) }),
      ]);
    },
  });

  async function doScan(event: FormEvent) {
    event.preventDefault(); setNotice("");
    try { setScan(await api<ImportScan>("/imports/scan", { method: "POST", body: JSON.stringify({ path }) })); }
    catch (error) { setNotice(error instanceof Error ? error.message : "Scan failed."); }
  }
  async function uploadFolder(event: FormEvent) {
    event.preventDefault(); setNotice(""); uploadFieldErrors.clear();
    if (!uploadFiles.length) return;
    const totalBytes = uploadFiles.reduce((sum, file) => sum + file.size, 0) || 1;
    const base = normalizeServerDirectoryName(uploadDirectoryOverride ?? (uploadFiles[0].webkitRelativePath.split("/")[0] || importName));
    setUploadProgress(0);
    let uploadId = "";
    try {
      let directory = base;
      let started: ImportUploadStartResult | null = null;
      for (let attempt = 1; attempt <= 5 && !started; attempt += 1) {
        directory = attempt === 1 ? base : `${base}-${attempt}`;
        try { started = await api<ImportUploadStartResult>("/imports/uploads", { method: "POST", body: JSON.stringify({ directory_name: directory }) }); }
        catch (error) {
          if (attempt === 5 || !(error instanceof Error) || !error.message.includes("already exists")) throw error;
        }
      }
      if (!started) throw new Error("The upload could not start.");
      uploadId = started.upload_id;
      let doneBytes = 0;
      for (const batch of uploadBatches(uploadFiles)) {
        const form = new FormData();
        for (const file of batch) form.append("files", file, file.webkitRelativePath || file.name);
        const batchBytes = batch.reduce((sum, file) => sum + file.size, 0);
        await apiUpload(`/imports/uploads/${uploadId}/files`, form, (loaded, total) => {
          setUploadProgress(Math.min(1, (doneBytes + batchBytes * (loaded / total)) / totalBytes));
        });
        doneBytes += batchBytes;
        setUploadProgress(Math.min(1, doneBytes / totalBytes));
      }
      const created = await api<ImportUploadResult>(`/imports/uploads/${uploadId}/finish`, { method: "POST", body: JSON.stringify({ name: importName, directory_name: directory }) });
      uploadFieldErrors.clear();
      setUploadDirectoryOverride(null);
      await client.invalidateQueries({ queryKey: ["profiles"] });
      void navigate(`/servers/${created.id}/overview`);
    } catch (error) {
      if (uploadId) void api(`/imports/uploads/${uploadId}`, { method: "DELETE" }).catch(() => undefined);
      setUploadProgress(null);
      setNotice(error instanceof Error ? error.message : "The import upload failed.");
      uploadFieldErrors.setFromError(error);
    }
  }
  async function importProfile() {
    if (!scan) return;
    try {
      const created = await api<{ id: string }>("/profiles", { method: "POST", body: JSON.stringify({ name: importName, path: scan.canonical_path }) });
      setScan(null);
      await client.invalidateQueries({ queryKey: ["profiles"] });
      void navigate(`/servers/${created.id}/overview`);
    } catch (error) { setNotice(error instanceof Error ? error.message : "Import failed."); }
  }

  const list = profiles.data ?? [];
  const snapshot = state.data ?? { state: "UNKNOWN" as const, pid: null, exit_code: null, reason: "Checking server state" };
  const hostFree = ["STOPPED", "CRASHED"].includes(snapshot.state);
  const uploadDirectoryError = uploadFieldErrors.get("directory_name");
  const effectiveUploadDirectory = uploadFiles.length
    ? normalizeServerDirectoryName(uploadDirectoryOverride ?? (uploadFiles[0].webkitRelativePath.split("/")[0] || importName))
    : "";

  return <>
    <section className="page-head">
      <div><p className="eyebrow">Your servers</p><h1>Servers</h1><p>Every Minecraft world Blockstead looks after on this computer. Open one to reach its console, players, schedule, and settings.</p></div>
    </section>
    {notice && <div className="error page-notice" role="alert">{notice}</div>}
    {list.length > 0 && <div className="server-grid">{list.map((profile, index) => <ServerCard key={profile.id} scope={scopeFor(profile, snapshot, list)} allowlist={rosters[index]?.data?.allowlist.readable ? rosters[index].data.allowlist.players.length : null} schedule={schedules.data?.find(entry => entry.profile_id === profile.id)} owner={owner} onAction={(endpoint, body) => action.mutate({ endpoint, body })} onRemove={profileToRemove => { setRemoving(profileToRemove); setRemoveFiles(false); setRemoveConfirmation(""); }} />)}</div>}
    {!owner && <section className="card"><p className="eyebrow">Trusted helper view</p><h2>Operations summary</h2><p>This account can review server health, players, backups, activity, schedules, alerts, performance, and World Care evidence. Server changes, raw files, console access, and recovery actions stay with the owner.</p></section>}
    {owner && list.length === 0 && <FirstServerChooser value={firstServerPath} onChange={setFirstServerPath} />}
    {owner && (list.length > 0 || firstServerPath === "create") && <ProvisionPanel stopped={hostFree} onCreated={id => { void navigate(`/servers/${id}/overview`); }} />}
    {owner && (list.length > 0 || firstServerPath === "import") && <section className="card" id="import-server">
      <p className="eyebrow">{list.length ? "Add a server" : "First safe workflow"}</p>
      <h2>Import a server folder</h2>
      <p>Choose your complete Minecraft server folder — on your Desktop, in Downloads, or anywhere else on this computer. Blockstead copies it into its managed home, identifies the server type and version, and never changes the original.</p>
      <form className="inline-form" onSubmit={event => { void uploadFolder(event); }}>
        <label>Profile name<input value={importName} onChange={event => setImportName(event.target.value)} required maxLength={80} /></label>
        <label>Server folder<input type="file" multiple onChange={event => { setUploadFiles(Array.from(event.target.files ?? [])); setUploadDirectoryOverride(null); uploadFieldErrors.clear(); }} {...folderInputProps} {...uploadFieldErrors.controlProps("directory_name")} /></label>
        <Button disabled={!uploadFiles.length || uploadProgress != null}>{uploadProgress != null ? `Copying… ${Math.round(uploadProgress * 100)}%` : "Copy folder in"}</Button>
      </form>
      {uploadDirectoryError && <FieldNotice id={uploadFieldErrors.noticeId("directory_name")} error={uploadDirectoryError} onUseSuggestion={value => { setUploadDirectoryOverride(value); uploadFieldErrors.clear(); }} />}
      {uploadFiles.length > 0 && uploadProgress == null && <p className="muted-note">Ready to copy “{uploadFiles[0].webkitRelativePath.split("/")[0] || importName}” as server folder <code>{effectiveUploadDirectory}</code>: {uploadFiles.length.toLocaleString()} file{uploadFiles.length === 1 ? "" : "s"}, {formatBytes(uploadFiles.reduce((sum, file) => sum + file.size, 0))}.</p>}
      {uploadProgress != null && <progress className="upload-progress" value={Math.round(uploadProgress * 100)} max={100} />}
      <details className="import-advanced">
        <summary>The folder is already inside /srv/minecraft</summary>
        <p>Enter its full path. This scan is read-only: the folder is recorded where it is, without copying or changing anything.</p>
        <form className="inline-form" onSubmit={event => { void doScan(event); }}><label>Full path<input value={path} onChange={event => setPath(event.target.value)} placeholder="/srv/minecraft/my-server" required /></label><Button className="button--secondary">Scan folder</Button></form>
        {scan && <div className="scan-plan"><h3>Import plan</h3><p>Detected: {scan.distribution} {scan.minecraft_version}</p><ul>{scan.plan.map(item => <li key={item}>{item}</li>)}</ul><Button onClick={() => void importProfile()}>Confirm profile record</Button></div>}
      </details>
    </section>}
    {owner && (list.length > 0 || firstServerPath === "modpack") && <ModpacksPanel stopped={hostFree} onCreated={id => { void navigate(`/servers/${id}/overview`); }} />}
    {owner && list.length > 0 && <SavedSetupsPanel profiles={list} />}
    {owner && removing && <div className="troubleshooting-confirmation server-removal" role="dialog" aria-modal="true" aria-labelledby="remove-server-heading">
      <div>
        <p className="eyebrow">Remove server</p>
        <h2 id="remove-server-heading">Review removal of “{removing.name}”</h2>
        <p>Nothing has changed yet. This server must stay stopped while it is removed.</p>
        {removalReview.isLoading && <p className="empty-note">Checking the exact world and backup locations…</p>}
        {removalReview.error && <p className="error" role="alert">{removalReview.error.message}</p>}
        {removalReview.data && <>
          <dl>
            <div><dt>Server folder</dt><dd><code>{removalReview.data.server_directory}</code><small>{removeFiles ? "The entire folder will be permanently deleted." : "The folder stays exactly where it is and can be imported again."}</small></dd></div>
            <div><dt>Recognized worlds</dt><dd>{removalReview.data.worlds.length ? <ul>{removalReview.data.worlds.map(world => <li key={world.path}><code>{world.path}</code> · {formatBytes(world.size_bytes ?? 0)}</li>)}</ul> : "No recognized world folder was found; permanent deletion still removes everything in the server folder."}</dd></div>
            <div><dt>Local Blockstead backups</dt><dd><code>{removalReview.data.local_backup_directory}</code><small>{removeFiles ? "This local backup folder will also be permanently deleted." : "Archive files stay here, but their dashboard history is removed and they are not automatically reattached after a re-import."}</small></dd></div>
            <div><dt>Separate backup copies</dt><dd>{removalReview.data.external_backup_directories.length ? <ul>{removalReview.data.external_backup_directories.map(path => <li key={path}><code>{path}</code></li>)}</ul> : "No separate backup destination is configured."}<small>Separate backup copies are never deleted by this action.</small></dd></div>
          </dl>
          {removalReview.data.delete_files_blockers.length > 0 && <div className="maintenance-blocked" role="alert"><strong>Permanent file deletion is unavailable</strong><ul>{removalReview.data.delete_files_blockers.map(blocker => <li key={blocker}>{blocker}</li>)}</ul></div>}
        </>}
        <label className="maintenance-booking-toggle"><input type="checkbox" checked={removeFiles} disabled={!removalReview.data?.can_delete_files} onChange={event => setRemoveFiles(event.target.checked)} /><span>Also permanently delete the entire server folder, including every world inside it, and Blockstead’s local backups.</span></label>
        <label>Type <strong>{removing.name}</strong> to confirm<input value={removeConfirmation} onChange={event => setRemoveConfirmation(event.target.value)} autoComplete="off" /></label>
        {remove.error && <p className="error" role="alert">{remove.error.message}</p>}
        <div className="troubleshooting-actions">
          <Button className="button--secondary" disabled={remove.isPending} onClick={() => setRemoving(null)}>Cancel</Button>
          <Button className="button--danger" disabled={remove.isPending || removalReview.isLoading || !removalReview.data?.can_remove_record || removeConfirmation !== removing.name} onClick={() => remove.mutate({ profile: removing, deleteFiles: removeFiles })}>{remove.isPending ? "Removing…" : removeFiles ? "Permanently delete server and worlds" : "Remove from Blockstead"}</Button>
        </div>
      </div>
    </div>}
  </>;
}
