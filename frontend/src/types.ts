// Mirrors the backend API (backend/src/stray_control/api/schemas.py).
export type Status =
  | "in_sync"
  | "drifted"
  | "missing_live"
  | "unmanaged"
  | "assignment_missing"
  | "assignment_extra"
  | "error";

export type ResourceType = "profile" | "script" | "app";

export interface ScanSummary {
  id: number;
  tenant: string;
  status: "running" | "completed" | "failed";
  started_at: string;
  finished_at: string | null;
  repo_commit: string | null;
  repo_dirty: boolean;
  assignments_checked: boolean;
  mcp_calls: number;
  counts: Partial<Record<Status, number>>;
  errors: string[];
}

export interface TenantSummary {
  name: string;
  environment: string;
  approval: "direct" | "pull_request";
  resources: ResourceType[];
  assignments_enabled: boolean;
  remediation_enabled: boolean;
  scanning: boolean;
  latest_scan: ScanSummary | null;
  latest_completed_scan: ScanSummary | null;
}

export interface FindingSummary {
  id: number;
  scan_id: number;
  key: string;
  resource_type: ResourceType;
  item_id: string;
  name: string;
  status: Status;
  action: string;
  repo_path: string | null;
  note: string | null;
  live_updated_at: string | null;
  diff_count: number;
}

export interface FieldDiff {
  kind: "info" | "content" | "assignment";
  path: string;
  repo: unknown;
  live: unknown;
  changes: string[];
  text_diff: string | null;
}

export interface RemediationPlan {
  offered: boolean;
  eligible: boolean;
  reason: string | null;
  command: string | null;
  environment: string | null;
  confirm_tenant: boolean;
}

export interface RemediationResult {
  id: number;
  ok: boolean;
  exit_code: number | null;
  output: string;
  ran: boolean;
  rescan_id: number | null;
}

export interface RemediationRow {
  id: number;
  tenant: string;
  principal: string;
  started_at: string;
  finished_at: string | null;
  status: "started" | "succeeded" | "failed";
  resource_type: ResourceType;
  item_id: string;
  action: string;
  exit_code: number | null;
  output: string | null;
}

export interface FindingDetail extends FindingSummary {
  tenant: string;
  repo_commit: string | null;
  remediation: RemediationPlan;
  repo_hash: string | null;
  live_hash: string | null;
  diffs: FieldDiff[];
}

export interface Page<T> {
  items: T[];
  total: number;
}

export type Kind = "synced" | "drifted" | "added" | "removed" | "changed" | "unknown";

/** Brand state for each finding status. Shape, word and colour all come from this. */
export const STATUS_KIND: Record<Status, Exclude<Kind, "drifted">> = {
  in_sync: "synced",
  drifted: "changed",
  missing_live: "removed",
  unmanaged: "added",
  assignment_missing: "removed",
  assignment_extra: "added",
  error: "unknown",
};

export const STATUS_LABEL: Record<Status, string> = {
  in_sync: "In sync",
  drifted: "Changed",
  missing_live: "Removed",
  unmanaged: "Added",
  assignment_missing: "Assignment removed",
  assignment_extra: "Assignment added",
  error: "Unknown",
};

export const STATUS_HELP: Record<Status, string> = {
  in_sync: "Matches the repo",
  drifted: "Value differs from the repo",
  missing_live: "In the repo, missing in the tenant",
  unmanaged: "In the tenant, not in the repo",
  assignment_missing: "Blueprint assignment declared in the repo, missing in the tenant",
  assignment_extra: "Blueprint assignment in the tenant, not declared in the repo",
  error: "Could not be read",
};

export const KIND_LABEL: Record<Kind, string> = {
  synced: "In sync",
  drifted: "Drifted",
  added: "Added",
  removed: "Removed",
  changed: "Changed",
  unknown: "Unknown",
};

/** Statuses behind each summary tile, for linking a tile to the explorer. */
export const KIND_STATUSES: Record<Kind, Status[]> = {
  synced: ["in_sync"],
  drifted: ["drifted", "missing_live", "unmanaged", "assignment_missing", "assignment_extra"],
  added: ["unmanaged", "assignment_extra"],
  removed: ["missing_live", "assignment_missing"],
  changed: ["drifted"],
  unknown: ["error"],
};

export function kindCounts(counts: Partial<Record<Status, number>>): Record<Kind, number> {
  const out = {} as Record<Kind, number>;
  for (const kind of Object.keys(KIND_STATUSES) as Kind[]) out[kind] = KIND_STATUSES[kind].reduce((n, s) => n + (counts[s] ?? 0), 0);
  return out;
}

export const DRIFT_STATUSES: Status[] = [
  "drifted",
  "missing_live",
  "unmanaged",
  "assignment_missing",
  "assignment_extra",
  "error",
];

export const TYPE_LABEL: Record<ResourceType, string> = { profile: "Profile", script: "Script", app: "App" };
