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

export interface FindingDetail extends FindingSummary {
  tenant: string;
  repo_hash: string | null;
  live_hash: string | null;
  diffs: FieldDiff[];
}

export interface Page<T> {
  items: T[];
  total: number;
}

export const STATUS_LABEL: Record<Status, string> = {
  in_sync: "In sync",
  drifted: "Drifted",
  missing_live: "Missing in tenant",
  unmanaged: "Unmanaged",
  assignment_missing: "Assignment missing",
  assignment_extra: "Extra assignment",
  error: "Error",
};

export const DRIFT_STATUSES: Status[] = [
  "drifted",
  "missing_live",
  "unmanaged",
  "assignment_missing",
  "assignment_extra",
  "error",
];

export const TYPE_LABEL: Record<ResourceType, string> = { profile: "Profile", script: "Script", app: "App" };
