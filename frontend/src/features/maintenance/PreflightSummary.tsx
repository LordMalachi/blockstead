import { Link } from "react-router-dom";
import { ApiRequestError, type MaintenancePlan } from "../../api/client";
import { Button } from "../../components/Button";
import {
  findingStatusLabels,
  findingStatusMarks,
  readinessLabels,
  requirementLabels,
} from "./maintenanceHelpers";

export function CatalogFailure({ error, retry }: { error: Error; retry: () => void }) {
  const request = error instanceof ApiRequestError ? error : null;
  const title = request?.status === 404
    ? "Maintenance needs a matching Blockstead update"
    : request?.status === 401
      ? "Sign in again to open Maintenance"
      : request?.status && request.status >= 500
        ? "Blockstead hit an internal error"
        : "Blockstead could not reach the maintenance service";
  const detail = request?.status === 404
    ? "The dashboard and backend appear to be different versions. Update Blockstead, restart its service, and try again. This is an application problem, not a Minecraft or mod error."
    : request?.status === 401
      ? "Your Blockstead session expired. The sign-in screen should open automatically."
      : request?.status && request.status >= 500
        ? `${error.message} Your Minecraft server and files were not changed.`
        : `${error.message} Check that the Blockstead service is running, then retry.`;
  return <div className="query-error maintenance-load-error" role="alert">
    <strong>{title}</strong>
    <p>{detail}</p>
    <div className="maintenance-actions">
      <Button className="button--secondary button--small" onClick={retry}>Try again</Button>
      <Link className="button button--quiet button--small" to="/system#updates">Check for Blockstead updates</Link>
      <Link className="button button--quiet button--small" to="/system#diagnostics">Open diagnostics</Link>
    </div>
  </div>;
}

export function PreflightSummary({ plan }: { plan: MaintenancePlan }) {
  return <>
    <div className={`maintenance-outcome maintenance-outcome--${plan.readiness}`} role="status">
      <p className="eyebrow">{readinessLabels[plan.readiness]}</p>
      <h3>{plan.headline}</h3>
      <p>{plan.detail}</p>
    </div>

    <ul className="maintenance-findings" aria-label="Preflight findings">
      {plan.findings.map(item => <li key={item.id} className={`maintenance-finding maintenance-finding--${item.status}`}>
        <span aria-hidden="true">{findingStatusMarks[item.status]}</span>
        <div>
          <small>{findingStatusLabels[item.status]}</small>
          <strong>{item.label}</strong>
          <p>{item.detail}</p>
          {item.recommendation && <p className="maintenance-recommendation">{item.recommendation}</p>}
        </div>
      </li>)}
    </ul>

    {plan.readiness !== "not_applicable" && <div className="maintenance-protection">
      <h3>Protection point</h3>
      <p>{plan.protection.verified
        ? `Blockstead re-checked this backup against its manifest and recorded checksum just now. ${plan.protection.detail}`
        : `There is no verified way back from this change yet. ${plan.protection.detail}`}</p>
      <Link className="button button--secondary" to={`/servers/${plan.profile_id}/backups`}>Open Backups</Link>
    </div>}

    {plan.readiness === "blocked" && <div className="maintenance-blocked" role="alert">
      <h3>Resolve this first</h3>
      <ul>{plan.blockers.map(blocker => <li key={blocker}>{blocker}</li>)}</ul>
      <p>Blockstead is not showing a plan for a change it cannot call safe. Nothing has been changed.</p>
    </div>}

    {!["blocked", "not_applicable"].includes(plan.readiness) && <>
      <ol className="maintenance-steps" aria-label="Reviewed plan">
        {plan.steps.map(step => <li key={step.id} className={`maintenance-step maintenance-step--${step.requirement}`}>
          <div>
            <small>{requirementLabels[step.requirement]}</small>
            <strong>{step.label}</strong>
            <p>{step.detail}</p>
          </div>
          {step.route && <Link className="button button--quiet" to={step.route}>Open</Link>}
        </li>)}
      </ol>

      <div className="maintenance-restart">
        <h3>Stop and restart expectation</h3>
        <p>{plan.restart_detail}</p>
      </div>
    </>}
  </>;
}
