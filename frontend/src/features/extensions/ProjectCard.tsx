import { useRef, useState } from "react";
import type { CatalogProject, ExtensionRecommendation } from "../../api/client";
import { Button } from "../../components/Button";
import { NavIcon } from "../../components/NavIcon";
import { ProjectIcon } from "./ProjectIcon";
import { VersionChooser } from "./VersionChooser";
import { SOURCE_LABELS, type CatalogSource } from "./catalog";

const downloadCount = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });

interface ProjectCardProps {
  profileId: string;
  source: CatalogSource;
  item: CatalogProject | ExtensionRecommendation;
  stopped: boolean;
  busy: boolean;
  installing: boolean;
  conflictingTitle?: string;
  match?: string;
  install: (projectId: string, versionId: string | undefined, source: CatalogSource) => void;
}

export function ProjectCard({
  profileId, source, item, stopped, busy, installing, conflictingTitle, match, install,
}: ProjectCardProps) {
  const [expanded, setExpanded] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const recommendation = "purpose" in item ? item : null;
  const project = "slug" in item ? item : null;
  const title = item.title || project?.slug || item.project_id;
  const latest = recommendation?.latest_version;
  const url = recommendation?.project_url ?? project?.page_url;
  const browserUrl = latest?.external_url || url;
  const description = recommendation?.purpose || project?.description || "No description provided.";
  const manual = project?.installable === false || Boolean(latest?.external_url);
  const dependencies = recommendation?.missing_dependencies ?? [];
  const available = !recommendation || (recommendation.state === "available" && !!latest);
  const state = recommendation?.state;
  const status = state === "bundled" ? "Built in" : state === "active" ? "Enabled"
    : state === "disabled" ? "Disabled" : state === "unavailable" ? "No release"
    : state === "unknown" ? "Release unknown" : null;
  const showReleases = state !== "active" && state !== "disabled" && state !== "bundled";
  const open = () => {
    setExpanded(true);
    if (dialog.current?.showModal) dialog.current.showModal();
    else dialog.current?.setAttribute("open", "");
  };
  const close = () => {
    if (dialog.current?.close) dialog.current.close();
    else dialog.current?.removeAttribute("open");
    setExpanded(false);
  };
  const metadata = <>
    {project?.author && <span>by {project.author}</span>}
    {project?.downloads != null && <span title={project.downloads.toLocaleString() + " downloads"}>
      <NavIcon name="download" />{downloadCount.format(project.downloads)} downloads
    </span>}
    {(recommendation || (!project?.author && project?.downloads == null)) && <span>{SOURCE_LABELS[source]}</span>}
    {latest?.version_number && <span>{latest.version_number}{latest.version_type && latest.version_type !== "release" ? " · " + latest.version_type : ""}</span>}
  </>;
  const heading = <div className="project-heading">
    <ProjectIcon name={title} />
    <div>
      <strong>{title}</strong>
      <div className="project-meta">{metadata}</div>
    </div>
    {url && <a aria-label={`Open ${title} project page`} title="Open project page" href={url} target="_blank" rel="noreferrer"><NavIcon name="external" /></a>}
  </div>;
  return <article className="project-tile">
    {heading}
    <div className="project-summary">
      <p>{description}</p>
      {conflictingTitle && <small>Alternative to {conflictingTitle}</small>}
      {dependencies.length > 0 && <small>Requires {dependencies.join(", ")}</small>}
      {match && <small>{match}</small>}
    </div>
    <div className="project-actions">
      {available && !manual && <Button className="button--small"
        aria-label={`${installing ? "Downloading" : "Install"}${recommendation ? " recommended" : ""} ${title}`}
        disabled={!stopped || busy}
        title={!stopped ? "Stop the server to install" : "Install the recommended release"}
        onClick={() => install(item.project_id, latest?.version_id, source)}>
        <NavIcon name={stopped ? "download" : "lock"} />{installing ? "Downloading…" : "Install"}
      </Button>}
      {available && manual && (browserUrl
        ? <a className="button button--secondary button--small" href={browserUrl} target="_blank" rel="noreferrer">Get in browser</a>
        : <span>Manual download only</span>)}
      {status && <span className="project-state" title={recommendation?.detail}>
        <NavIcon name={state === "active" || state === "bundled" ? "check" : "help"} />{status}
      </span>}
      {showReleases && <Button className="button--secondary button--small"
        aria-haspopup="dialog" aria-label={`Show ${recommendation ? "releases" : "versions"} for ${title}`} onClick={open}>
        {recommendation ? "Releases" : "Versions"}
      </Button>}
    </div>
    {showReleases && <dialog className="release-dialog" ref={dialog} aria-label={title + " releases"}
      onClose={() => setExpanded(false)} onClick={event => { if (event.target === dialog.current) close(); }}>
      {expanded && <div className="release-details">
        <div className="release-toolbar">
          <span>{SOURCE_LABELS[source]} / Releases</span>
          <Button className="button--quiet button--small" aria-label="Close releases" onClick={close}><NavIcon name="close" /></Button>
        </div>
        {heading}
        <p>{description}</p>
        {recommendation && recommendation.availability !== "available" && <p>{recommendation.detail}</p>}
        {recommendation?.dependencies.length ? <p>Requires {recommendation.dependencies.join(", ")}</p> : null}
        {!stopped && <p>Stop the server to install a release.</p>}
        <VersionChooser profileId={profileId} projectId={item.project_id} source={source}
          locked={!stopped || busy || dependencies.length > 0}
          manual={project?.installable === false}
          install={versionId => { close(); install(item.project_id, versionId, source); }} />
      </div>}
    </dialog>}
  </article>;
}
