import "@arcgis/map-components/components/arcgis-scene";
import "@esri/calcite-components/components/calcite-button";
import "@esri/calcite-components/components/calcite-icon";
import "@esri/calcite-components/components/calcite-loader";
import "@esri/calcite-components/main.css";
import "./app.css";

import { StrictMode, useCallback, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import esriConfig from "@arcgis/core/config.js";
import { setAssetPath as setMapAssetPath } from "@arcgis/map-components";
import { setAssetPath as setCalciteAssetPath } from "@esri/calcite-components";
import {
  auditBcfUrl,
  createAudit,
  getAudit,
  listAudits,
  listClashSets,
  listIssues,
  runDemoAudit,
  updateIssue,
} from "./api/client";
import KpiBar from "./components/KpiBar";
import SceneViewer from "./components/SceneViewer";
import UploadPanel, { type UploadPayload } from "./components/UploadPanel";
import type { AuditRun, ClashSet, Issue, IssueStatus } from "./types/api";

setMapAssetPath(`${window.location.origin}/arcgis-map-assets`);
setCalciteAssetPath(`${window.location.origin}/calcite-assets`);
esriConfig.assetsPath = "/arcgis-assets";

const STATUS_OPTIONS: Array<{ label: string; value: IssueStatus }> = [
  { label: "OPEN", value: "unreviewed" },
  { label: "REVIEWED", value: "in_review" },
  { label: "RESOLVED", value: "resolved" },
  { label: "EXCEPTION", value: "exception" },
];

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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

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

  useEffect(() => {
    const auditId = audit?.id;
    if (!auditId) {
      setIssues([]);
      return;
    }
    let active = true;
    listIssues(auditId)
      .then((response) => {
        if (active) setIssues(response.items);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      active = false;
    };
  }, [audit]);

  useEffect(() => {
    const auditId = audit?.id;
    const auditStatus = audit?.status;
    if (!auditId || !["queued", "running"].includes(auditStatus ?? "")) return;
    let active = true;
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          const current = await getAudit(auditId);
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
      })();
    }, 2000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [audit, refreshAudits]);

  useEffect(() => {
    if (selectedIssueId) {
      const selected = issues.find((issue) => issue.id === selectedIssueId);
      if (selected) {
        setInspectorStatus(selected.status);
        setInspectorNote("");
      }
    }
  }, [selectedIssueId, issues]);

  const chooseAudit = async (auditId: string) => {
    setSelectedIssueId(null);
    setAudit(await getAudit(auditId));
  };

  const handleUpload = async (payload: UploadPayload) => {
    setBusy(true);
    setError(null);
    try {
      const created = await createAudit({
        file: payload.file,
        idsFile: payload.idsFile,
        name: payload.name,
        clashSetIds: payload.clashSetIds,
      });
      await refreshAudits();
      setAudit(created);
      setSelectedIssueId(null);
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleDemo = async () => {
    setBusy(true);
    setError(null);
    try {
      const created = await runDemoAudit();
      await refreshAudits();
      setAudit(created);
      setSelectedIssueId(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  const toggleClashSet = (id: string) => {
    setSelectedClashSetIds((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  };

  const selectedIssue = useMemo(
    () => issues.find((issue) => issue.id === selectedIssueId) ?? null,
    [issues, selectedIssueId],
  );

  const saveIssue = async () => {
    if (!selectedIssue) return;
    try {
      const updated = await updateIssue(selectedIssue.id, {
        status: inspectorStatus,
        note: inspectorNote || undefined,
      });
      setIssues((current) => current.map((issue) => (issue.id === updated.id ? updated : issue)));
      setInspectorNote("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  if (loading) {
    return <main className="app-shell calcite-mode-dark"><p>Loading audits…</p></main>;
  }

  if (!audit) {
    return (
      <main className="app-shell calcite-mode-dark">
        <div className="empty-state">
        <h1>GeoBIM QA Validator</h1>
        {error ? <p role="alert">{error}</p> : null}
        <section aria-label="No audits">
          <calcite-icon icon="cube" scale="l" />
          <h2>No audits yet</h2>
          <p>Run the demo or upload an IFC model to begin.</p>
        </section>
        <button type="button" onClick={() => void handleDemo()} disabled={busy}>
          Run Demo Audit
        </button>
        <UploadPanel
          clashSets={clashSets}
          selectedClashSetIds={selectedClashSetIds}
          onToggleClashSet={toggleClashSet}
          onUpload={handleUpload}
          onOpenClashSets={() => undefined}
          busy={busy}
          error={error}
          onDismissError={() => setError(null)}
          maxUploadMb={100}
        />
        </div>
      </main>
    );
  }

  return (
    <main className="app-shell calcite-mode-dark">
      <header className="app-toolbar">
        <label htmlFor="audit-select">Audit</label>
        <select id="audit-select" value={audit.id} onChange={(event) => void chooseAudit(event.target.value)}>
          {audits.map((item) => (
            <option value={item.id} key={item.id}>{item.name}</option>
          ))}
        </select>
        <button type="button" onClick={() => void handleDemo()} disabled={busy}>Run Demo Audit</button>
      </header>
      {error ? <p role="alert">{error}</p> : null}
      <UploadPanel
        clashSets={clashSets}
        selectedClashSetIds={selectedClashSetIds}
        onToggleClashSet={toggleClashSet}
        onUpload={handleUpload}
        onOpenClashSets={() => undefined}
        busy={busy}
        error={error}
        onDismissError={() => setError(null)}
        maxUploadMb={100}
      />
      <KpiBar audit={audit} stats={audit.stats} />
      <section className="app-content audit-grid">
        <SceneViewer audit={audit} issues={issues} selectedIssueId={selectedIssueId} onSelectIssue={setSelectedIssueId} />
        <div className="issue-column">
          <table>
            <thead><tr><th>Issue</th><th>Severity</th><th>Status</th></tr></thead>
            <tbody>
              {issues.map((issue) => (
                <tr
                  key={issue.id}
                  style={issue.id === selectedIssueId ? { background: "#334155" } : undefined}
                  onClick={() => setSelectedIssueId(issue.id)}
                >
                  <td>{issue.title}</td><td>{issue.severity}</td><td>{issue.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {selectedIssue ? (
            <aside aria-label="Issue inspector">
              <h3>{selectedIssue.title}</h3>
              <label htmlFor="issue-status">Status</label>
              <select id="issue-status" value={inspectorStatus} onChange={(event) => setInspectorStatus(event.target.value as IssueStatus)}>
                {STATUS_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
              <label htmlFor="issue-note">Note</label>
              <textarea id="issue-note" value={inspectorNote} onChange={(event) => setInspectorNote(event.target.value)} />
              <button type="button" onClick={() => void saveIssue()}>Save issue</button>
              <a href={auditBcfUrl(audit.id)} download>Download audit BCF</a>
            </aside>
          ) : null}
        </div>
      </section>
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
