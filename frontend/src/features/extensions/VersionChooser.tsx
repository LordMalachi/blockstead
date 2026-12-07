import { useQuery } from "@tanstack/react-query";
import { api, type CatalogVersion } from "../../api/client";
import { Button } from "../../components/Button";

export type CatalogSource = "modrinth" | "hangar" | "curseforge";

const CATALOG_STALE_TIME = 60_000;

export function VersionChooser({
  profileId,
  projectId,
  source,
  locked,
  install,
}: {
  profileId: string;
  projectId: string;
  source: CatalogSource;
  locked: boolean;
  install: (versionId: string) => void;
}) {
  const versions = useQuery({
    queryKey: ["extension-versions", profileId, source, projectId],
    queryFn: () => api<{ versions: CatalogVersion[] }>(
      `/profiles/${profileId}/catalog/versions?source=${source}&project_id=${encodeURIComponent(projectId)}`,
    ),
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
          <small>{[
            version.version_type,
            version.date_published?.slice(0, 10),
            version.game_versions.length ? `MC ${version.game_versions.join(", ")}` : null,
            version.required_plugins?.length ? `needs ${version.required_plugins.join(", ")}` : null,
          ].filter(Boolean).join(" · ")}</small>
        </div>
        {version.external_url
          ? <a className="button button--quiet button--small" href={version.external_url} target="_blank" rel="noreferrer">Get in browser</a>
          : <Button className="button--secondary button--small" aria-label={`Install version ${version.version_number ?? version.version_id}`} disabled={locked} onClick={() => install(version.version_id)}>Install this version</Button>}
      </li>)}
      {versions.isFetching && <li className="empty-note">Loading versions…</li>}
      {versions.data && !versions.data.versions.length && <li className="empty-note">No releases are listed for this Minecraft version and loader.</li>}
      {versions.error && <li className="empty-note">{versions.error.message}</li>}
    </ul>
  </div>;
}
