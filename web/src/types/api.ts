/** Typed mirrors of the FastAPI Pydantic schemas (backend/app/schemas). */

export type AuditStatus = "queued" | "running" | "succeeded" | "failed";
export type IssueSource = "ids" | "clash";
export type IssueStatus =
  | "unreviewed"
  | "in_review"
  | "resolved"
  | "exception"
  | "false_positive";
export type ClashMode = "collision" | "intersection" | "clearance";
export type SourceMode = "a" | "e" | "i";
export type IssueSort =
  | "severity_desc"
  | "severity_asc"
  | "created_desc"
  | "created_asc"
  | "status";

export interface Vec3 {
  x: number;
  y: number;
  z: number;
}

export interface Bounds {
  min: number[];
  max: number[];
}

/* ------------------------------------------------------------------ */
/* Health                                                              */
/* ------------------------------------------------------------------ */

export interface DependencyHealth {
  status: "up" | "down";
  detail: string | null;
  latency_ms: number | null;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  service: string;
  version: string;
  environment: string;
  timestamp: string;
  checks: Record<string, DependencyHealth>;
}

/* ------------------------------------------------------------------ */
/* Clash sets                                                          */
/* ------------------------------------------------------------------ */

export interface ClashSet {
  id: string;
  name: string;
  description: string;
  mode: ClashMode;
  selector_a: string;
  selector_b: string;
  source_mode_a: SourceMode;
  source_mode_b: SourceMode;
  tolerance: number | null;
  clearance: number | null;
  allow_touching: boolean;
  check_all: boolean;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface ClashSetCreate {
  name: string;
  description?: string;
  mode: ClashMode;
  selector_a: string;
  selector_b: string;
  source_mode_a?: SourceMode;
  source_mode_b?: SourceMode;
  tolerance?: number | null;
  clearance?: number | null;
  allow_touching?: boolean;
  check_all?: boolean;
}

/* ------------------------------------------------------------------ */
/* Audit runs                                                          */
/* ------------------------------------------------------------------ */

export interface ElementInfo {
  global_id: string;
  ifc_class: string;
  name: string | null;
  tag: string | null;
  storey: string | null;
}

export interface SceneInfo {
  origin_lon: number;
  origin_lat: number;
  origin_z: number;
  origin_label: string;
  unit: "meters";
  up_axis: "Z";
}

export interface GlbSummary {
  converter: string;
  node_count: number;
  size_bytes: number;
}

export interface IdsSummary {
  title: string | null;
  specs_total: number;
  specs_passed: number;
  total_checks: number;
  passed_checks: number;
  failed_checks: number;
  accuracy_pct: number | null;
}

export interface ClashSetRunSummary {
  id: string;
  name: string;
  mode: string;
  raw_clashes: number;
  kept_clashes: number;
  error: string | null;
}

export interface ClashRunSummary {
  sets: ClashSetRunSummary[];
  raw_clashes: number;
  unique_clashes: number;
}

export interface AuditSummary {
  ifc_schema: string;
  ifc_classes: Record<string, number>;
  model_bounds: Bounds | null;
  elements: ElementInfo[];
  scene: SceneInfo | null;
  glb: GlbSummary | null;
  ids: IdsSummary;
  clash: ClashRunSummary;
}

export interface IssueStats {
  total_issues: number;
  open_issues: number;
  closed_issues: number;
  critical_clashes: number;
  ids_issues: number;
  clash_issues: number;
  by_severity: Record<string, number>;
  by_status: Record<IssueStatus, number>;
  by_source: Record<IssueSource, number>;
}

export interface AuditUrls {
  self: string;
  issues: string;
  model_glb: string | null;
  bcf_export: string | null;
  ids_report: string | null;
}

export interface AuditRun {
  id: string;
  name: string;
  status: AuditStatus;
  stage: string;
  progress: number;
  error_message: string | null;
  original_filename: string;
  ids_filename: string | null;
  ids_source: "default" | "uploaded" | string;
  clash_set_ids: string[];
  clash_set_names: string[];
  total_elements: number;
  total_checks: number;
  passed_checks: number;
  failed_checks: number;
  accuracy_pct: number | null;
  specs_total: number;
  specs_passed: number;
  summary: AuditSummary;
  stats: IssueStats;
  urls: AuditUrls;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface AuditRunList {
  items: AuditRun[];
  total: number;
  limit: number;
  offset: number;
}

/* ------------------------------------------------------------------ */
/* Issues                                                              */
/* ------------------------------------------------------------------ */

export interface ReviewHistoryEntry {
  at: string;
  author: string;
  action: string;
  from_status: IssueStatus | null;
  to_status: IssueStatus | null;
  from_severity: number | null;
  to_severity: number | null;
  note: string | null;
}

export interface ClashSetOccurrence {
  id: string;
  name: string;
  mode: ClashMode;
  type: string | null;
  severity: number;
  distance: number;
  required_clearance: number | null;
  ratio: number | null;
  points: { a: number[] | null; b: number[] | null };
}

export interface ClashIssueDetails {
  primary_mode: ClashMode;
  primary_mode_label: string;
  detected_by: string[];
  raw_occurrences: number;
  required_clearance: number | null;
  ratio: number | null;
  clash_sets: ClashSetOccurrence[];
  a: { global_id: string; ifc_class: string | null; name: string | null };
  b: { global_id: string; ifc_class: string | null; name: string | null };
  severity_rationale: string;
}

export interface IdsIssueDetails {
  facet_type: string;
  facet_label: string;
  facet_value: string;
  reason: string;
  element_tag: string | null;
  element_name: string | null;
  specification: string;
  specification_description: string;
  specification_status: boolean;
  severity_rationale: string;
}

export interface Issue {
  id: string;
  audit_run_id: string;
  source_type: IssueSource;
  fingerprint: string;
  title: string;
  description: string;
  severity: number;
  status: IssueStatus;
  ifc_global_id: string | null;
  ifc_class: string | null;
  element_name: string | null;
  related_global_id: string | null;
  related_ifc_class: string | null;
  related_element_name: string | null;
  specification: string | null;
  requirement: string | null;
  location: Vec3 | null;
  location_2: Vec3 | null;
  distance: number | null;
  clash_mode: ClashMode | null;
  details: ClashIssueDetails | IdsIssueDetails | Record<string, unknown>;
  assignee: string | null;
  review_history: ReviewHistoryEntry[];
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
}

export interface IssueListResponse {
  audit_id: string;
  items: Issue[];
  total: number;
  limit: number;
  offset: number;
  stats: IssueStats;
}

export interface IssueUpdate {
  status?: IssueStatus;
  severity?: number;
  assignee?: string;
  note?: string;
  author?: string;
}

export interface IssueQuery {
  status?: IssueStatus[];
  severity?: number[];
  source_type?: IssueSource;
  search?: string;
  sort?: IssueSort;
  limit?: number;
  offset?: number;
}
