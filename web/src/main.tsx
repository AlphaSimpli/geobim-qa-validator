import "@arcgis/map-components/components/arcgis-scene";
import "@esri/calcite-components/components/calcite-button";
import "@esri/calcite-components/components/calcite-icon";
import "@esri/calcite-components/components/calcite-loader";
import "@esri/calcite-components/main.css";
import "./app.css";

import { StrictMode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import esriConfig from "@arcgis/core/config.js";
import { setAssetPath as setMapAssetPath } from "@arcgis/map-components";
import { setAssetPath as setCalciteAssetPath } from "@esri/calcite-components";
import {
  auditBcfUrl,
  createAudit,
  getAudit,
  issueBcfUrl,
  listAudits,
  listClashSets,
  listIssues,
  runDemoAudit,
  runFederatedDemoAudit,
  updateIssue,
} from "./api/client";
import KpiBar from "./components/KpiBar";
import SceneViewer from "./components/SceneViewer";
import UploadPanel, { type UploadPayload } from "./components/UploadPanel";
import {
  formatDateTime,
  formatDistance,
  formatVec,
  ISSUE_STATUS_LABELS,
  ISSUE_STATUS_ORDER,
  joinClassNames,
  SOURCE_LABELS,
} from "./lib/format";
import { disciplineTintHex } from "./lib/scene";
import type { AuditRun, ClashSet, Discipline, Issue, IssueSource, IssueStatus } from "./types/api";

setMapAssetPath(`${window.location.origin}/arcgis-map-assets`);
setCalciteAssetPath(`${window.location.origin}/calcite-assets`);
esriConfig.assetsPath = "/arcgis-assets";

const SOURCE_FILTERS: Array<{ value: IssueSource | "all"; label: string }> = [
  { value: "all", label: "All" },
  { value: "ids", label: "IDS" },
  { value: "clash", label: "Clash" },
  { value: "georef", label: "Georef" },
];

function DisciplineBadge({
  discipline,
  filename,
}: {
  discipline: Discipline | null;
  filename?: string | null;
}) {
  if (!discipline) return null;
  return (
    <span
      className="discipline-badge"
      style={{ ["--discipline-color" as string]: disciplineTintHex(discipline) }}
      title={filename ?? undefined}
    >
      {discipline}
    </span>
  );
}

function App() {
  const [loading, setLoading] = useState(true);
  const [audits, setAudits] = useState<AuditRun[]>([]);
  const [audit, setAudit] = useState<AuditRun | null>(null);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [clashSets, setClashSets] = useState<ClashSet[]>([]);
  const [selectedClashSetIds, setSelectedClashSetIds] = useState<string[]>([]);
  const [selectedIssueId, setSelectedIssueId] = useState<string | null>(null);
  const [inspectorStatus, setInspectorStatus] = useState<IssueStatus>("unreviewed");
  const [inspectorNote, setInspectorNote] = useState("");
  const [sourceFilter, setSourceFilter] = useState<IssueSource | "all">("all");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newAuditOpen, setNewAuditOpen] = useState(false);
  const submitInFlightRef = useRef(false);

  const refreshAudits = useCallback(async () => {
    const response = await listAudits();
    setAudits(response.items);
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const [auditResponse, sets] = await Promise.all([listAudits(), listClashSets()]);
        if (!active) return;
        setAudits(auditResponse.items);
        setClashSets(sets);
        setSelectedClashSetIds(sets.filter((set) => set.is_default).map((set) => set.id));
        if (auditResponse.items[0]) {
          const current = await getAudit(auditResponse.items[0].id);
          if (active) setAudit(current);
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const activeAuditId = audit?.id ?? null;
  const activeAuditStatus = audit?.status ?? null;

  useEffect(() => {
    if (!activeAuditId) {
      setIssues([]);
      return;
    }
    let active = true;
    listIssues(activeAuditId)
      .then((response) => {
        if (active) setIssues(response.items);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      active = false;
    };
  }, [activeAuditId, activeAuditStatus]);

  useEffect(() => {
    if (!activeAuditId || !["queued", "running"].includes(activeAuditStatus ?? "")) return;
    let active = true;
    const poll = async () => {
      try {
        const current = await getAudit(activeAuditId);
        if (!active) return;
        setAudit(current);
        if (current.status === "succeeded") {
          await refreshAudits();
          const response = await listIssues(current.id);
          if (active) setIssues(response.items);
        } else if (current.status === "failed") {
          setError(current.error_message ?? "Audit failed.");
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      }
    };
    const timer = window.setInterval(() => void poll(), 2000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [activeAuditId, activeAuditStatus, refreshAudits]);

  useEffect(() => {
    if (selectedIssueId) {
      const selected = issues.find((issue) => issue.id === selectedIssueId);
      if (selected) {
        setInspectorStatus(selected.status);
        setInspectorNote("");
      }
    }
  }, [selectedIssueId, issues]);

  useEffect(() => {
    if (!newAuditOpen) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setNewAuditOpen(false);
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [newAuditOpen]);

  const chooseAudit = async (auditId: string) => {
    setSelectedIssueId(null);
    setSourceFilter("all");
    try {
      setAudit(await getAudit(auditId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const handleUpload = async (payload: UploadPayload) => {
    if (submitInFlightRef.current) return false;
    submitInFlightRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const created = await createAudit({
        files: payload.files,
        idsFile: payload.idsFile,
        expectedEpsg: payload.expectedEpsg,
        name: payload.name,
        clashSetIds: payload.clashSetIds,
      });
      await refreshAudits();
      setAudit(created);
      setSelectedIssueId(null);
      setSourceFilter("all");
      setNewAuditOpen(false);
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      return false;
    } finally {
      submitInFlightRef.current = false;
      setBusy(false);
    }
  };

  const startAudit = async (runner: () => Promise<AuditRun>) => {
    if (submitInFlightRef.current) return;
    submitInFlightRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const created = await runner();
      await refreshAudits();
      setAudit(created);
      setSelectedIssueId(null);
      setSourceFilter("all");
      setNewAuditOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      submitInFlightRef.current = false;
      setBusy(false);
    }
  };

  const handleDemo = () => startAudit(runDemoAudit);
  const handleFederatedDemo = () => startAudit(runFederatedDemoAudit);

  const toggleClashSet = (id: string) => {
    setSelectedClashSetIds((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  };

  const selectedIssue = useMemo(
    () => issues.find((issue) => issue.id === selectedIssueId) ?? null,
    [issues, selectedIssueId],
  );

  const sourceCounts = useMemo(() => {
    const counts: Record<IssueSource | "all", number> = {
      all: issues.length,
      ids: 0,
      clash: 0,
      georef: 0,
    };
    for (const issue of issues) {
      if (issue.source_type === "ids" || issue.source_type === "clash" || issue.source_type === "georef") {
        counts[issue.source_type] += 1;
      }
    }
    return counts;
  }, [issues]);

  const filteredIssues = useMemo(
    () =>
      sourceFilter === "all"
        ? issues
        : issues.filter((issue) => issue.source_type === sourceFilter),
    [issues, sourceFilter],
  );

  const saveIssue = async () => {
    if (!selectedIssue) return;
    try {
      const updated = await updateIssue(selectedIssue.id, {
        status: inspectorStatus,
        note: inspectorNote || undefined,
      });
      setIssues((current) => current.map((issue) => (issue.id === updated.id ? updated : issue)));
      setInspectorStatus(updated.status);
      setInspectorNote("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const uploadPanelProps = {
    clashSets,
    selectedClashSetIds,
    onToggleClashSet: toggleClashSet,
    onUpload: handleUpload,
    onDemo: handleDemo,
    onFederatedDemo: handleFederatedDemo,
    onOpenClashSets: () => undefined,
    busy,
    error,
    onDismissError: () => setError(null),
    maxUploadMb: 100,
  };

  if (loading) {
    return (
      <main className="app-shell calcite-mode-dark">
        <p className="app-loading">Loading audits…</p>
      </main>
    );
  }

  if (!audit) {
    return (
      <main className="app-shell calcite-mode-dark">
        <div className="empty-state">
          <header className="empty-state-head">
            <span className="panel-kicker">GeoBIM QA Validator · v0.2</span>
            <h1>Federated IFC coordination pre-flight</h1>
            <p>
              IDS compliance, clash detection and georeferencing checks for one or more IFC models.
            </p>
          </header>
          {error ? (
            <div className="app-alert" role="alert">
              <calcite-icon icon="exclamation-mark-triangle" scale="s" />
              <span>{error}</span>
            </div>
          ) : null}
          <UploadPanel {...uploadPanelProps} />
        </div>
      </main>
    );
  }

  return (
    <main className="app-shell calcite-mode-dark">
      <header className="app-toolbar">
        <label htmlFor="audit-select" className="toolbar-label">
          Audit
        </label>
        <select
          id="audit-select"
          className="toolbar-select"
          value={audit.id}
          onChange={(event) => void chooseAudit(event.target.value)}
        >
          {audits.map((item) => (
            <option value={item.id} key={item.id}>
              {item.name}
            </option>
          ))}
        </select>
        <span className="toolbar-meta">
          {audit.status === "succeeded"
            ? `Completed ${formatDateTime(audit.completed_at)}`
            : audit.status === "failed"
              ? "Failed"
              : `${audit.stage || audit.status} · ${audit.progress}%`}
        </span>
        <div className="toolbar-actions">
          <button type="button" className="demo-button" onClick={() => void handleDemo()} disabled={busy}>
            <calcite-icon icon="play" scale="s" />
            Run Demo Audit
          </button>
          <button
            type="button"
            className="demo-button demo-button-primary"
            onClick={() => void handleFederatedDemo()}
            disabled={busy}
          >
            <calcite-icon icon="layers" scale="s" />
            Run Federated Demo
          </button>
          <button
            type="button"
            className="new-audit-button"
            onClick={() => setNewAuditOpen(true)}
            disabled={busy}
          >
            New Audit
          </button>
        </div>
      </header>
      {error ? (
        <div className="app-alert" role="alert">
          <calcite-icon icon="exclamation-mark-triangle" scale="s" />
          <span>{error}</span>
          <button
            type="button"
            className="icon-button"
            aria-label="Dismiss error"
            onClick={() => setError(null)}
          >
            <calcite-icon icon="x" scale="s" />
          </button>
        </div>
      ) : null}
      <KpiBar audit={audit} stats={audit.stats} />
      <section className="app-content audit-grid">
        <SceneViewer
          audit={audit}
          issues={issues}
          selectedIssueId={selectedIssueId}
          onSelectIssue={setSelectedIssueId}
        />
        <div className="issue-column">
          <div className="issue-toolbar">
            <div className="source-pills" role="group" aria-label="Filter issues by source">
              {SOURCE_FILTERS.map(({ value, label }) => (
                <button
                  key={value}
                  type="button"
                  className={joinClassNames("source-pill", sourceFilter === value && "is-active")}
                  aria-pressed={sourceFilter === value}
                  onClick={() => setSourceFilter(value)}
                >
                  {label}
                  <span className="source-pill-count">{sourceCounts[value]}</span>
                </button>
              ))}
            </div>
            <span className="issue-toolbar-count">{filteredIssues.length} shown</span>
          </div>
          <div className="issue-table-wrap">
            <table className="issue-table">
              <thead>
                <tr>
                  <th>Issue</th>
                  <th>Severity</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {filteredIssues.map((issue) => (
                  <tr
                    key={issue.id}
                    className={joinClassNames(issue.id === selectedIssueId && "is-selected")}
                    tabIndex={0}
                    aria-selected={issue.id === selectedIssueId}
                    onClick={() => setSelectedIssueId(issue.id)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        setSelectedIssueId(issue.id);
                      }
                    }}
                  >
                    <td>
                      <div className="issue-title-cell">
                        <span className={`source-tag source-${issue.source_type}`}>
                          {SOURCE_LABELS[issue.source_type] ?? issue.source_type}
                        </span>
                        <span className="issue-title-text">{issue.title}</span>
                      </div>
                      {issue.model_a_discipline || issue.model_b_discipline ? (
                        <div className="issue-subline">
                          <DisciplineBadge
                            discipline={issue.model_a_discipline}
                            filename={issue.model_a_name}
                          />
                          {issue.model_b_discipline ? (
                            <>
                              <span className="discipline-arrow" aria-hidden="true">
                                ↔
                              </span>
                              <DisciplineBadge
                                discipline={issue.model_b_discipline}
                                filename={issue.model_b_name}
                              />
                            </>
                          ) : null}
                        </div>
                      ) : null}
                    </td>
                    <td>
                      <span className={`severity-badge sev-${issue.severity}`}>{issue.severity}</span>
                    </td>
                    <td>
                      <span className={`status-tag status-${issue.status}`}>
                        {ISSUE_STATUS_LABELS[issue.status]}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {filteredIssues.length === 0 ? (
              <p className="issue-empty">
                {issues.length === 0
                  ? audit.status === "succeeded"
                    ? "No issues recorded for this audit."
                    : "Issues will appear once the audit completes."
                  : "No issues match this source filter."}
              </p>
            ) : null}
          </div>
          {selectedIssue ? (
            <aside className="issue-inspector" aria-label="Issue inspector">
              <header className="inspector-head">
                <span className={`source-tag source-${selectedIssue.source_type}`}>
                  {SOURCE_LABELS[selectedIssue.source_type] ?? selectedIssue.source_type}
                </span>
                <h3 className="inspector-title">{selectedIssue.title}</h3>
                <button
                  type="button"
                  className="icon-button"
                  aria-label="Close issue inspector"
                  onClick={() => setSelectedIssueId(null)}
                >
                  <calcite-icon icon="x" scale="s" />
                </button>
              </header>
              {selectedIssue.model_a_discipline || selectedIssue.model_b_discipline ? (
                <div className="discipline-pair" aria-label="Models involved">
                  <DisciplineBadge
                    discipline={selectedIssue.model_a_discipline}
                    filename={selectedIssue.model_a_name}
                  />
                  {selectedIssue.model_a_name ? (
                    <span className="discipline-file" title={selectedIssue.model_a_name}>
                      {selectedIssue.model_a_name}
                    </span>
                  ) : null}
                  {selectedIssue.model_b_discipline ? (
                    <>
                      <span className="discipline-arrow" aria-hidden="true">
                        ↔
                      </span>
                      <DisciplineBadge
                        discipline={selectedIssue.model_b_discipline}
                        filename={selectedIssue.model_b_name}
                      />
                      {selectedIssue.model_b_name ? (
                        <span className="discipline-file" title={selectedIssue.model_b_name}>
                          {selectedIssue.model_b_name}
                        </span>
                      ) : null}
                    </>
                  ) : null}
                </div>
              ) : null}
              {selectedIssue.description ? (
                <p className="inspector-desc">{selectedIssue.description}</p>
              ) : null}
              <dl className="inspector-facts">
                {selectedIssue.specification ? (
                  <div>
                    <dt>Specification</dt>
                    <dd>{selectedIssue.specification}</dd>
                  </div>
                ) : null}
                {selectedIssue.requirement ? (
                  <div>
                    <dt>Requirement</dt>
                    <dd>{selectedIssue.requirement}</dd>
                  </div>
                ) : null}
                {selectedIssue.element_name || selectedIssue.ifc_global_id ? (
                  <div>
                    <dt>Element</dt>
                    <dd>
                      {selectedIssue.element_name ?? "—"}
                      {selectedIssue.ifc_global_id ? (
                        <code>{selectedIssue.ifc_global_id}</code>
                      ) : null}
                    </dd>
                  </div>
                ) : null}
                {selectedIssue.related_element_name || selectedIssue.related_global_id ? (
                  <div>
                    <dt>Related</dt>
                    <dd>
                      {selectedIssue.related_element_name ?? "—"}
                      {selectedIssue.related_global_id ? (
                        <code>{selectedIssue.related_global_id}</code>
                      ) : null}
                    </dd>
                  </div>
                ) : null}
                {selectedIssue.location ? (
                  <div>
                    <dt>Location</dt>
                    <dd>{formatVec(selectedIssue.location)}</dd>
                  </div>
                ) : null}
                {selectedIssue.distance != null ? (
                  <div>
                    <dt>Distance</dt>
                    <dd>{formatDistance(selectedIssue.distance)}</dd>
                  </div>
                ) : null}
                {selectedIssue.assignee ? (
                  <div>
                    <dt>Assignee</dt>
                    <dd>{selectedIssue.assignee}</dd>
                  </div>
                ) : null}
              </dl>
              <div className="inspector-controls">
                <label htmlFor="issue-status">Status</label>
                <select
                  id="issue-status"
                  value={inspectorStatus}
                  onChange={(event) => setInspectorStatus(event.target.value as IssueStatus)}
                >
                  {ISSUE_STATUS_ORDER.map((status) => (
                    <option key={status} value={status}>
                      {ISSUE_STATUS_LABELS[status]}
                    </option>
                  ))}
                </select>
                <label htmlFor="issue-note">Note</label>
                <textarea
                  id="issue-note"
                  value={inspectorNote}
                  placeholder="Optional review note…"
                  onChange={(event) => setInspectorNote(event.target.value)}
                />
                <div className="inspector-actions">
                  <button
                    type="button"
                    className="demo-button demo-button-primary"
                    onClick={() => void saveIssue()}
                  >
                    Save issue
                  </button>
                  <a className="link-button" href={issueBcfUrl(selectedIssue.id)} download>
                    Issue BCF
                  </a>
                  <a className="link-button" href={auditBcfUrl(audit.id)} download>
                    Audit BCF
                  </a>
                </div>
              </div>
            </aside>
          ) : null}
        </div>
      </section>
      {newAuditOpen ? (
        <div
          className="new-audit-overlay"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setNewAuditOpen(false);
          }}
        >
          <div className="new-audit-dialog" role="dialog" aria-modal="true" aria-label="New audit">
            <button
              type="button"
              className="new-audit-close"
              onClick={() => setNewAuditOpen(false)}
              aria-label="Close"
            >
              ×
            </button>
            <UploadPanel {...uploadPanelProps} />
          </div>
        </div>
      ) : null}
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
