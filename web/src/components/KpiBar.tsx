import { useEffect, useRef, useState } from "react";
import { getAuditGeoref } from "../api/client";
import {
  formatArea,
  formatMeters,
  formatNumber,
  formatPercent,
  formatVolume,
  GEOREF_STATUS_LABELS,
  pluralize,
} from "../lib/format";
import { disciplineTintHex } from "../lib/scene";
import type {
  AuditRun,
  GeorefModel,
  GeorefPairwise,
  GeorefReport,
  GeorefStatus,
  IssueStats,
  IssueStatus,
} from "../types/api";

export interface KpiBarProps {
  audit: AuditRun;
  stats: IssueStats;
}

const STATUS_DOT: Record<IssueStatus, string> = {
  unreviewed: "#94a3b8",
  in_review: "#38bdf8",
  resolved: "#34d399",
  exception: "#fbbf24",
  false_positive: "#64748b",
};

const STATUS_ROWS: Array<{ status: IssueStatus; label: string }> = [
  { status: "unreviewed", label: "Unreviewed" },
  { status: "in_review", label: "In review" },
  { status: "resolved", label: "Resolved" },
  { status: "exception", label: "Exception" },
  { status: "false_positive", label: "False positive" },
];

const SEVERITIES = [5, 4, 3, 2, 1];
const SEVERITY_COLORS: Record<number, string> = {
  5: "#f87171",
  4: "#fb923c",
  3: "#fbbf24",
  2: "#38bdf8",
  1: "#94a3b8",
};
const SEVERITY_NAMES: Record<number, string> = {
  5: "Critical",
  4: "Major",
  3: "Moderate",
  2: "Minor",
  1: "Low",
};

function accuracyTone(value: number | null): "good" | "warn" | "bad" | "empty" {
  if (value === null || Number.isNaN(value)) return "empty";
  if (value >= 90) return "good";
  if (value >= 65) return "warn";
  return "bad";
}

type GeorefTone = GeorefStatus | "pending" | "idle";

function georefTone(status: GeorefStatus | null, pending: boolean): GeorefTone {
  if (status) return status;
  return pending ? "pending" : "idle";
}

function statusLabel(status: GeorefStatus | null, pending: boolean): string {
  if (status) return GEOREF_STATUS_LABELS[status];
  return pending ? "PENDING" : "N/A";
}

function triState(value: boolean | null | undefined, yes: string, no: string, unknown = "Unknown"): string {
  if (value === true) return yes;
  if (value === false) return no;
  return unknown;
}

function triTone(value: boolean | null | undefined): "ok" | "bad" | "neutral" {
  if (value === true) return "ok";
  if (value === false) return "bad";
  return "neutral";
}

function overlapSummary(pair: GeorefPairwise): string {
  if (pair.bounds_overlap === true) {
    const area = pair.xy_overlap_area_m2 != null ? ` · ${formatArea(pair.xy_overlap_area_m2)}` : "";
    return `Overlap${area}`;
  }
  if (pair.bounds_overlap === false) return "No XY overlap";
  return "Unknown";
}

function formatScaleDelta(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return value === 0 ? "0" : value.toExponential(2);
}

function mapConversionText(model: GeorefModel): string {
  const conversion = model.map_conversion;
  if (!conversion) return "Missing";
  const parts = [
    `E ${formatNumber(conversion.Eastings, 3)}`,
    `N ${formatNumber(conversion.Northings, 3)}`,
    `H ${formatNumber(conversion.OrthogonalHeight, 3)}`,
    `Scale ${formatNumber(conversion.Scale, 6)}`,
  ];
  return parts.join(" · ");
}

function GeorefModelCard({ model }: { model: GeorefModel }) {
  const crsText = model.normalized_crs ?? model.crs_name ?? "Not declared";
  const missing = model.map_conversion_missing ?? [];
  return (
    <article className="georef-model">
      <header className="georef-model-head">
        <span
          className="discipline-badge"
          style={{ ["--discipline-color" as string]: disciplineTintHex(model.discipline) }}
        >
          {model.discipline}
        </span>
        <strong className="georef-model-name" title={model.filename}>
          {model.filename}
        </strong>
        <span className={`georef-flag ${model.georeferenced ? "is-ok" : "is-bad"}`}>
          <calcite-icon icon={model.georeferenced ? "check-circle" : "exclamation-mark-triangle"} scale="s" />
          {model.georeferenced ? "Georeferenced" : "Not georeferenced"}
        </span>
      </header>
      <dl className="georef-facts">
        <div>
          <dt>EPSG / CRS</dt>
          <dd>
            {crsText}
            {model.crs_valid ? "" : " · invalid"}
          </dd>
        </div>
        <div>
          <dt>Schema</dt>
          <dd>{model.ifc_schema || "—"}</dd>
        </div>
        <div>
          <dt>Length unit</dt>
          <dd>
            {model.length_unit || "—"}
            {model.length_unit_scale && model.length_unit_scale !== 1
              ? ` · ×${formatNumber(model.length_unit_scale, 4)}`
              : ""}
          </dd>
        </div>
        <div>
          <dt>Map unit</dt>
          <dd>{model.map_unit || "—"}</dd>
        </div>
        <div>
          <dt>Grid north</dt>
          <dd>{formatNumber(model.grid_north_deg, 3)}°</dd>
        </div>
        <div className="georef-fact-wide">
          <dt>Map conversion</dt>
          <dd>
            {mapConversionText(model)}
            {missing.length > 0 ? (
              <span className="georef-missing"> · missing {missing.join(", ")}</span>
            ) : null}
          </dd>
        </div>
      </dl>
    </article>
  );
}

function GeorefPairCard({ pair }: { pair: GeorefPairwise }) {
  const checks = pair.checks ?? [];
  return (
    <article className={`georef-pair ${pair.aligned ? "is-aligned" : "is-misaligned"}`}>
      <header className="georef-pair-head">
        <span
          className="discipline-badge"
          style={{ ["--discipline-color" as string]: disciplineTintHex(pair.model_a_discipline) }}
        >
          {pair.model_a_discipline}
        </span>
        <span className="georef-pair-file" title={pair.model_a_filename}>
          {pair.model_a_filename}
        </span>
        <span className="discipline-arrow" aria-hidden="true">
          ↔
        </span>
        <span
          className="discipline-badge"
          style={{ ["--discipline-color" as string]: disciplineTintHex(pair.model_b_discipline) }}
        >
          {pair.model_b_discipline}
        </span>
        <span className="georef-pair-file" title={pair.model_b_filename}>
          {pair.model_b_filename}
        </span>
        <span className={`georef-flag ${pair.aligned ? "is-ok" : "is-bad"}`}>
          {pair.aligned ? "Aligned" : "Check"}
        </span>
      </header>
      <div className="georef-pair-facts">
        <span className={`georef-fact-chip tone-${triTone(pair.bounds_overlap)}`}>
          <strong>BBox</strong> {overlapSummary(pair)}
        </span>
        <span className={`georef-fact-chip tone-${triTone(pair.crs_match)}`}>
          <strong>CRS</strong> {triState(pair.crs_match, "match", "mismatch")}
        </span>
        <span className={`georef-fact-chip tone-${triTone(pair.schema_match)}`}>
          <strong>Schema</strong> {triState(pair.schema_match, "match", "mismatch")}
        </span>
        <span className={`georef-fact-chip tone-${triTone(pair.length_unit_match)}`}>
          <strong>Units</strong> {triState(pair.length_unit_match, "match", "mismatch")}
        </span>
        <span className="georef-fact-chip">
          <strong>Origin Δ H/V</strong> {formatMeters(pair.origin_horizontal_delta_m, 3)} /{" "}
          {formatMeters(pair.origin_vertical_delta_m, 3)}
        </span>
        <span className="georef-fact-chip">
          <strong>Scale Δ</strong> {formatScaleDelta(pair.scale_relative_delta)}
        </span>
        <span className="georef-fact-chip">
          <strong>Grid N Δ</strong>{" "}
          {pair.grid_north_delta_deg != null ? `${formatNumber(pair.grid_north_delta_deg, 4)}°` : "—"}
        </span>
        {pair.overlap_volume_m3 != null ? (
          <span className="georef-fact-chip">
            <strong>Overlap vol</strong> {formatVolume(pair.overlap_volume_m3)}
          </span>
        ) : null}
      </div>
      {checks.length > 0 ? (
        <div className="georef-pair-checks">
          {checks.map((code) => (
            <code className="check-code" key={code}>
              {code}
            </code>
          ))}
        </div>
      ) : null}
    </article>
  );
}

/** Accuracy, triage, risk and workflow KPIs for the selected audit. */
export default function KpiBar({ audit, stats }: KpiBarProps) {
  const accuracy = audit.accuracy_pct;
  const tone = accuracyTone(accuracy);
  const accuracyText = formatPercent(accuracy, 1);
  const meterWidth = accuracy === null ? 0 : Math.max(0, Math.min(100, accuracy));
  const total = stats.total_issues;
  const open = stats.open_issues;
  const closed = stats.closed_issues;
  const openShare = total > 0 ? open / total : 0;
  const donutRadius = 25;
  const donutCircumference = 2 * Math.PI * donutRadius;
  const donutDash = donutCircumference * openShare;
  const maxSeverityCount = Math.max(1, ...SEVERITIES.map((level) => stats.by_severity[String(level)] ?? 0));
  const idsTitle = audit.summary.ids.title;
  const models = audit.models ?? [];
  const georefIssues = stats.georef_issues ?? 0;

  const [georefOpen, setGeorefOpen] = useState(false);
  const [fetchedReport, setFetchedReport] = useState<GeorefReport | null>(null);
  const [georefLoading, setGeorefLoading] = useState(false);
  const [georefError, setGeorefError] = useState<string | null>(null);
  const auditIdRef = useRef(audit.id);
  auditIdRef.current = audit.id;

  const georefSummary = audit.georef_summary ?? null;
  const georefStatus: GeorefStatus | null = audit.georef_status ?? georefSummary?.status ?? null;
  const pendingGeoref = audit.status === "queued" || audit.status === "running";
  const report = fetchedReport ?? audit.georef_report ?? null;
  const georefToneValue = georefTone(georefStatus, pendingGeoref);
  const georefStatusText = statusLabel(georefStatus, pendingGeoref);

  useEffect(() => {
    setGeorefOpen(false);
    setFetchedReport(null);
    setGeorefError(null);
    setGeorefLoading(false);
  }, [audit.id]);

  useEffect(() => {
    if (!georefOpen) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setGeorefOpen(false);
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [georefOpen]);

  const handleGeorefToggle = () => {
    if (georefOpen) {
      setGeorefOpen(false);
      return;
    }
    setGeorefOpen(true);
    if (report || georefLoading) return;
    if (audit.status !== "succeeded" || !georefStatus) return;
    setGeorefLoading(true);
    setGeorefError(null);
    const requestedAuditId = audit.id;
    void getAuditGeoref(requestedAuditId)
      .then((fetched) => {
        if (auditIdRef.current === requestedAuditId) setFetchedReport(fetched);
      })
      .catch((reason: unknown) => {
        if (auditIdRef.current === requestedAuditId) {
          setGeorefError(reason instanceof Error ? reason.message : String(reason));
        }
      })
      .finally(() => {
        if (auditIdRef.current === requestedAuditId) setGeorefLoading(false);
      });
  };

  const georefCounts = report?.counts ?? georefSummary?.counts ?? null;
  const expectedEpsg = report?.expected_epsg ?? georefSummary?.expected_epsg ?? audit.expected_epsg ?? null;
  const modelCount = report?.models.length ?? georefSummary?.model_count ?? models.length;
  const georeferencedCount =
    georefSummary?.georeferenced_count ??
    report?.models.filter((model) => model.georeferenced).length ??
    0;
  const pairwiseOk =
    georefSummary?.pairwise_ok ??
    (report && report.pairwise.length > 0
      ? report.pairwise.every((pair) => pair.aligned)
      : null);
  const georefRunError = report?.error ?? georefSummary?.error ?? null;

  let georefSummaryText: string;
  if (georefStatus) {
    const parts = [
      `${georeferencedCount}/${modelCount} models georeferenced`,
      expectedEpsg ? `expected ${expectedEpsg}` : "no expected EPSG",
    ];
    if (georefCounts) parts.push(`${georefCounts.fail} fail · ${georefCounts.warn} warn`);
    if (pairwiseOk !== null) parts.push(`pairwise ${pairwiseOk ? "aligned" : "misaligned"}`);
    georefSummaryText = parts.join(" · ");
  } else if (pendingGeoref) {
    georefSummaryText = "Georeferencing pre-flight runs automatically with the audit";
  } else if (audit.status === "failed") {
    georefSummaryText = "Audit failed before georeferencing ran";
  } else {
    georefSummaryText = "Not run for single-model audits";
  }

  const findings = (report?.checks ?? []).filter(
    (check) => check.level === "warn" || check.level === "fail",
  );

  return (
    <section className="kpi-bar" aria-label="Audit key performance indicators">
      {/* IDS accuracy ------------------------------------------------ */}
      <article className="kpi-cell kpi-accuracy">
        <header className="kpi-head">
          <calcite-icon icon="shield-coin" scale="s" />
          <span>IDS compliance</span>
          <span className="kpi-head-right" title={idsTitle ?? undefined}>
            {pluralize(audit.specs_total, "spec")}
          </span>
        </header>
        <div className="kpi-value-row">
          <span className={`kpi-value tone-${tone}`}>{accuracyText}</span>
          <span className="kpi-value-side">
            {audit.passed_checks} / {audit.total_checks} checks passed
          </span>
        </div>
        <div
          className={`kpi-meter tone-${tone}`}
          role="meter"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(meterWidth)}
          aria-label="IDS check accuracy"
        >
          <span style={{ width: `${meterWidth}%` }} />
        </div>
        {models.length >= 2 ? (
          <div className="kpi-models" aria-label="Per-model IDS compliance">
            {models.map((model) => {
              const modelTone = accuracyTone(model.accuracy_pct);
              return (
                <div
                  className="kpi-model-row"
                  key={model.id}
                  title={`${model.filename}${model.ids_summary?.title ? ` — ${model.ids_summary.title}` : ""}`}
                >
                  <span className={`discipline-dot tint-${model.discipline}`} aria-hidden="true" />
                  <span className="kpi-model-disc">{model.discipline}</span>
                  <span className="kpi-model-name">{model.filename}</span>
                  <span className={`kpi-model-pct tone-${modelTone}`}>
                    {formatPercent(model.accuracy_pct, 0)}
                  </span>
                </div>
              );
            })}
          </div>
        ) : null}
        <footer className="kpi-foot">
          <span>
            {audit.specs_passed} / {audit.specs_total} specifications passed
          </span>
          <span className="kpi-foot-count">{audit.failed_checks} failed</span>
        </footer>
      </article>

      {/* Issue triage ------------------------------------------------ */}
      <article className="kpi-cell kpi-triage">
        <header className="kpi-head">
          <calcite-icon icon="list-check" scale="s" />
          <span>Issue triage</span>
          <span className="kpi-head-right kpi-live">
            <i className="live-dot" />
            Live
          </span>
        </header>
        <div className="triage-body">
          <div className="donut" aria-hidden="true">
            <svg viewBox="0 0 64 64" role="presentation">
              <circle cx="32" cy="32" r={donutRadius} className="donut-track" />
              {total > 0 ? (
                <circle
                  cx="32"
                  cy="32"
                  r={donutRadius}
                  className="donut-open"
                  strokeDasharray={`${donutDash} ${donutCircumference - donutDash}`}
                />
              ) : null}
            </svg>
            <span className="donut-center">{total}</span>
          </div>
          <div className="triage-legend">
            <div className="triage-row">
              <i className="triage-dot is-open" />
              <span className="triage-label">Open</span>
              <strong>{open}</strong>
            </div>
            <div className="triage-row">
              <i className="triage-dot is-closed" />
              <span className="triage-label">Closed</span>
              <strong>{closed}</strong>
            </div>
            <div className="triage-sources">
              <span>
                <i className="triage-dot is-ids" />
                IDS {stats.ids_issues}
              </span>
              <span>
                <i className="triage-dot is-clash" />
                Clash {stats.clash_issues}
              </span>
              <span>
                <i className="triage-dot is-georef" />
                Georef {georefIssues}
              </span>
            </div>
          </div>
        </div>
      </article>

      {/* Risk profile ------------------------------------------------ */}
      <article className="kpi-cell kpi-risk">
        <header className="kpi-head">
          <calcite-icon icon="exclamation-mark-triangle" scale="s" />
          <span>Risk profile</span>
          <span className="kpi-head-right">Severity mix</span>
        </header>
        <div className="risk-bars">
          {SEVERITIES.map((level) => {
            const count = stats.by_severity[String(level)] ?? 0;
            const width = count > 0 ? Math.max(6, (count / maxSeverityCount) * 100) : 0;
            return (
              <div className="risk-row" key={level} title={`Severity ${level} — ${SEVERITY_NAMES[level]}: ${count}`}>
                <span className="risk-code">S{level}</span>
                <div className="risk-track">
                  <span style={{ width: `${width}%`, background: SEVERITY_COLORS[level] }} />
                </div>
                <span className="risk-count">{count}</span>
              </div>
            );
          })}
        </div>
        <footer className="kpi-foot">
          <span className="kpi-critical">
            <calcite-icon icon="flash" scale="s" />
            {pluralize(stats.critical_clashes, "critical clash", "critical clashes")}
          </span>
          <span className="kpi-foot-count">S5 open</span>
        </footer>
      </article>

      {/* Review workflow -------------------------------------------- */}
      <article className="kpi-cell kpi-workflow">
        <header className="kpi-head">
          <calcite-icon icon="user-to-device" scale="s" />
          <span>Review workflow</span>
          <span className="kpi-head-right">{closed} closed</span>
        </header>
        <div className="workflow-list">
          {STATUS_ROWS.map(({ status, label }) => {
            const count = stats.by_status[status] ?? 0;
            const share = total > 0 ? count / total : 0;
            return (
              <div className={`workflow-row${count > 0 ? " has-value" : ""}`} key={status}>
                <i className="workflow-dot" style={{ background: STATUS_DOT[status] }} />
                <span className="workflow-label">{label}</span>
                <span className="workflow-track">
                  <span style={{ width: `${share * 100}%`, background: STATUS_DOT[status] }} />
                </span>
                <strong className="workflow-count">{count}</strong>
              </div>
            );
          })}
        </div>
      </article>

      {/* Georef pre-flight strip ------------------------------------ */}
      <button
        type="button"
        className={`georef-strip tone-${georefToneValue}`}
        aria-expanded={georefOpen}
        aria-controls="georef-drawer"
        onClick={handleGeorefToggle}
      >
        <span className={`georef-pill tone-${georefToneValue}`}>
          <calcite-icon icon="globe" scale="s" />
          <span className="georef-pill-label">Georef Pre-Flight</span>
          <strong className="georef-pill-status">{georefStatusText}</strong>
        </span>
        <span className="georef-strip-summary">{georefSummaryText}</span>
        {georefError ? <span className="georef-strip-error">{georefError}</span> : null}
        <span className="georef-strip-action">
          {georefOpen ? "Hide details" : "View details"}
          <calcite-icon icon={georefOpen ? "chevron-up" : "chevron-down"} scale="s" />
        </span>
      </button>

      {georefOpen ? (
        <div
          className="georef-drawer-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setGeorefOpen(false);
          }}
        >
          <aside
            id="georef-drawer"
            className="georef-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Georef pre-flight report"
          >
            <header className="georef-drawer-head">
              <div>
                <span className="panel-kicker">Georeferencing pre-flight</span>
                <h2 className="georef-drawer-title">CRS, units &amp; pairwise overlap</h2>
              </div>
              <div className="georef-drawer-head-right">
                <span className={`georef-pill tone-${georefToneValue}`}>
                  <strong className="georef-pill-status">{georefStatusText}</strong>
                </span>
                <button
                  type="button"
                  className="icon-button"
                  aria-label="Close georef report"
                  onClick={() => setGeorefOpen(false)}
                >
                  <calcite-icon icon="x" scale="s" />
                </button>
              </div>
            </header>

            <div className="georef-drawer-body">
              {georefRunError || georefError ? (
                <div className="inline-alert" role="alert">
                  <calcite-icon icon="exclamation-mark-triangle" scale="s" />
                  <span>{georefError ?? georefRunError}</span>
                </div>
              ) : null}

              {georefLoading && !report ? (
                <div className="georef-drawer-note">
                  <calcite-loader inline scale="s" />
                  <span>Loading georeferencing report…</span>
                </div>
              ) : null}

              {report ? (
                <>
                  <div className="georef-summary-grid">
                    <div className="georef-summary-item">
                      <span>Status</span>
                      <strong className={`tone-${georefToneValue}`}>{GEOREF_STATUS_LABELS[report.status]}</strong>
                    </div>
                    <div className="georef-summary-item">
                      <span>Expected EPSG</span>
                      <strong>{report.expected_epsg ?? "Any"}</strong>
                    </div>
                    <div className="georef-summary-item">
                      <span>Georeferenced</span>
                      <strong>
                        {report.models.filter((model) => model.georeferenced).length}/{report.models.length}
                      </strong>
                    </div>
                    <div className="georef-summary-item">
                      <span>Warnings / fails</span>
                      <strong>
                        {report.counts.warn} / {report.counts.fail}
                      </strong>
                    </div>
                    <div className="georef-summary-item">
                      <span>Pairwise aligned</span>
                      <strong>
                        {report.pairwise.length === 0
                          ? "—"
                          : `${report.pairwise.filter((pair) => pair.aligned).length}/${report.pairwise.length}`}
                      </strong>
                    </div>
                    <div className="georef-summary-item">
                      <span>Tolerances</span>
                      <strong>
                        ±{formatNumber(report.tolerances?.origin_m, 2)} m · scale{" "}
                        {formatNumber(report.tolerances?.scale, 4)} · grid{" "}
                        {formatNumber(report.tolerances?.grid_north_deg, 2)}°
                      </strong>
                    </div>
                  </div>

                  <section className="georef-section" aria-label="Per-model georeferencing facts">
                    <h3 className="georef-section-title">Models ({report.models.length})</h3>
                    <div className="georef-model-list">
                      {report.models.map((model) => (
                        <GeorefModelCard key={model.model_id} model={model} />
                      ))}
                    </div>
                  </section>

                  <section className="georef-section" aria-label="Pairwise alignment">
                    <h3 className="georef-section-title">
                      Pairwise alignment ({report.pairwise.length})
                    </h3>
                    {report.pairwise.length === 0 ? (
                      <p className="georef-empty">
                        Pairwise alignment requires at least two models.
                      </p>
                    ) : (
                      <div className="georef-pair-list">
                        {report.pairwise.map((pair) => (
                          <GeorefPairCard
                            key={`${pair.model_a_id}:${pair.model_b_id}`}
                            pair={pair}
                          />
                        ))}
                      </div>
                    )}
                  </section>

                  {findings.length > 0 ? (
                    <section className="georef-section" aria-label="Georeferencing findings">
                      <h3 className="georef-section-title">Findings ({findings.length})</h3>
                      <ul className="georef-findings">
                        {findings.map((check, index) => (
                          <li
                            className={`georef-finding level-${check.level}`}
                            key={`${check.code}:${index}`}
                          >
                            <span className={`georef-level level-${check.level}`}>
                              {String(check.level).toUpperCase()}
                            </span>
                            <div>
                              <strong>{check.title}</strong>
                              <span>{check.message}</span>
                            </div>
                          </li>
                        ))}
                      </ul>
                    </section>
                  ) : null}
                </>
              ) : !georefLoading ? (
                <div className="georef-empty-state">
                  <calcite-icon icon="globe" scale="l" />
                  <p>
                    {pendingGeoref
                      ? "Georeferencing pre-flight runs automatically once the audit completes."
                      : audit.status === "failed"
                        ? "The audit failed before georeferencing ran."
                        : georefStatus
                          ? "The georeferencing report could not be loaded."
                          : "No georeferencing report for this audit — pre-flight checks run automatically on federated (2+ model) audits."}
                  </p>
                  {georefSummary ? (
                    <div className="georef-summary-grid">
                      <div className="georef-summary-item">
                        <span>Status</span>
                        <strong className={`tone-${georefToneValue}`}>
                          {georefSummary.status
                            ? GEOREF_STATUS_LABELS[georefSummary.status]
                            : georefStatusText}
                        </strong>
                      </div>
                      <div className="georef-summary-item">
                        <span>Expected EPSG</span>
                        <strong>{georefSummary.expected_epsg ?? "Any"}</strong>
                      </div>
                      <div className="georef-summary-item">
                        <span>Georeferenced</span>
                        <strong>
                          {georefSummary.georeferenced_count}/{georefSummary.model_count}
                        </strong>
                      </div>
                      <div className="georef-summary-item">
                        <span>Warnings / fails</span>
                        <strong>
                          {georefSummary.counts.warn} / {georefSummary.counts.fail}
                        </strong>
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </aside>
        </div>
      ) : null}
    </section>
  );
}
