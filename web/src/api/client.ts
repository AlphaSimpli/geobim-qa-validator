import type {
  AuditRun,
  AuditRunList,
  ClashSet,
  ClashSetCreate,
  Discipline,
  GeorefReport,
  HealthResponse,
  Issue,
  IssueListResponse,
  IssueQuery,
  IssueUpdate,
} from "../types/api";

export const API_PREFIX: string =
  (import.meta.env.VITE_API_PREFIX as string | undefined)?.replace(/\/$/, "") ?? "/api/v1";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function extractDetail(payload: unknown, fallback: string): string {
  if (typeof payload === "string" && payload.trim()) {
    return payload.trim();
  }
  if (payload && typeof payload === "object") {
    const detail = (payload as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail.trim();
    }
    if (Array.isArray(detail)) {
      const parts = detail
        .map((item) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const entry = item as { loc?: unknown[]; msg?: string };
            const loc = Array.isArray(entry.loc) ? entry.loc.slice(1).join(".") : "";
            return [loc, entry.msg].filter(Boolean).join(": ");
          }
          return "";
        })
        .filter(Boolean);
      if (parts.length > 0) return parts.join("; ");
    }
  }
  return fallback;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
        ...(init?.headers ?? {}),
      },
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(
      0,
      "Cannot reach the GeoBIM QA API. Check that the backend is running and try again.",
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const isJson = (response.headers.get("content-type") ?? "").includes("json");
  const payload: unknown = isJson ? await response.json().catch(() => null) : await response.text().catch(() => "");

  if (!response.ok) {
    throw new ApiError(
      response.status,
      extractDetail(payload, `Request failed with HTTP ${response.status}`),
    );
  }
  return payload as T;
}

/* ------------------------------------------------------------------ */
/* Health                                                              */
/* ------------------------------------------------------------------ */

export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return request<HealthResponse>("/health", { signal });
}

/* ------------------------------------------------------------------ */
/* Clash sets                                                          */
/* ------------------------------------------------------------------ */

export function listClashSets(signal?: AbortSignal): Promise<ClashSet[]> {
  return request<ClashSet[]>("/clash-sets", { signal });
}

export function createClashSet(payload: ClashSetCreate): Promise<ClashSet> {
  return request<ClashSet>("/clash-sets", { method: "POST", body: JSON.stringify(payload) });
}

export function deleteClashSet(clashSetId: string): Promise<void> {
  return request<void>(`/clash-sets/${clashSetId}`, { method: "DELETE" });
}

/* ------------------------------------------------------------------ */
/* Audits                                                              */
/* ------------------------------------------------------------------ */

export interface UploadModelInput {
  file: File;
  discipline: Discipline;
}

export interface UploadAuditInput {
  /** Legacy single-file upload (kept for backward compatibility). */
  file?: File;
  /** One or more IFC models with per-model disciplines (federated uploads). */
  files?: UploadModelInput[];
  /** Shared optional IDS ruleset applied to every model. */
  idsFile?: File | null;
  /** Optional expected CRS for the georeferencing pre-flight (e.g. EPSG:26918). */
  expectedEpsg?: string;
  name?: string;
  clashSetIds?: string[];
}

export function createAudit(input: UploadAuditInput): Promise<AuditRun> {
  const models: UploadModelInput[] =
    input.files && input.files.length > 0
      ? input.files
      : input.file
        ? [{ file: input.file, discipline: "OTHER" }]
        : [];
  if (models.length === 0) {
    return Promise.reject(new ApiError(422, "At least one .ifc file is required."));
  }

  const form = new FormData();
  if (models.length === 1) {
    // Single-model uploads keep the original v0.1 multipart shape.
    const [model] = models;
    form.append("file", model.file, model.file.name);
    if (model.discipline && model.discipline !== "OTHER") {
      form.append("discipline", model.discipline);
    }
  } else {
    // First model travels as `file`, additional models as repeated `files`.
    // `disciplines` aligns positionally with the uploaded IFC order.
    form.append("file", models[0].file, models[0].file.name);
    for (const model of models.slice(1)) {
      form.append("files", model.file, model.file.name);
    }
    for (const model of models) form.append("disciplines", model.discipline);
  }
  if (input.idsFile) form.append("ids_file", input.idsFile, input.idsFile.name);
  if (input.expectedEpsg?.trim()) form.append("expected_epsg", input.expectedEpsg.trim());
  if (input.name?.trim()) form.append("name", input.name.trim());
  for (const id of input.clashSetIds ?? []) form.append("clash_set_ids", id);
  return request<AuditRun>("/audits", { method: "POST", body: form });
}

export function runDemoAudit(): Promise<AuditRun> {
  return request<AuditRun>("/audits/demo", { method: "POST" });
}

export function runFederatedDemoAudit(): Promise<AuditRun> {
  return request<AuditRun>("/audits/demo-federated", { method: "POST" });
}

export function listAudits(limit = 30, signal?: AbortSignal): Promise<AuditRunList> {
  return request<AuditRunList>(`/audits?limit=${limit}`, { signal });
}

export function getAudit(auditId: string, signal?: AbortSignal): Promise<AuditRun> {
  return request<AuditRun>(`/audits/${auditId}`, { signal });
}

export function deleteAudit(auditId: string): Promise<void> {
  return request<void>(`/audits/${auditId}`, { method: "DELETE" });
}

export function getAuditGeoref(auditId: string, signal?: AbortSignal): Promise<GeorefReport> {
  return request<GeorefReport>(`/audits/${auditId}/georef`, { signal });
}

/* ------------------------------------------------------------------ */
/* Issues                                                              */
/* ------------------------------------------------------------------ */

export function listIssues(
  auditId: string,
  query: IssueQuery = {},
  signal?: AbortSignal,
): Promise<IssueListResponse> {
  const params = new URLSearchParams();
  for (const status of query.status ?? []) params.append("status", status);
  for (const severity of query.severity ?? []) params.append("severity", String(severity));
  if (query.source_type) params.append("source_type", query.source_type);
  for (const discipline of query.discipline ?? []) params.append("discipline", discipline);
  if (query.search?.trim()) params.append("search", query.search.trim());
  params.append("sort", query.sort ?? "severity_desc");
  params.append("limit", String(query.limit ?? 500));
  params.append("offset", String(query.offset ?? 0));
  return request<IssueListResponse>(`/audits/${auditId}/issues?${params.toString()}`, { signal });
}

export function getIssue(issueId: string, signal?: AbortSignal): Promise<Issue> {
  return request<Issue>(`/issues/${issueId}`, { signal });
}

export function updateIssue(issueId: string, patch: IssueUpdate): Promise<Issue> {
  return request<Issue>(`/issues/${issueId}`, { method: "PATCH", body: JSON.stringify(patch) });
}

/* ------------------------------------------------------------------ */
/* Download links (browser-native GET requests)                        */
/* ------------------------------------------------------------------ */

export function auditSceneUrl(auditId: string): string {
  return `${API_PREFIX}/audits/${auditId}/scene`;
}

export function auditModelSceneUrl(auditId: string, modelId: string): string {
  return `${API_PREFIX}/audits/${auditId}/models/${modelId}/scene`;
}

export function auditBcfUrl(auditId: string): string {
  return `${API_PREFIX}/audits/${auditId}/exports/bcf`;
}

export function issueBcfUrl(issueId: string): string {
  return `${API_PREFIX}/issues/${issueId}/exports/bcf`;
}

export function auditIdsReportUrl(auditId: string): string {
  return `${API_PREFIX}/audits/${auditId}/exports/ids-report`;
}
