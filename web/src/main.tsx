import "@arcgis/map-components/components/arcgis-scene";
import "@esri/calcite-components/components/calcite-button";
import "@esri/calcite-components/components/calcite-icon";
import "@esri/calcite-components/components/calcite-loader";
import "@esri/calcite-components/main.css";
import "./app.css";

import {
  StrictMode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { createRoot } from "react-dom/client";
import esriConfig from "@arcgis/core/config.js";
import { setAssetPath as setMapAssetPath } from "@arcgis/map-components";
import { setAssetPath as setCalciteAssetPath } from "@esri/calcite-components";
import {
  auditBcfUrl,
  createAudit,
  deleteAudit,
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
  formatDistance,
  formatVec,
  DISCIPLINE_ORDER,
  ISSUE_STATUS_LABELS,
  ISSUE_STATUS_ORDER,
  joinClassNames,
  SOURCE_LABELS,
} from "./lib/format";
import { disciplineTintHex } from "./lib/scene";
import type {
  AuditRun,
  ClashSet,
  Discipline,
  Issue,
  IssueSource,
  IssueStatus,
} from "./types/api";

setMapAssetPath(`${window.location.origin}/arcgis-map-assets`);
setCalciteAssetPath(`${window.location.origin}/calcite-assets/`);
esriConfig.assetsPath = "/arcgis-assets";

const SOURCE_FILTERS: Array<{ value: IssueSource | "all"; label: string }> = [
  { value: "all", label: "All" },
  { value: "ids", label: "IDS" },
  { value: "clash", label: "Clash" },
  { value: "georef", label: "Georef" },
];

const ISSUE_PAGE_SIZE = 100;
const ISSUE_PANE_WIDTH_STORAGE_KEY = "geobim-qa-issue-pane-width";
const DEFAULT_ISSUE_PANE_WIDTH = 460;
const MIN_ISSUE_PANE_WIDTH = 340;
const MIN_SCENE_PANE_WIDTH = 360;
const SPLITTER_WIDTH = 6;

function getStoredIssuePaneWidth(): number {
  try {
    const savedWidth = window.localStorage.getItem(ISSUE_PANE_WIDTH_STORAGE_KEY);
    const parsedWidth = savedWidth ? Number(savedWidth) : NaN;
    return Number.isFinite(parsedWidth) && parsedWidth > 0
      ? parsedWidth
      : DEFAULT_ISSUE_PANE_WIDTH;
  } catch {
    return DEFAULT_ISSUE_PANE_WIDTH;
  }
}

function saveIssuePaneWidth(width: number): void {
  try {
    window.localStorage.setItem(ISSUE_PANE_WIDTH_STORAGE_KEY, String(Math.round(width)));
  } catch {
    // The layout remains usable when browser storage is unavailable.
  }
}

function issuePaneBounds(containerWidth: number): { min: number; max: number } {
  const max = Math.min(
    containerWidth * 0.6,
    containerWidth - MIN_SCENE_PANE_WIDTH - SPLITTER_WIDTH,
  );
  return { min: MIN_ISSUE_PANE_WIDTH, max: Math.max(MIN_ISSUE_PANE_WIDTH, max) };
}

function clampIssuePaneWidth(width: number, containerWidth: number): number {
  const bounds = issuePaneBounds(containerWidth);
  return Math.round(Math.min(bounds.max, Math.max(bounds.min, width)));
}

function auditOptionLabel(item: AuditRun): string {
  const modelCount = Math.max(item.models?.length ?? 0, 1);
  const schema =
    [...new Set((item.models ?? []).map((model) => model.ifc_schema).filter(Boolean))].join(" + ") ||
    item.summary.ifc_schema ||
    "IFC";
  const date = new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(item.created_at));
  return `${item.name} · ${modelCount} ${modelCount === 1 ? "model" : "models"} · ${date} · ${schema}`;
}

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
  const [issueTotal, setIssueTotal] = useState(0);
  const [issueOffset, setIssueOffset] = useState(0);
  const [issueLoading, setIssueLoading] = useState(false);
  const [clashSets, setClashSets] = useState<ClashSet[]>([]);
  const [selectedClashSetIds, setSelectedClashSetIds] = useState<string[]>([]);
  const [selectedIssueId, setSelectedIssueId] = useState<string | null>(null);
  const [inspectorStatus, setInspectorStatus] = useState<IssueStatus>("unreviewed");
  const [inspectorNote, setInspectorNote] = useState("");
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null);
  const [sourceFilter, setSourceFilter] = useState<IssueSource | "all">("all");
  const [disciplineFilter, setDisciplineFilter] = useState<Discipline | "all">("all");
  const [statusFilter, setStatusFilter] = useState<IssueStatus | "all">("all");
  const [severityFilter, setSeverityFilter] = useState<number | "all">("all");
  const [searchInput, setSearchInput] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const [auditSearch, setAuditSearch] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newAuditOpen, setNewAuditOpen] = useState(false);
  const [activeHeaderMenu, setActiveHeaderMenu] = useState<"export" | "samples" | null>(null);
  const [issuePaneWidth, setIssuePaneWidth] = useState(getStoredIssuePaneWidth);
  const [splitterDragging, setSplitterDragging] = useState(false);
  const submitInFlightRef = useRef(false);
  const loadMoreControllerRef = useRef<AbortController | null>(null);
  const exportMenuRef = useRef<HTMLDivElement | null>(null);
  const samplesMenuRef = useRef<HTMLDivElement | null>(null);
  const exportTriggerRef = useRef<HTMLButtonElement | null>(null);
  const samplesTriggerRef = useRef<HTMLButtonElement | null>(null);
  const auditGridRef = useRef<HTMLElement | null>(null);
  const splitterRef = useRef<HTMLDivElement | null>(null);
  const splitterDragRef = useRef<{
    pointerId: number;
    clientX: number;
    issuePaneWidth: number;
  } | null>(null);
  const issuePaneWidthRef = useRef(issuePaneWidth);
  const preferredIssuePaneWidthRef = useRef(issuePaneWidth);
  issuePaneWidthRef.current = issuePaneWidth;
  const hasAudit = audit !== null;

  useEffect(() => {
    if (!activeHeaderMenu) return;
    const menuRef = activeHeaderMenu === "export" ? exportMenuRef : samplesMenuRef;
    const triggerRef = activeHeaderMenu === "export" ? exportTriggerRef : samplesTriggerRef;
    const closeOnOutsidePointer = (event: PointerEvent) => {
      const menu = menuRef.current;
      if (menu && event.composedPath().includes(menu)) return;
      setActiveHeaderMenu(null);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      setActiveHeaderMenu(null);
      triggerRef.current?.focus();
    };
    document.addEventListener("pointerdown", closeOnOutsidePointer, { capture: true });
    document.addEventListener("keydown", closeOnEscape, { capture: true });
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsidePointer, true);
      document.removeEventListener("keydown", closeOnEscape, true);
    };
  }, [activeHeaderMenu]);

  useEffect(() => {
    const grid = auditGridRef.current;
    if (!grid) return;
    let frame = 0;
    const reclamp = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(() => {
        setIssuePaneWidth(
          clampIssuePaneWidth(preferredIssuePaneWidthRef.current, grid.clientWidth),
        );
      });
    };
    const observer = new ResizeObserver(reclamp);
    observer.observe(grid);
    window.addEventListener("resize", reclamp);
    reclamp();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", reclamp);
      window.cancelAnimationFrame(frame);
    };
  }, [hasAudit]);

  useEffect(() => {
    if (!splitterDragging) return;
    const drag = splitterDragRef.current;
    if (!drag) return;
    const handlePointerMove = (event: PointerEvent) => {
      if (event.pointerId !== drag.pointerId) return;
      event.preventDefault();
      const width = auditGridRef.current?.clientWidth ?? window.innerWidth;
      setIssuePaneWidth(
        clampIssuePaneWidth(
          drag.issuePaneWidth + drag.clientX - event.clientX,
          width,
        ),
      );
    };
    const finishDrag = (event: PointerEvent) => {
      if (event.pointerId !== drag.pointerId) return;
      preferredIssuePaneWidthRef.current = issuePaneWidthRef.current;
      saveIssuePaneWidth(issuePaneWidthRef.current);
      splitterDragRef.current = null;
      setSplitterDragging(false);
    };
    window.addEventListener("pointermove", handlePointerMove);
    window.addEventListener("pointerup", finishDrag);
    window.addEventListener("pointercancel", finishDrag);
    return () => {
      window.removeEventListener("pointermove", handlePointerMove);
      window.removeEventListener("pointerup", finishDrag);
      window.removeEventListener("pointercancel", finishDrag);
    };
  }, [splitterDragging]);

  const handleSplitterPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const width = auditGridRef.current?.clientWidth ?? window.innerWidth;
    splitterDragRef.current = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      issuePaneWidth: clampIssuePaneWidth(issuePaneWidth, width),
    };
    event.preventDefault();
    splitterRef.current?.focus();
    setSplitterDragging(true);
  };

  const handleSplitterKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const delta = event.shiftKey ? 48 : 24;
    const direction = event.key === "ArrowLeft" ? 1 : -1;
    const width = auditGridRef.current?.clientWidth ?? window.innerWidth;
    const nextWidth = clampIssuePaneWidth(issuePaneWidth + direction * delta, width);
    preferredIssuePaneWidthRef.current = nextWidth;
    issuePaneWidthRef.current = nextWidth;
    setIssuePaneWidth(nextWidth);
    saveIssuePaneWidth(nextWidth);
  };

  const resetIssuePaneWidth = () => {
    const width = auditGridRef.current?.clientWidth ?? window.innerWidth;
    const resetWidth = clampIssuePaneWidth(DEFAULT_ISSUE_PANE_WIDTH, width);
    preferredIssuePaneWidthRef.current = DEFAULT_ISSUE_PANE_WIDTH;
    setIssuePaneWidth(resetWidth);
    saveIssuePaneWidth(DEFAULT_ISSUE_PANE_WIDTH);
  };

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
    const timer = window.setTimeout(() => setSearchTerm(searchInput.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!activeAuditId) {
      setIssues([]);
      setIssueTotal(0);
      setIssueOffset(0);
      return;
    }
    let active = true;
    const controller = new AbortController();
    loadMoreControllerRef.current?.abort();
    setIssueLoading(true);
    const query = {
      source_type: sourceFilter === "all" ? undefined : sourceFilter,
      discipline: disciplineFilter === "all" ? undefined : [disciplineFilter],
      status: statusFilter === "all" ? undefined : [statusFilter],
      severity: severityFilter === "all" ? undefined : [severityFilter],
      search: searchTerm,
      limit: ISSUE_PAGE_SIZE,
      offset: 0,
    };
    setSelectedIssueId(null);
    listIssues(activeAuditId, query, controller.signal)
      .then((response) => {
        if (!active) return;
        setIssues(response.items);
        setIssueTotal(response.total);
        setIssueOffset(response.items.length);
        setAudit((current) =>
          current?.id === activeAuditId ? { ...current, stats: response.stats } : current,
        );
      })
      .catch((reason: unknown) => {
        if (active && !(reason instanceof DOMException && reason.name === "AbortError")) {
          setError(reason instanceof Error ? reason.message : String(reason));
        }
      })
      .finally(() => {
        if (active) setIssueLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [
    activeAuditId,
    activeAuditStatus,
    disciplineFilter,
    searchTerm,
    severityFilter,
    sourceFilter,
    statusFilter,
  ]);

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
    setDisciplineFilter("all");
    setStatusFilter("all");
    setSeverityFilter("all");
    setSearchInput("");
    setAuditSearch("");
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
      setDisciplineFilter("all");
      setStatusFilter("all");
      setSeverityFilter("all");
      setSearchInput("");
      setAuditSearch("");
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
      setDisciplineFilter("all");
      setStatusFilter("all");
      setSeverityFilter("all");
      setSearchInput("");
      setAuditSearch("");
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
  const markerIssues = useMemo(() => {
    const page = issues.slice(0, ISSUE_PAGE_SIZE);
    if (selectedIssueId && !page.some((issue) => issue.id === selectedIssueId)) {
      const selected = issues.find((issue) => issue.id === selectedIssueId);
      if (selected) page.push(selected);
    }
    return page;
  }, [issues, selectedIssueId]);

  const sourceCounts = {
    all: audit?.stats.total_issues ?? 0,
    ids: audit?.stats.ids_issues ?? audit?.stats.by_source.ids ?? 0,
    clash: audit?.stats.clash_issues ?? audit?.stats.by_source.clash ?? 0,
    georef: audit?.stats.georef_issues ?? audit?.stats.by_source.georef ?? 0,
  };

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
      setSaveFeedback("Changes saved");
      if (audit) setAudit(await getAudit(audit.id));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const queryForIssues = () => ({
    source_type: sourceFilter === "all" ? undefined : sourceFilter,
    discipline: disciplineFilter === "all" ? undefined : [disciplineFilter],
    status: statusFilter === "all" ? undefined : [statusFilter],
    severity: severityFilter === "all" ? undefined : [severityFilter],
    search: searchTerm,
    limit: ISSUE_PAGE_SIZE,
    offset: issueOffset,
  });

  const loadMoreIssues = async () => {
    if (!audit || issueLoading || issueOffset >= issueTotal) return;
    const requestedAuditId = audit.id;
    const requestedOffset = issueOffset;
    const controller = new AbortController();
    loadMoreControllerRef.current?.abort();
    loadMoreControllerRef.current = controller;
    setIssueLoading(true);
    try {
      const response = await listIssues(requestedAuditId, queryForIssues(), controller.signal);
      if (controller.signal.aborted || audit?.id !== requestedAuditId) return;
      setIssues((current) => [...current, ...response.items]);
      setIssueTotal(response.total);
      setIssueOffset(requestedOffset + response.items.length);
      setAudit((current) =>
        current?.id === requestedAuditId ? { ...current, stats: response.stats } : current,
      );
    } catch (reason) {
      if (!(reason instanceof DOMException && reason.name === "AbortError")) {
        setError(reason instanceof Error ? reason.message : String(reason));
      }
    } finally {
      if (!controller.signal.aborted) setIssueLoading(false);
    }
  };

  const deleteCurrentAudit = async () => {
    if (!audit || busy || ["queued", "running"].includes(audit.status)) return;
    if (!window.confirm(`Delete "${audit.name}" and its issue records? This cannot be undone.`)) return;
    try {
      await deleteAudit(audit.id);
      const response = await listAudits();
      setAudits(response.items);
      setSelectedIssueId(null);
      setAudit(response.items[0] ? await getAudit(response.items[0].id) : null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const copyGlobalId = async (globalId: string) => {
    try {
      await navigator.clipboard.writeText(globalId);
      setSaveFeedback("GlobalId copied");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not copy GlobalId.");
    }
  };

  const chooseAuditFromSearch = (value: string) => {
    setAuditSearch(value);
    const selected = audits.find((item) => auditOptionLabel(item) === value);
    if (selected) void chooseAudit(selected.id);
  };

  const uploadPanelProps = {
    clashSets,
    selectedClashSetIds,
    onToggleClashSet: toggleClashSet,
    onUpload: handleUpload,
    onOpenClashSets: () => undefined,
    busy,
    error,
    onDismissError: () => setError(null),
    maxUploadMb: 100,
  };

  return (
    <main className="app-shell calcite-mode-dark">
      <header className="app-toolbar">
        <a className="brand" href="/" aria-label="GeoBIM QA home">
          <svg
            className="brand-mark"
            xmlns="http://www.w3.org/2000/svg"
            viewBox="0 0 64 64"
            fill="none"
            aria-hidden="true"
          >
            <polygon points="32,4.7 51,15.7 32,26.7 13,15.7" fill="#E6EDF3" />
            <polygon points="13,18.2 30.9,28.6 30.9,39.8 13,29.4" fill="#1C4E99" />
            <polygon points="51,18.2 33.1,28.6 33.1,39.8 51,29.4" fill="#2F81F7" />
            <polygon points="3.5,31.9 10.8,27.7 10.8,30.7 32,43 32,48.4" fill="#1C4E99" />
            <polygon points="60.5,31.9 53.2,27.7 53.2,30.7 32,43 32,48.4" fill="#2F81F7" />
            <polygon points="13,39.9 30.9,50.3 30.9,59.3 13,48.9" fill="#1C4E99" />
            <polygon points="51,39.9 33.1,50.3 33.1,59.3 51,48.9" fill="#2F81F7" />
          </svg>
          <span>GeoBIM QA</span>
        </a>
        {audit ? (
          <div className="audit-picker">
            <input
              aria-label="Search audits"
              className="audit-picker-input"
              list="audit-options"
              placeholder="Search audits…"
              value={auditSearch || auditOptionLabel(audit)}
              onChange={(event) => chooseAuditFromSearch(event.target.value)}
            />
            <datalist id="audit-options">
              {audits.map((item) => (
                <option value={auditOptionLabel(item)} key={item.id} />
              ))}
            </datalist>
            <button
              type="button"
              className="icon-button audit-delete"
              aria-label="Delete selected audit"
              title="Delete selected audit"
              disabled={busy || ["queued", "running"].includes(audit.status)}
              onClick={() => void deleteCurrentAudit()}
            >
              <calcite-icon icon="trash" scale="s" />
            </button>
          </div>
        ) : (
          <span className="toolbar-meta">{loading ? "Loading audits…" : "No audit selected"}</span>
        )}
        <span className="toolbar-spacer" />
        <div className="toolbar-actions">
          <div
            className={`toolbar-menu${activeHeaderMenu === "export" ? " is-open" : ""}`}
            ref={exportMenuRef}
          >
            <button
              type="button"
              className="toolbar-menu-trigger"
              ref={exportTriggerRef}
              aria-haspopup="menu"
              aria-expanded={activeHeaderMenu === "export"}
              aria-controls={activeHeaderMenu === "export" ? "export-menu" : undefined}
              onClick={() =>
                setActiveHeaderMenu((menu) => (menu === "export" ? null : "export"))
              }
            >
              Export
            </button>
            {activeHeaderMenu === "export" ? (
              <div className="toolbar-menu-panel" id="export-menu" role="menu">
                <a
                  role="menuitem"
                  href={audit ? auditBcfUrl(audit.id) : undefined}
                  download={Boolean(audit)}
                  aria-disabled={!audit}
                  onClick={() => setActiveHeaderMenu(null)}
                >
                  Export BCF (.bcfzip)
                </a>
                <a
                  role="menuitem"
                  href={audit?.urls.ids_report ?? undefined}
                  download={Boolean(audit?.urls.ids_report)}
                  aria-disabled={!audit?.urls.ids_report}
                  onClick={() => setActiveHeaderMenu(null)}
                >
                  Export IDS report
                </a>
              </div>
            ) : null}
          </div>
          <div
            className={`toolbar-menu${activeHeaderMenu === "samples" ? " is-open" : ""}`}
            ref={samplesMenuRef}
          >
            <button
              type="button"
              className="toolbar-menu-trigger"
              ref={samplesTriggerRef}
              aria-haspopup="menu"
              aria-expanded={activeHeaderMenu === "samples"}
              aria-controls={activeHeaderMenu === "samples" ? "samples-menu" : undefined}
              onClick={() =>
                setActiveHeaderMenu((menu) => (menu === "samples" ? null : "samples"))
              }
            >
              Samples
            </button>
            {activeHeaderMenu === "samples" ? (
              <div className="toolbar-menu-panel" id="samples-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setActiveHeaderMenu(null);
                    void handleFederatedDemo();
                  }}
                  disabled={busy}
                >
                  Run Federated Demo
                  <small>3 disciplines</small>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setActiveHeaderMenu(null);
                    void handleDemo();
                  }}
                  disabled={busy}
                >
                  Run Single-File Demo
                  <small>Compatibility audit</small>
                </button>
              </div>
            ) : null}
          </div>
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
      {loading ? (
        <p className="app-loading">Loading audits…</p>
      ) : audit ? (
        <>
          <KpiBar audit={audit} stats={audit.stats} />
          <section
            ref={auditGridRef}
            className={`audit-grid${splitterDragging ? " is-resizing" : ""}`}
            style={{ "--issue-pane-width": `${issuePaneWidth}px` } as CSSProperties}
          >
            <SceneViewer
              audit={audit}
              issues={markerIssues}
              selectedIssueId={selectedIssueId}
              onSelectIssue={setSelectedIssueId}
            />
            <div
              ref={splitterRef}
              className="workspace-splitter"
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize 3D viewer and issues panel"
              aria-controls="issue-coordination-panel"
              aria-valuemin={MIN_ISSUE_PANE_WIDTH}
              aria-valuemax={issuePaneBounds(
                auditGridRef.current?.clientWidth ?? window.innerWidth,
              ).max}
              aria-valuenow={clampIssuePaneWidth(
                issuePaneWidth,
                auditGridRef.current?.clientWidth ?? window.innerWidth,
              )}
              aria-valuetext={`${clampIssuePaneWidth(
                issuePaneWidth,
                auditGridRef.current?.clientWidth ?? window.innerWidth,
              )} pixels`}
              tabIndex={0}
              onPointerDown={handleSplitterPointerDown}
              onKeyDown={handleSplitterKeyDown}
              onDoubleClick={resetIssuePaneWidth}
            />
            <aside
              id="issue-coordination-panel"
              className="issue-column"
              aria-label="Issue coordination panel"
            >
              {selectedIssue ? (
                <section className="issue-inspector" aria-label="Issue inspector">
                  <button
                    type="button"
                    className="back-to-list"
                    onClick={() => setSelectedIssueId(null)}
                  >
                    ← Back to issues
                  </button>
                  <header className="inspector-head">
                    <div className="inspector-tags">
                      <span className={`source-tag source-${selectedIssue.source_type}`}>
                        {SOURCE_LABELS[selectedIssue.source_type] ?? selectedIssue.source_type}
                      </span>
                      <span className={`severity-badge sev-${selectedIssue.severity}`}>
                        S{selectedIssue.severity}
                      </span>
                    </div>
                    <h2 className="inspector-title">{selectedIssue.title}</h2>
                  </header>
                  <div className="inspector-body">
                    <div className="inspector-provenance">
                      {selectedIssue.model_a_name ? (
                        <div>
                          <DisciplineBadge discipline={selectedIssue.model_a_discipline} />
                          <span title={selectedIssue.model_a_name}>{selectedIssue.model_a_name}</span>
                        </div>
                      ) : null}
                      {selectedIssue.model_b_name ? (
                        <div>
                          <DisciplineBadge discipline={selectedIssue.model_b_discipline} />
                          <span title={selectedIssue.model_b_name}>{selectedIssue.model_b_name}</span>
                        </div>
                      ) : null}
                    </div>
                    {selectedIssue.description ? <p className="inspector-desc">{selectedIssue.description}</p> : null}
                    <dl className="inspector-facts">
                      {selectedIssue.specification ? (
                        <div><dt>Specification</dt><dd>{selectedIssue.specification}</dd></div>
                      ) : null}
                      {selectedIssue.requirement ? (
                        <div><dt>Requirement</dt><dd>{selectedIssue.requirement}</dd></div>
                      ) : null}
                      {selectedIssue.element_name || selectedIssue.ifc_global_id ? (
                        <div>
                          <dt>Element</dt>
                          <dd>
                            {selectedIssue.element_name ?? "—"}
                            {selectedIssue.ifc_global_id ? (
                              <span className="global-id-line">
                                <code>{selectedIssue.ifc_global_id}</code>
                                <button type="button" className="copy-button" onClick={() => void copyGlobalId(selectedIssue.ifc_global_id!)}>
                                  <calcite-icon icon="copy" scale="s" /> Copy GlobalId
                                </button>
                              </span>
                            ) : null}
                          </dd>
                        </div>
                      ) : null}
                      {selectedIssue.related_element_name || selectedIssue.related_global_id ? (
                        <div>
                          <dt>Related element</dt>
                          <dd>
                            {selectedIssue.related_element_name ?? "—"}
                            {selectedIssue.related_global_id ? (
                              <span className="global-id-line">
                                <code>{selectedIssue.related_global_id}</code>
                                <button type="button" className="copy-button" onClick={() => void copyGlobalId(selectedIssue.related_global_id!)}>
                                  <calcite-icon icon="copy" scale="s" /> Copy GlobalId
                                </button>
                              </span>
                            ) : null}
                          </dd>
                        </div>
                      ) : null}
                      {selectedIssue.location ? (
                        <div><dt>Exact XYZ</dt><dd><code>{formatVec(selectedIssue.location)}</code></dd></div>
                      ) : null}
                      {selectedIssue.distance != null ? (
                        <div><dt>Penetration / distance</dt><dd>{formatDistance(selectedIssue.distance)}</dd></div>
                      ) : null}
                    </dl>
                    <div className="inspector-controls">
                      <label htmlFor="issue-status">Workflow status</label>
                      <select
                        id="issue-status"
                        value={inspectorStatus}
                        onChange={(event) => setInspectorStatus(event.target.value as IssueStatus)}
                      >
                        {ISSUE_STATUS_ORDER.map((status) => (
                          <option key={status} value={status}>{ISSUE_STATUS_LABELS[status]}</option>
                        ))}
                      </select>
                      <label htmlFor="issue-note">Review note</label>
                      <textarea
                        id="issue-note"
                        value={inspectorNote}
                        placeholder="Add a coordination note…"
                        onChange={(event) => {
                          setInspectorNote(event.target.value);
                          setSaveFeedback(null);
                        }}
                      />
                      <div className="inspector-actions">
                        <button type="button" className="new-audit-button" onClick={() => void saveIssue()}>
                          Save changes
                        </button>
                        {saveFeedback ? <span className="save-feedback" role="status">{saveFeedback}</span> : null}
                        <a className="link-button" href={issueBcfUrl(selectedIssue.id)} download>Export issue BCF</a>
                      </div>
                    </div>
                  </div>
                </section>
              ) : (
                <>
                  <header className="issue-panel-header">
                    <div>
                      <h2>Issues</h2>
                      <span>{issues.length.toLocaleString()} of {issueTotal.toLocaleString()} loaded</span>
                    </div>
                    <span className="audit-state">{audit.status === "succeeded" ? "Complete" : `${audit.stage || audit.status} · ${audit.progress}%`}</span>
                  </header>
                  <label className="issue-search">
                    <calcite-icon icon="search" scale="s" />
                    <input
                      type="search"
                      aria-label="Search issues"
                      placeholder="Search title, element, GlobalId…"
                      value={searchInput}
                      onChange={(event) => setSearchInput(event.target.value)}
                    />
                  </label>
                  <div className="source-pills" role="group" aria-label="Filter issues by category">
                    {SOURCE_FILTERS.map(({ value, label }) => (
                      <button
                        key={value}
                        type="button"
                        className={joinClassNames("source-pill", sourceFilter === value && "is-active")}
                        aria-pressed={sourceFilter === value}
                        onClick={() => setSourceFilter(value)}
                      >
                        {label}<span className="source-pill-count">{sourceCounts[value].toLocaleString()}</span>
                      </button>
                    ))}
                  </div>
                  <div className="issue-filter-row">
                    <label>
                      <span className="visually-hidden">Discipline</span>
                      <select value={disciplineFilter} onChange={(event) => setDisciplineFilter(event.target.value as Discipline | "all")}>
                        <option value="all">All disciplines</option>
                        {DISCIPLINE_ORDER.map((discipline) => <option key={discipline} value={discipline}>{discipline}</option>)}
                      </select>
                    </label>
                    <label>
                      <span className="visually-hidden">Workflow status</span>
                      <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value as IssueStatus | "all")}>
                        <option value="all">All statuses</option>
                        {ISSUE_STATUS_ORDER.map((status) => <option key={status} value={status}>{ISSUE_STATUS_LABELS[status]}</option>)}
                      </select>
                    </label>
                    <label>
                      <span className="visually-hidden">Severity</span>
                      <select value={severityFilter} onChange={(event) => setSeverityFilter(event.target.value === "all" ? "all" : Number(event.target.value))}>
                        <option value="all">All severity</option>
                        {[5, 4, 3, 2, 1].map((severity) => <option key={severity} value={severity}>Severity {severity}</option>)}
                      </select>
                    </label>
                  </div>
                  <div className="issue-list" aria-live="polite">
                    {issues.map((issue) => (
                      <button
                        type="button"
                        key={issue.id}
                        className={joinClassNames("issue-row", issue.id === selectedIssueId && "is-selected")}
                        onClick={() => {
                          setSelectedIssueId(issue.id);
                          setSaveFeedback(null);
                        }}
                        title={issue.title}
                      >
                        <i className={`severity-mark sev-${issue.severity}`} />
                        <span className="issue-row-main">
                          <span className="issue-row-title">{issue.title}</span>
                          <span className="issue-row-meta">
                            {issue.model_a_discipline ? <DisciplineBadge discipline={issue.model_a_discipline} /> : null}
                            {issue.model_b_discipline ? (
                              <>
                                <span aria-hidden="true">↔</span>
                                <DisciplineBadge discipline={issue.model_b_discipline} />
                              </>
                            ) : null}
                            <span className={`source-tag source-${issue.source_type}`}>{SOURCE_LABELS[issue.source_type]}</span>
                          </span>
                        </span>
                        <span className="issue-row-status" title={ISSUE_STATUS_LABELS[issue.status]}>
                          <i className={`status-dot status-${issue.status}`} />
                          {ISSUE_STATUS_LABELS[issue.status]}
                        </span>
                      </button>
                    ))}
                    {issueLoading && issues.length === 0 ? (
                      <div className="issue-empty" role="status"><calcite-loader inline scale="s" /> Loading issues…</div>
                    ) : null}
                    {!issueLoading && issues.length === 0 ? (
                      <p className="issue-empty">
                        {issueTotal === 0
                          ? audit.status === "succeeded" ? "No issues match these filters." : "Issues will appear once the audit completes."
                          : "No issues match these filters."}
                      </p>
                    ) : null}
                  </div>
                  <footer className="issue-list-footer">
                    <span>{issues.length.toLocaleString()} / {issueTotal.toLocaleString()}</span>
                    {issues.length < issueTotal ? (
                      <button type="button" className="load-more-button" onClick={() => void loadMoreIssues()} disabled={issueLoading}>
                        {issueLoading ? "Loading…" : "Load more"}
                      </button>
                    ) : null}
                  </footer>
                </>
              )}
            </aside>
          </section>
        </>
      ) : (
        <section className="empty-state">
          <header className="empty-state-head">
            <span className="panel-kicker">GeoBIM QA · 0.2.0</span>
            <h1>Coordinate IFC models</h1>
            <p>Review IDS requirements, federation clashes and georeferencing in one workspace.</p>
          </header>
          <button type="button" className="new-audit-button" onClick={() => setNewAuditOpen(true)}>
            Create an audit
          </button>
        </section>
      )}
      {newAuditOpen ? (
        <div
          className="new-audit-overlay"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setNewAuditOpen(false);
          }}
        >
          <section className="new-audit-dialog" role="dialog" aria-modal="true" aria-label="New audit">
            <header className="modal-header">
              <div>
                <h2>New audit</h2>
                <p>Upload models and configure the coordination check.</p>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={() => setNewAuditOpen(false)}
                aria-label="Close new audit"
              >
                <calcite-icon icon="x" scale="s" />
              </button>
            </header>
            <UploadPanel {...uploadPanelProps} />
          </section>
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
