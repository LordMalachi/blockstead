import type { ExtensionRecommendation } from "../../api/client";
import { Button } from "../../components/Button";
import { VersionChooser, type CatalogSource } from "./VersionChooser";

export function RecommendationCard({
  profileId,
  recommendation,
  stopped,
  busy,
  expanded,
  conflictingTitle,
  toggleVersions,
  install,
}: {
  profileId: string;
  recommendation: ExtensionRecommendation;
  stopped: boolean;
  busy: boolean;
  expanded: boolean;
  conflictingTitle?: string;
  toggleVersions: () => void;
  install: (projectId: string, versionId: string, source: CatalogSource) => void;
}) {
  const latest = recommendation.latest_version;
  const canInstall = recommendation.state === "available" && latest && !latest.external_url;
  const actionLabel = recommendation.state === "active"
    ? "Enabled"
    : recommendation.state === "disabled"
      ? "Disabled in loadout"
      : recommendation.state === "needs-dependency"
        ? `Needs ${recommendation.missing_dependencies.join(", ")}`
        : recommendation.state === "bundled"
          ? "Included with server"
          : recommendation.state === "available"
            ? "Install"
            : recommendation.state === "unknown"
              ? "Check releases"
              : "Unavailable";

  return <article className="recommendation-card">
    <div className="catalog-project__marker" aria-hidden="true">{recommendation.title.slice(0, 1).toUpperCase()}</div>
    <div className="catalog-project__copy">
      <div className="catalog-project__title"><strong>{recommendation.title}</strong><span>Recommended</span></div>
      <p>{recommendation.purpose}</p>
      <small>{recommendation.detail}{conflictingTitle ? ` Alternative to ${conflictingTitle}.` : ""}</small>
      {recommendation.dependencies.length > 0 && <small>Needs: {recommendation.dependencies.join(", ")}</small>}
      {expanded && <VersionChooser
        profileId={profileId}
        projectId={recommendation.project_id}
        source={recommendation.source}
        locked={!stopped || busy}
        install={versionId => install(recommendation.project_id, versionId, recommendation.source)}
      />}
    </div>
    <div className="row-actions catalog-project__actions">
      {canInstall && latest ? <Button
        className="button--secondary button--small"
        aria-label={`Install recommended ${recommendation.title}`}
        disabled={!stopped || busy}
        onClick={() => install(recommendation.project_id, latest.version_id, recommendation.source)}
      >{actionLabel}</Button> : <span className="catalog-project__unavailable">{actionLabel}</span>}
      {recommendation.state !== "active" && recommendation.state !== "disabled" && recommendation.state !== "bundled" && <Button
        className="button--quiet button--small"
        aria-label={`${expanded ? "Hide" : "Show"} releases for ${recommendation.title}`}
        aria-expanded={expanded}
        onClick={toggleVersions}
      >{expanded ? "Hide releases" : "Releases"}</Button>}
      <a className="button button--quiet button--small" href={recommendation.project_url} target="_blank" rel="noreferrer">Project page</a>
    </div>
  </article>;
}
