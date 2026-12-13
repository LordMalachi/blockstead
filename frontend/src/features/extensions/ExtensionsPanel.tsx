import { useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  api,
  type CatalogSearch,
  type CatalogVersion,
  type ExtensionEntry,
  type ExtensionRecommendations,
  type ExtensionUpdateRecovery,
  type ExtensionUpdateResult,
  type ExtensionUpdateReviewResponse,
  type ExtensionUpdates,
  type ExtensionsView,
  type LoaderMigrationResult,
  type ManualImportResult,
  type ManualImportReview,
  type SharedMapLowResourceResult,
  type SharedMapView,
} from "../../api/client";
import { Button } from "../../components/Button";
import { FieldNotice } from "../../components/FieldError";
import { useFieldErrors } from "../../components/useFieldErrors";
import { NavIcon } from "../../components/NavIcon";
import { Tooltip } from "../../components/Tooltip";
import { formatBytes } from "../../lib/format";
import { ExtensionGuide } from "./ExtensionGuide";
import { ExtensionRow } from "./ExtensionRow";
import { ModConfigEditor } from "./ModConfigEditor";
import { LoadoutSafetyPanel } from "./LoadoutSafetyPanel";
import { ProjectCard } from "./ProjectCard";
import { WorkshopNav } from "./WorkshopNav";
import { CatalogToolbar } from "./CatalogToolbar";
import "./workshop.css";
import { SharedMapCard, SHARED_MAP_PROJECT_ID } from "./SharedMapCard";
import { SOURCE_LABELS, type CatalogSource } from "./catalog";

export type { CatalogSource };

const MAX_CATALOG_OFFSET = 1000;
const MAX_MANUAL_FILES = 20;
const INVENTORY_STALE_TIME = 5_000;
const CATALOG_STALE_TIME = 60_000;
const SHARED_MAP_STALE_TIME = 5 * 60_000;

interface ActionRequest {
  endpoint: string;
  init: RequestInit;
  success: string;
  afterSuccess?: (result: unknown) => void;
}

interface ExtensionInstallResult {
  batch_id?: string | null;
  warnings?: string[];
}

interface ExtensionsPanelProps {
  profileId: string;
  stopped: boolean;
  distribution?: string;
  minecraftVersion?: string | null;
}

export function ExtensionsPanel({ profileId, stopped, distribution, minecraftVersion }: ExtensionsPanelProps) {
  const client = useQueryClient();
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [notice, setNotice] = useState("");
  const [noticeTone, setNoticeTone] = useState<"success" | "error">("success");
  const curseforgeKeyErrors = useFieldErrors();
  const [chosenCategories, setChosenCategories] = useState<string[]>([]);
  const [sort, setSort] = useState<string>("relevance");
  const [offset, setOffset] = useState(0);
  const [source, setSource] = useState<CatalogSource>("modrinth");
  const [installedQuery, setInstalledQuery] = useState("");
  const [listMode, setListMode] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);
  const [reviewedUpdate, setReviewedUpdate] = useState<ExtensionUpdateReviewResponse | null>(null);
  const [appliedUpdate, setAppliedUpdate] = useState<ExtensionUpdateResult | null>(null);
  const [manualFiles, setManualFiles] = useState<File[]>([]);
  const [manualDragActive, setManualDragActive] = useState(false);
  const [manualReview, setManualReview] = useState<ManualImportReview | null>(null);
  const [acknowledgeUnknown, setAcknowledgeUnknown] = useState(false);
  const [recentBatchIds, setRecentBatchIds] = useState<string[]>([]);
  // Tracks which catalog project the shared `action` mutation is currently
  // installing, so unrelated toggle/remove/bulk actions sharing that same
  // mutation don't make every search result claim to be downloading.
  const [installingProjectId, setInstallingProjectId] = useState<string | null>(null);
  const [migrationContext, setMigrationContext] = useState<LoaderMigrationResult | null>(() => {
    try {
      const raw = sessionStorage.getItem(`blockstead_migration_${profileId}`);
      return raw ? JSON.parse(raw) as LoaderMigrationResult : null;
    } catch {
      return null;
    }
  });
  useEffect(() => {
    try {
      const raw = sessionStorage.getItem(`blockstead_migration_${profileId}`);
      setMigrationContext(raw ? JSON.parse(raw) as LoaderMigrationResult : null);
    } catch {
      setMigrationContext(null);
    }
  }, [profileId]);
  const guideTrigger = useRef<HTMLButtonElement>(null);
  const manualInput = useRef<HTMLInputElement>(null);

  const inventory = useQuery({
    queryKey: ["extensions", profileId],
    queryFn: () => api<ExtensionsView>(`/profiles/${profileId}/extensions`),
    staleTime: INVENTORY_STALE_TIME,
    refetchOnWindowFocus: false,
  });
  // Curated recommendations belong beside the existing catalog; their install
  // and version actions intentionally reuse the same verified workflow.
  const recommendations = useQuery({
    queryKey: ["extension-recommendations", profileId],
    queryFn: () => api<ExtensionRecommendations>(`/profiles/${profileId}/extensions/recommendations`),
    enabled: inventory.data?.directory != null,
    staleTime: CATALOG_STALE_TIME,
    refetchOnWindowFocus: false,
  });
  const sharedMap = useQuery({
    queryKey: ["shared-map", profileId],
    queryFn: () => api<SharedMapView>(`/profiles/${profileId}/shared-map`),
    staleTime: INVENTORY_STALE_TIME,
    refetchOnWindowFocus: false,
  });
  const sharedMapVersions = useQuery({
    queryKey: ["shared-map-versions", profileId],
    queryFn: () => api<{ versions: CatalogVersion[] }>(
      `/profiles/${profileId}/catalog/versions?source=modrinth&project_id=${SHARED_MAP_PROJECT_ID}`,
    ),
    enabled: inventory.data?.directory != null,
    staleTime: SHARED_MAP_STALE_TIME,
    refetchOnWindowFocus: false,
  });
  const curseforge = useQuery({
    queryKey: ["curseforge-settings"],
    queryFn: () => api<{ configured: boolean }>("/settings/curseforge"),
    enabled: source === "curseforge",
    staleTime: SHARED_MAP_STALE_TIME,
    refetchOnWindowFocus: false,
  });
  const catalogReady = source !== "curseforge" || curseforge.data?.configured === true;
  const categories = useQuery({
    queryKey: ["extension-categories", profileId, source],
    queryFn: () => api<{ categories: string[] }>(`/profiles/${profileId}/catalog/categories?source=${source}`),
    enabled: inventory.data?.directory != null && catalogReady,
    retry: false,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const browsing = Boolean(searched || chosenCategories.length || sort !== "relevance");
  const results = useQuery({
    queryKey: ["extension-search", profileId, source, searched, chosenCategories, sort, offset],
    queryFn: () => api<CatalogSearch>(
      `/profiles/${profileId}/catalog/search?source=${source}&query=${encodeURIComponent(searched)}&categories=${encodeURIComponent(chosenCategories.join(","))}&sort=${sort}&offset=${offset}`,
    ),
    retry: false,
    enabled: browsing && catalogReady && inventory.data?.directory != null,
    staleTime: CATALOG_STALE_TIME,
    refetchOnWindowFocus: false,
  });
  const updates = useQuery({
    queryKey: ["extension-updates", profileId],
    queryFn: () => api<ExtensionUpdates>(`/profiles/${profileId}/extensions/updates`),
    enabled: false,
  });
  const updateRecoveries = useQuery({
    queryKey: ["extension-update-recoveries", profileId],
    queryFn: () => api<{ recoveries: ExtensionUpdateRecovery[] }>(
      `/profiles/${profileId}/extensions/update-recoveries`,
    ),
    enabled: inventory.data?.directory != null,
  });
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["extensions", profileId] });
    void client.invalidateQueries({ queryKey: ["extension-recommendations", profileId] });
    void client.invalidateQueries({ queryKey: ["command-catalog", profileId] });
    if (updates.data) void updates.refetch();
  };
  const clearNotice = () => setNotice("");
  const showNotice = (tone: "success" | "error", message: string) => {
    setNoticeTone(tone);
    setNotice(message);
  };

  const keyAction = useMutation({
    mutationFn: async ({ endpoint, init }: ActionRequest) => api<unknown>(endpoint, init),
    onSuccess: (_result, request) => {
      curseforgeKeyErrors.clear();
      showNotice("success", request.success);
      const configured = request.init.method !== "DELETE";
      client.setQueryData(["curseforge-settings"], { configured });
      if (configured) {
        void client.invalidateQueries({ queryKey: ["extension-categories", profileId, "curseforge"] });
        void client.invalidateQueries({ queryKey: ["extension-search", profileId, "curseforge"] });
      } else {
        client.removeQueries({ queryKey: ["extension-categories", profileId, "curseforge"] });
        client.removeQueries({ queryKey: ["extension-search", profileId, "curseforge"] });
      }
    },
    onError: error => { showNotice("error", error.message); curseforgeKeyErrors.setFromError(error); },
  });
  const action = useMutation({
    mutationFn: async ({ endpoint, init }: ActionRequest) => api<unknown>(endpoint, init),
    onSuccess: (result, request) => {
      showNotice("success", request.success);
      request.afterSuccess?.(result);
      refresh();
    },
    onError: error => showNotice("error", error.message),
    onSettled: () => setInstallingProjectId(null),
  });
  const applySharedMapLowResource = useMutation({
    mutationFn: () => api<SharedMapLowResourceResult>(
      `/profiles/${profileId}/shared-map/low-resource`,
      { method: "POST" },
    ),
    onSuccess: result => {
      showNotice("success", result.detail);
      void client.invalidateQueries({ queryKey: ["shared-map", profileId] });
      void client.invalidateQueries({ queryKey: ["activity"] });
    },
    onError: error => showNotice("error", error.message),
  });
  const reviewUpdate = useMutation({
    mutationFn: (fileName: string) => api<ExtensionUpdateReviewResponse>(
      `/profiles/${profileId}/extensions/update-review`,
      { method: "POST", body: JSON.stringify({ file_name: fileName }) },
    ),
    onSuccess: result => {
      setAppliedUpdate(null);
      setReviewedUpdate(result);
      void client.invalidateQueries({ queryKey: ["activity"] });
    },
    onError: error => showNotice("error", error.message),
  });
  const applyUpdate = useMutation({
    mutationFn: (review: ExtensionUpdateReviewResponse) => api<ExtensionUpdateResult>(
      `/profiles/${profileId}/extensions/update`,
      {
        method: "POST",
        body: JSON.stringify({
          file_name: review.review.file_name,
          review_id: review.review.review_id,
          maintenance_plan_id: review.maintenance_plan.plan_id,
        }),
      },
    ),
    onSuccess: result => {
      setReviewedUpdate(null);
      setAppliedUpdate(result);
      if (result.batch_id) setRecentBatchIds([result.batch_id]);
      showNotice("success", `${result.file_name} installed from the reviewed plan. Restart the server to load it.`);
      refresh();
      void client.invalidateQueries({ queryKey: ["extension-update-recoveries", profileId] });
      void client.invalidateQueries({ queryKey: ["activity"] });
    },
    onError: error => showNotice("error", error.message),
  });
  const rollbackUpdate = useMutation({
    mutationFn: (recoveryId: string) => api<{ detail: string }>(
      `/profiles/${profileId}/extensions/update-recovery/${recoveryId}`,
      { method: "POST" },
    ),
    onSuccess: result => {
      setAppliedUpdate(null);
      showNotice("success", result.detail);
      refresh();
      void client.invalidateQueries({ queryKey: ["extension-update-recoveries", profileId] });
      void client.invalidateQueries({ queryKey: ["activity"] });
    },
    onError: error => showNotice("error", error.message),
  });
  const reviewManualImport = useMutation({
    mutationFn: (files: File[]) => {
      const body = new FormData();
      files.forEach(file => body.append("files", file));
      return api<ManualImportReview>(
        `/profiles/${profileId}/extensions/manual-import/review`,
        { method: "POST", body },
      );
    },
    onSuccess: result => {
      setManualReview(result);
      setAcknowledgeUnknown(false);
      clearNotice();
    },
    onError: error => showNotice("error", error.message),
  });
  const applyManualImport = useMutation({
    mutationFn: (review: ManualImportReview) => api<ManualImportResult>(
      `/profiles/${profileId}/extensions/manual-import/apply`,
      {
        method: "POST",
        body: JSON.stringify({
          review_id: review.review_id,
          acknowledge_unknown: acknowledgeUnknown,
        }),
      },
    ),
    onSuccess: result => {
      setManualFiles([]);
      setManualReview(null);
      setAcknowledgeUnknown(false);
      if (result.batch_id) setRecentBatchIds([result.batch_id]);
      showNotice(
        "success",
        `${result.installed.length} downloaded ${result.destination === "plugins" ? "plugin" : "mod"} file${result.installed.length === 1 ? "" : "s"} installed. Run a safe test start before inviting players.`,
      );
      refresh();
      void client.invalidateQueries({ queryKey: ["activity"] });
    },
    onError: error => showNotice("error", error.message),
  });
  const cancelManualImport = useMutation({
    mutationFn: (reviewId: string) => api<void>(
      `/profiles/${profileId}/extensions/manual-import/${reviewId}`,
      { method: "DELETE" },
    ),
    onSettled: () => {
      setManualFiles([]);
      setManualReview(null);
      setAcknowledgeUnknown(false);
    },
  });

  function manage(kind: "toggle" | "remove" | "update", entry: ExtensionEntry, disabled: boolean) {
    clearNotice();
    const name = entry.display_name ?? entry.file_name;
    if (kind === "toggle") action.mutate({
      endpoint: `/profiles/${profileId}/extensions/toggle`,
      init: { method: "POST", body: JSON.stringify({ file_name: entry.file_name, enabled: disabled }) },
      success: `${name} ${disabled ? "enabled" : "disabled"}. Restart the server for the new loadout to take effect.`,
    });
    else if (kind === "update") reviewUpdate.mutate(entry.file_name);
    else action.mutate({
      endpoint: `/profiles/${profileId}/extensions/${encodeURIComponent(entry.file_name)}?disabled=${disabled}`,
      init: { method: "DELETE" },
      success: `${name} removed from this server.`,
    });
  }

  function bulk(enabled: boolean) {
    clearNotice();
    action.mutate({
      endpoint: `/profiles/${profileId}/extensions/toggle-all`,
      init: { method: "POST", body: JSON.stringify({ enabled }) },
      success: enabled
        ? "Your full loadout is enabled again. Restart the server to bring it back."
        : "Your loadout is safely switched off. Restart the server for a plain Minecraft session.",
    });
  }

  function search(event: FormEvent) {
    event.preventDefault();
    if (!catalogReady) return;
    changePage(0);
    if (searched && searched === query.trim() && offset === 0) void results.refetch();
    setSearched(query.trim());
    if (!query.trim() && !chosenCategories.length && sort === "relevance") setSort("downloads");
  }

  function resetSearch() {
    setSearched("");
    setQuery("");
    setSort("relevance");
    setOffset(0);
    setChosenCategories([]);
  }

  function changePage(next: number) {
    setOffset(next);
    document.getElementById("extension-catalog")?.scrollIntoView?.();
  }

  function toggleCategory(name: string) {
    const limit = source === "curseforge" ? 1 : 5;
    setOffset(0);
    setChosenCategories(current => current.includes(name)
      ? current.filter(item => item !== name)
      : current.length < limit ? [...current, name] : current);
  }

  function switchSource(next: CatalogSource) {
    setSource(next);
    setChosenCategories([]);
    setOffset(0);
    if (next !== "modrinth" && !searched && sort === "relevance") setSort("downloads");
  }

  function install(projectId: string, versionId?: string, installSource: CatalogSource = source) {
    clearNotice();
    setInstallingProjectId(`${installSource}:${projectId}`);
    action.mutate({
      endpoint: `/profiles/${profileId}/extensions/install`,
      init: { method: "POST", body: JSON.stringify({ project_id: projectId, source: installSource, ...(versionId ? { version_id: versionId } : {}) }) },
      success: "Extension installed and verified. Run a safe test start before inviting players.",
      afterSuccess: result => {
        const installed = result as ExtensionInstallResult;
        if (installed.batch_id) setRecentBatchIds([installed.batch_id]);
        if (installed.warnings?.length) showNotice("error", installed.warnings.join(" "));
      },
    });
  }

  function saveCurseForgeKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const value = new FormData(form).get("api_key");
    if (typeof value !== "string" || !value.trim()) return;
    clearNotice();
    curseforgeKeyErrors.clear();
    keyAction.mutate({ endpoint: "/settings/curseforge", init: { method: "PUT", body: JSON.stringify({ api_key: value.trim() }) }, success: "CurseForge key saved. You can search that catalog now." });
  }

  function chooseManualFiles(files: File[]) {
    setManualDragActive(false);
    setManualFiles([]);
    if (files.length === 0) {
      clearNotice();
      return;
    }
    // Filter before counting: a folder with a handful of jars alongside many
    // non-jar files (READMEs, configs) should be told about the non-jar
    // files, not misdiagnosed as "too many jars".
    const jars = files.filter(file => file.name.toLowerCase().endsWith(".jar"));
    if (jars.length !== files.length) {
      showNotice("error", "Choose only .jar plugin or mod files. Do not extract them first.");
      return;
    }
    if (jars.length > MAX_MANUAL_FILES) {
      showNotice("error", `Choose no more than ${MAX_MANUAL_FILES} jar files at a time.`);
      return;
    }
    setManualFiles(jars);
    setManualReview(null);
    setAcknowledgeUnknown(false);
    clearNotice();
  }

  function dropManualFiles(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setManualDragActive(false);
    if (!stopped) return;
    chooseManualFiles(Array.from(event.dataTransfer.files));
  }

  function clearManualSelection() {
    setManualFiles([]);
    setManualReview(null);
    setAcknowledgeUnknown(false);
    if (manualInput.current) manualInput.current.value = "";
  }

  function closeGuide() {
    setGuideOpen(false);
    requestAnimationFrame(() => guideTrigger.current?.focus());
  }

  const view = inventory.data;
  const unsupported = view != null && view.directory == null;
  const activeCount = view?.entries.length ?? 0;
  const disabledCount = view?.disabled_entries.length ?? 0;
  const filter = installedQuery.trim().toLowerCase();
  const matches = (entry: ExtensionEntry) => [entry.display_name, entry.identifier, entry.file_name, entry.version]
    .some(value => value?.toLowerCase().includes(filter));
  const activeFiles = view?.entries.filter(matches) ?? [];
  const disabledFiles = view?.disabled_entries.filter(matches) ?? [];
  const loader = distribution ?? recommendations.data?.distribution;
  const version = minecraftVersion ?? recommendations.data?.minecraft_version;
  const squaremapPresent = Boolean(view && [...view.entries, ...view.disabled_entries].some(
    entry => entry.identifier?.toLowerCase() === SHARED_MAP_PROJECT_ID
      || entry.display_name?.toLowerCase() === SHARED_MAP_PROJECT_ID,
  ));
  const recommended = recommendations.data?.recommendations ?? [];
  const retainedUpdate = updateRecoveries.data?.recoveries?.[0] ?? null;
  const updateRecoveryId = appliedUpdate?.recovery_id ?? retainedUpdate?.recovery_id ?? null;

  const pageSize = results.data?.limit ?? 20;
  const total = results.data?.total ?? 0;
  const catalog = browsing ? results : recommendations;
  const localSearch = !browsing || (!!results.error && !results.data);
  const localTerm = localSearch ? (browsing ? searched : query.trim()).toLowerCase() : "";
  const localResults = localTerm
    ? recommended.filter(item => [item.title, item.purpose, item.project_id].some(value => value.toLowerCase().includes(localTerm)))
    : recommended;
  const showLocal = localSearch && (!browsing || !!localTerm);
  const heading = showLocal
    ? localTerm ? "Matching recommendations" : "Recommended for this server"
    : searched ? `Results for “${searched}”` : SOURCE_LABELS[source] + " " + view?.directory;
  const cardProps = { profileId, stopped, busy: action.isPending, install };

  return <section className="extensions-workspace" id="extensions">
    <header className="workshop-banner">
      <div className="workshop-glints" aria-hidden="true">{Array.from({ length: 9 }, (_, i) => <i key={i} />)}</div>
      <p><NavIcon name="blocks" />{loader === "neoforge" ? "NeoForge" : loader || "Minecraft"}{version && " · Minecraft " + version}</p>
      <h2>Extension Workshop</h2>
      <Button ref={guideTrigger} className="button--small" aria-expanded={guideOpen} aria-controls="extension-guide"
        aria-label={guideOpen ? "Hide extension guide" : "Open extension guide"} onClick={() => guideOpen ? closeGuide() : setGuideOpen(true)}>
        <NavIcon name="help" />{guideOpen ? "Hide guide" : "Workshop guide"}
      </Button>
    </header>

    {guideOpen && <ExtensionGuide close={closeGuide} />}

    {inventory.error && <div className="query-error"><p className="error" role="alert">{inventory.error.message}</p><Button className="button--secondary button--small" onClick={() => void inventory.refetch()}>Try loading extensions again</Button></div>}

    {!view && inventory.isLoading ? <div className="workspace-loading" role="status"><span aria-hidden="true" /><p>Reading this server’s extension loadout…</p></div> : unsupported ? <div className="workspace-empty workspace-empty--blocks">
      <span className="workspace-empty__icon"><NavIcon name="blocks" /></span>
      <div><p className="eyebrow">Vanilla profile</p><h3>This server has no extension loader</h3><p>Vanilla does not load mod jars. Create a Fabric, Forge, Quilt, or NeoForge profile for mods, or a Paper profile for plugins.</p><Link className="button button--secondary button--small" to={`/servers/${profileId}/maintenance`}>Create a modded copy</Link></div>
    </div> : view ? <>
      <WorkshopNav count={activeCount + disabledCount} />

      {!stopped && <div className="workspace-lock-note" role="note">
        <span aria-hidden="true">■</span>
        <div><strong>Your loadout is protected while Minecraft is running.</strong><p>Stop the server before changing extension files.</p><small>You can keep browsing and comparing projects in the meantime.</small></div>
      </div>}

      {migrationContext && <div className="migration-arrival" role="status">
        <div>
          <p className="eyebrow">Modded copy created</p>
          <h3>{migrationContext.name} is ready for its loadout</h3>
          <p>Copied {migrationContext.worlds_copied.join(", ")} from <code>{migrationContext.source_directory}</code> into <code>{migrationContext.destination_directory}</code>. The source server is unchanged. Reinstall compatible extensions here, review the EULA, and inspect the first startup console before inviting players.</p>
        </div>
        {migrationContext.extensions.length > 0 && <ul>{migrationContext.extensions.map(extension => <li key={extension.file_name}>
          <strong>{extension.name}</strong>
          <span>{extension.classification.replaceAll("_", " ")}</span>
          <small>{extension.detail}</small>
          {extension.identifier && ["compatible_candidate", "replacement_needed"].includes(extension.classification) && <button type="button" className="button button--quiet button--small" onClick={() => {
            resetSearch();
            setSource("modrinth");
            setQuery(extension.identifier ?? extension.name);
            setSearched(extension.identifier ?? extension.name);
            document.getElementById("extension-catalog")?.scrollIntoView();
          }}>Find for this loader</button>}
        </li>)}</ul>}
        <div className="row-actions">
          <Link className="button button--secondary button--small" to={`/servers/${profileId}/overview`}>Review readiness and EULA</Link>
          <Button className="button--quiet button--small" onClick={() => {
            sessionStorage.removeItem(`blockstead_migration_${profileId}`);
            setMigrationContext(null);
          }}>Dismiss checklist</Button>
        </div>
      </div>}

      <section className="discovery" id="extension-catalog" aria-labelledby="catalog-heading">
        <CatalogToolbar key={source} plugins={view.directory === "plugins"} ready={catalogReady}
          fetching={results.isFetching} query={query} search={search}
          changeQuery={value => {
            setQuery(value);
            if (!value) { setSearched(""); setOffset(0); }
          }}
          source={source} switchSource={switchSource} sort={sort}
          changeSort={value => { setSort(value); setOffset(0); }}
          categories={categories.data?.categories ?? []} chosen={chosenCategories}
          toggle={toggleCategory} filtered={browsing} reset={resetSearch}
          retryCategories={categories.error ? () => void categories.refetch() : undefined} />
        {source === "curseforge" && curseforge.data && !curseforge.data.configured && <form className="curseforge-key-form" onSubmit={saveCurseForgeKey}>
          <div><strong>Connect your CurseForge key</strong><p>Searching CurseForge needs your own free API key. Blockstead stores it on this computer only and never shows it again.</p></div>
          <label>CurseForge API key<input name="api_key" type="password" required minLength={8} placeholder="Paste your key" {...curseforgeKeyErrors.controlProps("api_key")} /></label>
          {curseforgeKeyErrors.get("api_key") && <FieldNotice id={curseforgeKeyErrors.noticeId("api_key")} error={curseforgeKeyErrors.get("api_key")!} />}
          <Button disabled={keyAction.isPending}>Save key</Button>
        </form>}
        {source === "curseforge" && curseforge.data?.configured && <div className="catalog-key-status"><span>CurseForge is connected on this computer.</span><Button className="button--quiet button--small" disabled={keyAction.isPending} onClick={() => { clearNotice(); keyAction.mutate({ endpoint: "/settings/curseforge", init: { method: "DELETE" }, success: "CurseForge key removed from this computer." }); }}>Remove key</Button></div>}
        {source === "curseforge" && curseforge.error && <div className="query-error"><p className="error" role="alert">CurseForge settings could not be loaded: {curseforge.error.message}</p><Button className="button--secondary button--small" onClick={() => void curseforge.refetch()}>Try again</Button></div>}

        {catalogReady && <>
          <div className="discovery-heading">
            <h3 id="catalog-heading" aria-live="polite">
              {heading}
              {browsing && results.data && <span>{total.toLocaleString()} matches</span>}
            </h3>
            <div role="group" aria-label="Project layout">
              <button type="button" aria-label="Grid view" aria-pressed={!listMode} onClick={() => setListMode(false)}><NavIcon name="grid" /></button>
              <button type="button" aria-label="List view" aria-pressed={listMode} onClick={() => setListMode(true)}><NavIcon name="list" /></button>
            </div>
          </div>
          {catalog.isLoading && <div role="status" className="discovery-loading">
            <span>{browsing ? "Searching " + SOURCE_LABELS[source] + "…" : "Checking recommended releases…"}</span>
            <div className="project-grid" aria-hidden="true"><i /><i /><i /></div>
          </div>}
          {catalog.error && <div className="query-error">
            <div role="alert">
              <strong>{browsing ? SOURCE_LABELS[source] + " search failed" : "Recommendations unavailable"}</strong>
              <p>{catalog.error.message}</p>
              {browsing && showLocal && <p>Showing local recommendations by keyword only.</p>}
            </div>
            <Button className="button--secondary button--small" onClick={() => void catalog.refetch()}>Try again</Button>
          </div>}
          <div className={listMode ? "project-grid project-grid--list" : "project-grid"}>
            {!showLocal ? results.data?.projects.map(project => {
              const names = [project.slug?.toLowerCase(), project.title?.toLowerCase()];
              const sameName = (entry: ExtensionEntry) => [entry.identifier, entry.display_name]
                .some(name => name && names.includes(name.toLowerCase()));
              const active = view.entries.find(sameName);
              const existing = active ?? view.disabled_entries.find(sameName);
              return <ProjectCard key={source + project.project_id} {...cardProps} item={project} source={source}
                match={existing ? `Similar name in ${active ? "active" : "disabled"} files · ${existing.file_name}` : undefined}
                installing={installingProjectId === source + ":" + project.project_id} />;
            }) : localResults.slice(0, showAll || localTerm ? undefined : 6).map(item => {
              const conflict = item.conflict_group
                ? recommended.find(other => other.id !== item.id && other.conflict_group === item.conflict_group && other.active)
                : undefined;
              return <ProjectCard key={item.id} {...cardProps} item={item} source={item.source}
                conflictingTitle={conflict?.title} installing={installingProjectId === item.source + ":" + item.project_id} />;
            })}
          </div>
          {localTerm && !localResults.length && recommendations.data && <p className="empty-note">
            {browsing ? "No matching local recommendations." : "No matching recommendations. Press Search to check " + SOURCE_LABELS[source] + "."}
          </p>}
          {!browsing && !localTerm && !recommended.length && recommendations.data && <p className="empty-note">No recommendations for this loader. Search or choose a category above.</p>}
          {!browsing && !localTerm && recommended.length > 6 && <div className="pager">
            <Button className="button--secondary button--small" onClick={() => setShowAll(!showAll)} aria-expanded={showAll}>
              {showAll ? "Show fewer" : `Show all ${recommended.length} recommendations`}
            </Button>
          </div>}
          {browsing && results.data && !results.data.projects.length && <div className="catalog-empty catalog-empty--small">
            <h4>No matches for this server</h4><p>Try a shorter search or remove a category.</p>
            <Button className="button--secondary button--small" onClick={resetSearch}>Reset search</Button>
          </div>}
          {browsing && results.data && (total > pageSize || offset > 0) && <div className="pager">
            <Button className="button--secondary button--small" disabled={offset === 0 || results.isFetching}
              onClick={() => changePage(Math.max(0, offset - pageSize))}>Previous</Button>
            {offset < total && <span>{offset + 1}–{Math.min(offset + pageSize, total)} of {total.toLocaleString()}</span>}
            <Button className="button--secondary button--small" disabled={offset >= MAX_CATALOG_OFFSET || offset + pageSize >= total || results.isFetching}
              onClick={() => changePage(Math.min(MAX_CATALOG_OFFSET, offset + pageSize))}>Next</Button>
          </div>}
        </>}
      </section>

      {view?.warnings.length ? <div className="workspace-warning-stack" aria-label="Extension warnings">
        {view.warnings.map(warning => <div className="warning" key={`${warning.code}-${warning.files.join()}`}>
          <strong>{warning.code.replace("-", " ")}</strong>
          <span>{warning.message}</span>
          <small>{warning.files.join(", ")}</small>
        </div>)}
      </div> : null}

      {view.truncated && <div className="warning"><strong>Large loadout</strong><span>Showing the first 200 extension files. The counts and lists may not include every jar in this server.</span></div>}

      <section className="workspace-section extension-loadout" id="extension-loadout" aria-labelledby="loadout-heading">
        <div className="workspace-section__heading">
          <div>
            <p className="eyebrow">Your loadout</p>
            <div className="heading-with-help">
              <h3 id="loadout-heading">Installed extensions</h3>
              <Tooltip label="Why extension changes require a stopped server">Minecraft loads jars at startup and may keep their files open while it runs. Waiting for a full stop prevents partial updates and unclear dependency states.</Tooltip>
            </div>
            <p>See what will load on the next start, park files without deleting them, and check recognized projects for updates.</p>
          </div>
          <Button className="button--secondary button--small" disabled={!view?.entries.length || updates.isFetching} onClick={() => { clearNotice(); void updates.refetch(); }}>
            {updates.isFetching ? "Checking…" : "Check for updates"}
          </Button>
        </div>

        {view && (activeCount > 0 || disabledCount > 0) && <div className="vanilla-switch">
          <span className="vanilla-switch__icon" aria-hidden="true">▦</span>
          <div>
            <strong>Vanilla switch</strong>
            <span>{activeCount
              ? `Turn all ${activeCount} ${view.directory === "plugins" ? "plugins" : "mods"} off at once to play plain Minecraft. Nothing is deleted, and everything can come back with one click.`
              : "Everything is off — the server plays like plain Minecraft. Bring it all back whenever you like."}</span>
          </div>
          <div className="row-actions">
            {activeCount > 0 && <Button className="button--secondary button--small" disabled={!stopped || action.isPending} onClick={() => bulk(false)}>Disable all</Button>}
            {disabledCount > 0 && <Button className="button--secondary button--small" disabled={!stopped || action.isPending} onClick={() => bulk(true)}>Enable all</Button>}
          </div>
        </div>}

        {updates.data && !updates.isFetching && <p className="update-summary" role="status">
          {updates.data.updates.length ? `${updates.data.updates.length} update${updates.data.updates.length === 1 ? "" : "s"} available.` : "Everything Modrinth recognizes is up to date."}
          {updates.data.unknown.length ? ` ${updates.data.unknown.length} file${updates.data.unknown.length === 1 ? " was" : "s were"} not matched to Modrinth.` : ""}
        </p>}
        {updates.error && <div className="query-error"><p className="error" role="alert">Update check failed: {updates.error.message}</p><Button className="button--secondary button--small" onClick={() => void updates.refetch()}>Check again</Button></div>}
        {reviewUpdate.isPending && <p className="empty-note" role="status">Resolving the update files and required dependencies…</p>}

        {reviewedUpdate && <div className="extension-update-review" aria-label="Extension update review">
          <div>
            <p className="eyebrow">Reviewed update</p>
            <h4>{reviewedUpdate.review.file_name} → {reviewedUpdate.review.new_file_name}</h4>
            <p>For Minecraft {reviewedUpdate.review.minecraft_version ?? "version unknown"} on {reviewedUpdate.review.distribution}. {reviewedUpdate.review.required_java_major ? `The server still requires Java ${reviewedUpdate.review.required_java_major}.` : "The Java requirement could not be confirmed."} A restart is required.</p>
          </div>
          <ul>
            {reviewedUpdate.review.files.map(file => <li key={`${file.role}-${file.file_name}`}>
              <strong>{file.file_name}</strong>
              <span>{file.role === "replacement" ? "Replaces the installed extension" : file.action === "already_present" ? "Required dependency already present" : `Install required dependency${file.required_by ? ` for ${file.required_by}` : ""}`}</span>
            </li>)}
          </ul>
          <p>{reviewedUpdate.review.rollback_detail}</p>
          <p className={reviewedUpdate.maintenance_plan.protection.verified && (reviewedUpdate.maintenance_plan.protection.age_hours ?? 25) <= 24 ? "success" : "warning"}>
            {reviewedUpdate.maintenance_plan.protection.verified && (reviewedUpdate.maintenance_plan.protection.age_hours ?? 25) <= 24
              ? `Protection verified: ${reviewedUpdate.maintenance_plan.protection.detail}`
              : "A fresh verified world backup is required before Blockstead will apply this version-changing update."}
          </p>
          <div className="row-actions">
            {(!reviewedUpdate.maintenance_plan.protection.verified || (reviewedUpdate.maintenance_plan.protection.age_hours ?? 25) > 24) && <Link className="button button--secondary button--small" to={`/servers/${profileId}/backups`}>Create a backup</Link>}
            <Button
              className="button--small"
              disabled={!stopped || applyUpdate.isPending || !reviewedUpdate.maintenance_plan.protection.verified || (reviewedUpdate.maintenance_plan.protection.age_hours ?? 25) > 24}
              onClick={() => applyUpdate.mutate(reviewedUpdate)}
            >
              {applyUpdate.isPending ? "Applying reviewed update…" : "Apply reviewed update"}
            </Button>
            <Button className="button--quiet button--small" onClick={() => setReviewedUpdate(null)}>Cancel</Button>
          </div>
        </div>}

        {updateRecoveryId && <div className="extension-update-recovery" role="status">
          <div>
            <strong>Previous extension retained</strong>
            <span>{appliedUpdate?.rollback_detail ?? `Blockstead rechecked the live update files and preserved ${retainedUpdate?.old_file ?? "extension"}. This recovery remains available after a reload.`}</span>
          </div>
          <Button
            className="button--secondary button--small"
            disabled={!stopped || rollbackUpdate.isPending}
            onClick={() => rollbackUpdate.mutate(updateRecoveryId)}
          >
            {rollbackUpdate.isPending ? "Restoring…" : "Undo this update"}
          </Button>
        </div>}

        {(activeCount + disabledCount > 0 || installedQuery) && <label className="discovery-input installed-search">
          <NavIcon name="search" />
          <input type="search" aria-label="Search installed extensions" placeholder="Filter installed files by name, ID or version…"
            value={installedQuery} onChange={event => setInstalledQuery(event.target.value)} />
        </label>}
        <div className="extension-columns">
          <div className="extension-list-panel">
            <div className="list-heading"><h4>Active</h4><span>{activeFiles.length}</span></div>
            <ul className="extension-list">
              {activeFiles.map(entry => <ExtensionRow
                key={entry.file_name}
                entry={entry}
                disabled={false}
                locked={!stopped || action.isPending || reviewUpdate.isPending || applyUpdate.isPending}
                act={manage}
                update={updates.data?.updates.find(item => item.file_name === entry.file_name)}
              />)}
              {!activeFiles.length && filter ? <li className="empty-note">No active matches.</li> : !activeCount && <li className="empty-note">No active files in {view.directory}/.</li>}
            </ul>
          </div>
          <div className="extension-list-panel extension-list-panel--disabled">
            <div className="list-heading"><h4>Disabled</h4><span>{disabledFiles.length}</span></div>
            <ul className="extension-list">
              {disabledFiles.map(entry => <ExtensionRow key={entry.file_name} entry={entry} disabled locked={!stopped || action.isPending} act={manage} />)}
              {!disabledFiles.length && filter ? <li className="empty-note">No disabled matches.</li> : !disabledCount && <li className="empty-note">Nothing is disabled.</li>}
            </ul>
          </div>
        </div>
      </section>

      <section id="extension-upload" className="manual-install manual-install--prominent" aria-labelledby="manual-install-heading">
        <div>
          <p className="eyebrow">Install downloaded files</p>
          <h3 id="manual-install-heading">Bring your own {view.directory === "plugins" ? "Paper plugins" : "mods"}</h3>
          <p>Select or drop one or more `.jar` files. Do not extract them. Blockstead reviews their loader, metadata, dependencies, and checksums before placing them in <strong>{view.directory}/</strong>.</p>
        </div>
        {!manualReview ? <>
          <div
            className={`manual-dropzone${stopped ? "" : " is-disabled"}${manualDragActive ? " is-dragging" : ""}`}
            onDragEnter={event => { event.preventDefault(); if (stopped) setManualDragActive(true); }}
            onDragLeave={event => {
              event.preventDefault();
              // dragleave bubbles from child elements (the heading, the
              // "Choose jar files" label) whenever the pointer crosses onto
              // them; only deactivate once the pointer has actually left the
              // dropzone itself, not just moved over something inside it.
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                setManualDragActive(false);
              }
            }}
            onDragOver={event => { event.preventDefault(); if (stopped) setManualDragActive(true); }}
            onDrop={dropManualFiles}
          >
            <strong>{stopped ? (manualDragActive ? "Release to review these .jar files" : "Drop downloaded .jar files here") : "Stop the server to import downloaded files"}</strong>
            <span>or choose up to {MAX_MANUAL_FILES} files from this computer</span>
            <label className="button button--secondary button--small">
              Choose jar files
              <input
                ref={manualInput}
                name="files"
                type="file"
                accept=".jar,.JAR,application/java-archive"
                multiple
                disabled={!stopped}
                onChange={event => {
                  chooseManualFiles(Array.from(event.target.files ?? []));
                  // Reset the native control so choosing the same jar again
                  // after clearing or cancelling still emits a change event.
                  event.currentTarget.value = "";
                }}
              />
            </label>
          </div>
          {manualFiles.length > 0 && <div className="manual-selection">
            <ul>{manualFiles.map(file => <li key={`${file.name}-${file.size}`}><strong>{file.name}</strong><span>{formatBytes(file.size)}</span></li>)}</ul>
            <div className="row-actions">
              <Button disabled={!stopped || reviewManualImport.isPending} onClick={() => reviewManualImport.mutate(manualFiles)}>
                {reviewManualImport.isPending ? "Inspecting jars…" : `Review ${manualFiles.length} file${manualFiles.length === 1 ? "" : "s"}`}
              </Button>
              <Button className="button--quiet button--small" onClick={clearManualSelection}>Clear</Button>
            </div>
          </div>}
        </> : <div className="manual-import-review">
          <div>
            <strong>Review before installing to {manualReview.destination}/</strong>
            <span>A local SHA-256 proves these staged files stay unchanged. It does not prove who published them.</span>
          </div>
          <ul>{manualReview.files.map(file => <li key={file.file_name}>
            <div><strong>{file.display_name ?? file.file_name}</strong><small>{file.file_name}</small></div>
            <span>{file.version ? `v${file.version} · ` : ""}{file.kind.replace("-", " ")}</span>
            <small>{[
              file.loaders.length ? `loader: ${file.loaders.join(", ")}` : "loader unknown",
              file.minecraft_constraint ? `Minecraft ${file.minecraft_constraint}` : "Minecraft version unknown",
              file.environment ? `environment: ${file.environment}` : null,
            ].filter(Boolean).join(" · ")}</small>
            {file.dependencies.length > 0 && <small>Requires: {file.dependencies.join(", ")}</small>}
            <small>SHA-256 {file.sha256 ?? "unavailable"}</small>
          </li>)}</ul>
          {manualReview.blockers.length > 0 && <div className="maintenance-blocked" role="alert">
            <strong>Resolve before installing</strong>
            <ul>{manualReview.blockers.map(blocker => <li key={blocker}>{blocker}</li>)}</ul>
            {manualReview.missing_dependencies.length > 0 && <a className="button button--secondary button--small" href="#extension-catalog">Find dependencies in the catalog</a>}
          </div>}
          {manualReview.requires_acknowledgement && <label className="maintenance-booking-toggle">
            <input type="checkbox" checked={acknowledgeUnknown} onChange={event => setAcknowledgeUnknown(event.target.checked)} />
            <span>I understand Blockstead could not verify the compatibility or origin of {manualReview.unknown_files.join(", ")}.</span>
          </label>}
          <div className="row-actions">
            <Button
              disabled={
                applyManualImport.isPending
                || manualReview.blockers.length > 0
                || (manualReview.requires_acknowledgement && !acknowledgeUnknown)
              }
              onClick={() => applyManualImport.mutate(manualReview)}
            >
              {applyManualImport.isPending ? "Installing reviewed files…" : "Install reviewed files"}
            </Button>
            <Button className="button--quiet button--small" disabled={cancelManualImport.isPending} onClick={() => cancelManualImport.mutate(manualReview.review_id)}>Cancel</Button>
          </div>
        </div>}
        {reviewManualImport.error && <p className="error" role="alert">{reviewManualImport.error.message}</p>}
        {applyManualImport.error && <p className="error" role="alert">{applyManualImport.error.message}</p>}
      </section>

      <LoadoutSafetyPanel
        profileId={profileId}
        stopped={stopped}
        recentlyInstalledBatchIds={recentBatchIds}
        playerPackAvailable={view.directory === "mods"}
      />

      {view && (squaremapPresent || Boolean(sharedMapVersions.data?.versions.length)) && <SharedMapCard
        entries={view.entries}
        disabledEntries={view.disabled_entries}
        map={sharedMap.data}
        stopped={stopped}
        busy={action.isPending}
        installing={installingProjectId === "modrinth:" + SHARED_MAP_PROJECT_ID}
        lowResourceBusy={applySharedMapLowResource.isPending}
        applyLowResource={() => applySharedMapLowResource.mutate()}
        lowResourceResult={applySharedMapLowResource.data}
        lowResourceError={applySharedMapLowResource.error?.message ?? null}
        install={() => {
          setInstallingProjectId("modrinth:" + SHARED_MAP_PROJECT_ID);
          action.mutate({
            endpoint: `/profiles/${profileId}/extensions/install`,
            init: { method: "POST", body: JSON.stringify({ project_id: SHARED_MAP_PROJECT_ID }) },
            success: "squaremap installed and verified. Run a safe test start before inviting players.",
            afterSuccess: result => {
              const installed = result as ExtensionInstallResult;
              if (installed.batch_id) setRecentBatchIds([installed.batch_id]);
            },
          });
        }}
      />}

      <section className="workspace-section extension-configuration" id="extension-config" aria-label="Extension configuration">
        <p className="eyebrow">Tune the details</p>
        <ModConfigEditor profileId={profileId} stopped={stopped} />
      </section>
    </> : null}

    {notice && <div className={`workspace-toast ${noticeTone}`} role={noticeTone === "error" ? "alert" : "status"}>
      <span>{notice}</span>
      <button type="button" aria-label="Dismiss message" onClick={clearNotice}>×</button>
    </div>}
  </section>;
}
