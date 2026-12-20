import type {
  ClashIssueDetails,
  ClashMode,
  IdsIssueDetails,
  Issue,
  IssueSource,
  IssueStatus,
  SourceMode,
  Vec3,
} from "../types/api";

/* ------------------------------------------------------------------ */
/* Label dictionaries — keep in sync with backend/app/models/enums.py  */
/* ------------------------------------------------------------------ */

export const ISSUE_STATUS_ORDER: IssueStatus[] = [
  "unreviewed",
  "in_review",
  "resolved",
  "exception",
  "false_positive",
];

export const ISSUE_STATUS_LABELS: Record<IssueStatus, string> = {
  unreviewed: "Unreviewed",
  in_review: "In Review",
  resolved: "Resolved",
  exception: "Exception",
  false_positive: "False Positive",
};

export const SEVERITY_LABELS: Record<number, string> = {
  5: "Critical",
  4: "Major",
  3: "Moderate",
  2: "Minor",
  1: "Low",
};

export const SEVERITY_TONES: Record<number, string> = {
  5: "critical",
  4: "major",
  3: "moderate",
  2: "minor",
  1: "low",
};

export const SEVERITY_COLORS: Record<number, string> = {
  5: "#ff5f56",
  4: "#ff9a45",
  3: "#ffd166",
  2: "#4db8ff",
  1: "#94a3b8",
};

export const CLASH_MODE_LABELS: Record<ClashMode, string> = {
  collision: "Hard clash",
  intersection: "Intersection",
  clearance: "Clearance",
};

export const SOURCE_MODE_LABELS: Record<SourceMode, string> = {
  a: "All elements",
  e: "Exclude",
  i: "Include",
};

export const SOURCE_LABELS: Record<IssueSource, string> = {
  ids: "IDS",
  clash: "Clash",
};

export const STATUS_TONES: Record<IssueStatus, string> = {
  unreviewed: "neutral",
  in_review: "info",
  resolved: "success",
  exception: "warning",
  false_positive: "muted",
};

/** Mirrors backend scoring.ALLOWED_TRANSITIONS (same-state is a no-op). */
export const ALLOWED_TRANSITIONS: Record<IssueStatus, IssueStatus[]> = {
  unreviewed: ["in_review", "resolved", "exception", "false_positive"],
  in_review: ["unreviewed", "resolved", "exception", "false_positive"],
  resolved: ["in_review"],
  exception: ["in_review"],
  false_positive: ["in_review"],
};

export const OPEN_STATUSES: IssueStatus[] = ["unreviewed", "in_review"];
export const CLOSED_STATUSES: IssueStatus[] = ["resolved", "exception", "false_positive"];

export function isClosedStatus(status: IssueStatus): boolean {
  return CLOSED_STATUSES.includes(status);
}

export function transitionLabel(current: IssueStatus, next: IssueStatus): string {
  if (next === "in_review") {
    return current === "unreviewed" ? "Start review" : "Reopen in review";
  }
  if (next === "unreviewed") return "Send back";
  if (next === "resolved") return "Resolve";
  if (next === "exception") return "Exception";
  if (next === "false_positive") return "False positive";
  return ISSUE_STATUS_LABELS[next];
}

export function severityLabel(severity: number): string {
  return SEVERITY_LABELS[severity] ?? `S${severity}`;
}

export function severityTone(severity: number): string {
  return SEVERITY_TONES[severity] ?? "low";
}

/* ------------------------------------------------------------------ */
/* Type guards for `Issue.details`                                     */
/* ------------------------------------------------------------------ */

export function isClashDetails(details: Issue["details"]): details is ClashIssueDetails {
  return Array.isArray((details as ClashIssueDetails).clash_sets);
}

export function isIdsDetails(details: Issue["details"]): details is IdsIssueDetails {
  return typeof (details as IdsIssueDetails).facet_type === "string";
}

/* ------------------------------------------------------------------ */
/* Number / date formatting                                            */
/* ------------------------------------------------------------------ */

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: digits,
  })}%`;
}

export function formatMeters(value: number | null | undefined, digits = 3): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toFixed(digits)} m`;
}

/** Distance in millimetres below 1 m, metres above. */
export function formatDistance(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (Math.abs(value) < 1) return `${Math.round(value * 1000)} mm`;
  return `${value.toFixed(2)} m`;
}

export function formatMm(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${Math.round(value * 1000)} mm`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatVec(location: Vec3 | null | undefined): string {
  if (!location) return "—";
  return `X ${location.x.toFixed(2)} · Y ${location.y.toFixed(2)} · Z ${location.z.toFixed(2)} m`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(date);
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const diffMs = Date.now() - date.getTime();
  const seconds = Math.round(diffMs / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days === 1) return "yesterday";
  if (days < 7) return `${days} days ago`;
  return new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric" }).format(date);
}

export function formatDuration(startIso: string | null, endIso: string | null): string {
  if (!startIso || !endIso) return "—";
  const ms = new Date(endIso).getTime() - new Date(startIso).getTime();
  if (Number.isNaN(ms) || ms < 0) return "—";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

export function pluralize(count: number, singular: string, plural = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

export function initialsFromName(value: string | null | undefined): string {
  if (!value) return "—";
  const base = value.split("@")[0] ?? value;
  const parts = base.split(/[.\s_-]+/).filter(Boolean);
  const letters = parts.length >= 2 ? `${parts[0][0]}${parts[1][0]}` : base.slice(0, 2);
  return letters.toUpperCase();
}

export function shortGlobalId(guid: string | null | undefined): string {
  if (!guid) return "—";
  return guid.length > 12 ? `${guid.slice(0, 8)}…${guid.slice(-4)}` : guid;
}

/** Human-readable list of model coordinates for the selected element. */
export function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

export function joinClassNames(...values: Array<string | false | null | undefined>): string {
  return values.filter(Boolean).join(" ");
}
