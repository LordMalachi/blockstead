import { useQuery } from "@tanstack/react-query";
import { api, type CatalogVersion } from "../../api/client";
import { Button } from "../../components/Button";
import type { CatalogSource } from "./catalog";

const CATALOG_STALE_TIME = 60_000;

export function VersionChooser({
  profileId,
  projectId,
  source,
  locked,
  manual,
  install,
}: {
  profileId: string;
  projectId: string;
  source: CatalogSource;
  locked: boolean;
  manual: boolean;
  install: (versionId: string) => void;
}) {
  const versions = useQuery({
    queryKey: ["extension-versions", profileId, source, projectId],
    queryFn: () => api<{ versions: CatalogVersion[] }>(
      `/profiles/${profileId}/catalog/versions?source=${source}&project_id=${encodeURIComponent(projectId)}`,
    ),
    retry: false,
    staleTime: CATALOG_STALE_TIME,
    refetchOnWindowFocus: false,
  });

  return <div className="version-drawer">
    <div className="version-drawer__heading">
      <strong>Choose a release</strong>
      <small>Only releases listed for this Minecraft version and loader are shown.</small>
    </div>
    <ul className="version-list">
      {versions.data?.versions.map(version => <li key={version.version_id}>
        <div>
          <strong>{version.version_number ?? version.version_id}</strong>
          {version.version_type && <span className={version.version_type === "release" ? "release-channel stable" : "release-channel"}>{version.version_type}</span>}
          <small>{[
            version.date_published?.slice(0, 10),
            version.loaders?.join(", "),
            version.game_versions.length ? `MC ${version.game_versions.join(", ")}` : null,
          ].filter(Boolean).join(" · ")}</small>
          {version.required_plugins?.length ? <small>Requires {version.required_plugins.join(", ")}</small> : null}
        </div>
        {version.external_url
          ? <a className="button button--quiet button--small" href={version.external_url} target="_blank" rel="noreferrer">Get in browser</a>
          : manual ? <small>Manual download only</small> : <Button className="button--secondary button--small" aria-label={`Install version ${version.version_number ?? version.version_id}`} disabled={locked} onClick={() => install(version.version_id)}>Install this version</Button>}
      </li>)}
      {versions.isFetching && <li className="empty-note">Loading versions…</li>}
      {versions.data && !versions.data.versions.length && <li className="empty-note">No releases are listed for this Minecraft version and loader.</li>}
      {versions.error && <li className="empty-note" role="alert">{versions.error.message}<Button className="button--secondary button--small" onClick={() => void versions.refetch()}>Retry</Button></li>}
    </ul>
  </div>;
}
