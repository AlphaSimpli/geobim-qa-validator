import { formatPercent, pluralize } from "../lib/format";
import type { AuditRun, IssueStats, IssueStatus } from "../types/api";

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
    </section>
  );
}
