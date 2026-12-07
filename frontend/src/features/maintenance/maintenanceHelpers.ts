import type { MaintenanceChangeId, MaintenancePlan, UpgradeCandidate } from "../../api/client";

export const findingStatusLabels = {
  ready: "Ready",
  attention: "Needs attention",
  blocked: "Stop",
  unknown: "Could not check",
  info: "Information",
} as const;

export const findingStatusMarks = {
  ready: "✓",
  attention: "!",
  blocked: "✕",
  unknown: "?",
  info: "i",
} as const;

export const requirementLabels = {
  required: "Required",
  recommended: "Recommended",
  not_needed: "Already satisfied",
} as const;

export const readinessLabels = {
  ready: "Safe to do now",
  ready_with_warnings: "Possible, with things to know",
  blocked: "Not safe yet",
  not_applicable: "Nothing to change",
} as const;

export const stepLabels = {
  patch: "Patch release",
  minor: "Minor release",
  major: "Major release",
  unknown: "Unrecognised version",
} as const;

/** Two hours out, rounded to the hour: a sane default for "later tonight". */
export function defaultRunAt() {
  const when = new Date(Date.now() + 2 * 60 * 60 * 1000);
  when.setMinutes(0, 0, 0);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}T${pad(when.getHours())}:${pad(when.getMinutes())}`;
}

/** Paper builds and Fabric loader versions can create multiple targets per release. */
export function upgradeCandidateKey(candidate: UpgradeCandidate) {
  return `${candidate.minecraft_version}::${candidate.paper_build ?? "auto"}::${candidate.loader_version ?? "auto"}`;
}

export function paperBuildLabel(candidate: UpgradeCandidate) {
  return candidate.paper_build == null ? "" : `Paper build ${candidate.paper_build}`;
}

export function fabricLoaderLabel(candidate: UpgradeCandidate) {
  return candidate.loader_version == null ? "" : `Fabric loader ${candidate.loader_version}`;
}

export function candidateArtifactIsPinned(
  distribution: string,
  candidate: UpgradeCandidate,
  candidateKey: string,
  selectedKey: string,
  reviewedKey: string | null,
  plan: MaintenancePlan | null,
) {
  if (distribution !== "paper" && distribution !== "fabric") return true;
  const targetIsCrossVersion = distribution === "paper"
    ? candidate.paper_build == null
    : candidate.loader_version == null;
  if (!targetIsCrossVersion) return true;
  if (selectedKey !== candidateKey || reviewedKey !== candidateKey || plan == null) return false;
  if (plan.upgrade_target !== candidate.minecraft_version) return false;
  return distribution === "paper"
    ? plan.upgrade_paper_build != null
    : plan.upgrade_loader_version != null;
}

export type PreflightInput = {
  id: MaintenanceChangeId;
  minecraftVersion?: string;
  paperBuild?: number;
  loaderVersion?: string;
  targetKey?: string;
};

export type ScheduleInput = {
  planId: string;
  changeId: MaintenanceChangeId;
  minecraftVersion?: string;
  paperBuild?: number;
  loaderVersion?: string;
  targetKey?: string;
};
