import "@arcgis/map-components/components/arcgis-scene";
import "@esri/calcite-components/components/calcite-icon";
import "@esri/calcite-components/components/calcite-loader";

import { StrictMode, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import esriConfig from "@arcgis/core/config.js";
import { setAssetPath as setMapAssetPath } from "@arcgis/map-components";
import { getAudit, listAudits, listIssues } from "./api/client";
import KpiBar from "./components/KpiBar";
import SceneViewer from "./components/SceneViewer";
import type { AuditRun, Issue } from "./types/api";

setMapAssetPath(`${window.location.origin}/arcgis-map-assets`);
esriConfig.assetsPath = "/arcgis-assets";

function App() {
  const [audits, setAudits] = useState<AuditRun[]>([]);
  const [audit, setAudit] = useState<AuditRun | null>(null);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [selectedIssueId, setSelectedIssueId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    listAudits()
      .then(async (response) => {
        if (!active) return;
        setAudits(response.items);
        if (response.items[0]) setAudit(await getAudit(response.items[0].id));
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!audit) return;
    let active = true;
    listIssues(audit.id)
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

  const selected = useMemo(
    () => issues.find((issue) => issue.id === selectedIssueId) ?? null,
    [issues, selectedIssueId],
  );

  const chooseAudit = async (auditId: string) => {
    setSelectedIssueId(null);
    setAudit(await getAudit(auditId));
  };

  if (!audit) {
    return <main>{error ? <p role="alert">{error}</p> : <p>Loading audits…</p>}</main>;
  }

  return (
    <main>
      <header>
        <label htmlFor="audit-select">Audit</label>
        <select id="audit-select" value={audit.id} onChange={(event) => void chooseAudit(event.target.value)}>
          {audits.map((item) => (
            <option value={item.id} key={item.id}>
              {item.name}
            </option>
          ))}
        </select>
      </header>
      <KpiBar audit={audit} stats={audit.stats} />
      {error ? <p role="alert">{error}</p> : null}
      <section style={{ display: "grid", gridTemplateColumns: "minmax(0, 2fr) minmax(280px, 1fr)", height: "70vh" }}>
        <SceneViewer
          audit={audit}
          issues={issues}
          selectedIssueId={selectedIssueId}
          onSelectIssue={setSelectedIssueId}
        />
        <table>
          <thead>
            <tr>
              <th>Issue</th>
              <th>Severity</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {issues.map((issue) => (
              <tr
                key={issue.id}
                style={issue.id === selectedIssueId ? { background: "#334155" } : undefined}
                onClick={() => setSelectedIssueId(issue.id)}
              >
                <td>{issue.title}</td>
                <td>{issue.severity}</td>
                <td>{issue.status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      {selected ? <p>Selected: {selected.title}</p> : null}
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
