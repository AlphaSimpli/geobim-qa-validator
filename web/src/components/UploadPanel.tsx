import { useRef, useState, type DragEvent } from "react";
import {
  detectDiscipline,
  DISCIPLINE_LABELS,
  DISCIPLINE_ORDER,
  formatBytes,
  joinClassNames,
} from "../lib/format";
import type { ClashSet, Discipline } from "../types/api";

export interface UploadModelPayload {
  file: File;
  discipline: Discipline;
}

export interface UploadPayload {
  files: UploadModelPayload[];
  idsFile: File | null;
  expectedEpsg: string;
  name: string;
  clashSetIds: string[];
}

export interface UploadPanelProps {
  clashSets: ClashSet[];
  selectedClashSetIds: string[];
  onToggleClashSet: (clashSetId: string) => void;
  onUpload: (payload: UploadPayload) => Promise<boolean>;
  onDemo: () => void | Promise<void>;
  onFederatedDemo: () => void | Promise<void>;
  onOpenClashSets: () => void;
  busy: boolean;
  error: string | null;
  onDismissError: () => void;
  maxUploadMb: number;
}

interface StagedModel {
  id: string;
  file: File;
  discipline: Discipline;
}

const DEFAULT_MAX_MB = 100;
/** Mirrors backend MAX_FEDERATED_MODELS. */
const MAX_MODELS = 20;

function hasExtension(name: string, extensions: string[]): boolean {
  const lower = name.toLowerCase();
  return extensions.some((extension) => lower.endsWith(extension));
}

function clashModeSummary(set: ClashSet): string {
  if (set.mode === "clearance") {
    const mm = set.clearance != null ? `${Math.round(set.clearance * 1000)} mm` : "";
    return `Clearance ≥ ${mm}`.trim();
  }
  if (set.mode === "intersection") {
    const mm = set.tolerance ? ` · tol ${Math.round(set.tolerance * 1000)} mm` : "";
    return `Intersection${mm}`;
  }
  return "Hard clash";
}

/** New-audit intake: 1+ IFC models, disciplines, shared IDS, expected EPSG and clash sets. */
export default function UploadPanel({
  clashSets,
  selectedClashSetIds,
  onToggleClashSet,
  onUpload,
  onDemo,
  onFederatedDemo,
  onOpenClashSets,
  busy,
  error,
  onDismissError,
  maxUploadMb,
}: UploadPanelProps) {
  const limitMb = maxUploadMb || DEFAULT_MAX_MB;
  const ifcInputRef = useRef<HTMLInputElement | null>(null);
  const idsInputRef = useRef<HTMLInputElement | null>(null);
  const submittingRef = useRef(false);
  const stagedCounterRef = useRef(0);
  const [models, setModels] = useState<StagedModel[]>([]);
  const [idsFile, setIdsFile] = useState<File | null>(null);
  const [expectedEpsg, setExpectedEpsg] = useState("");
  const [name, setName] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const [ifcDragging, setIfcDragging] = useState(false);
  const [idsDragging, setIdsDragging] = useState(false);

  const message = localError ?? error;
  const isFederated = models.length > 1;

  const nextStagedId = () => {
    stagedCounterRef.current += 1;
    return `staged-${stagedCounterRef.current}`;
  };

  const acceptIfcFiles = (candidates: File[]) => {
    if (candidates.length === 0) return;
    const next = [...models];
    let problem: string | null = null;
    for (const candidate of candidates) {
      if (!hasExtension(candidate.name, [".ifc"])) {
        problem ??= `"${candidate.name}" is not an IFC model. Only .ifc files are accepted.`;
        continue;
      }
      if (candidate.size === 0) {
        problem ??= `"${candidate.name}" is empty.`;
        continue;
      }
      if (candidate.size > limitMb * 1024 * 1024) {
        problem ??= `"${candidate.name}" exceeds the ${limitMb} MB upload limit (${formatBytes(candidate.size)}).`;
        continue;
      }
      const duplicate = next.some(
        (entry) =>
          entry.file.name === candidate.name &&
          entry.file.size === candidate.size &&
          entry.file.lastModified === candidate.lastModified,
      );
      if (duplicate) continue;
      if (next.length >= MAX_MODELS) {
        problem ??= `At most ${MAX_MODELS} IFC models can be audited at once.`;
        break;
      }
      next.push({
        id: nextStagedId(),
        file: candidate,
        discipline: detectDiscipline(candidate.name),
      });
    }
    setModels(next);
    if (problem) {
      setLocalError(problem);
    } else {
      setLocalError(null);
      onDismissError();
    }
  };

  const acceptIds = (candidate: File | undefined | null): boolean => {
    if (!candidate) return false;
    if (!hasExtension(candidate.name, [".ids", ".xml"])) {
      setLocalError(`"${candidate.name}" is not an IDS ruleset. Use a .ids (or .xml) file.`);
      return false;
    }
    if (candidate.size === 0) {
      setLocalError(`"${candidate.name}" is empty.`);
      return false;
    }
    setLocalError(null);
    onDismissError();
    setIdsFile(candidate);
    return true;
  };

  const handleIfcDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIfcDragging(false);
    acceptIfcFiles(Array.from(event.dataTransfer.files ?? []));
  };

  const handleIdsDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIdsDragging(false);
    acceptIds(event.dataTransfer.files?.[0]);
  };

  const removeModel = (id: string) => {
    setModels((current) => current.filter((entry) => entry.id !== id));
  };

  const setModelDiscipline = (id: string, discipline: Discipline) => {
    setModels((current) =>
      current.map((entry) => (entry.id === id ? { ...entry, discipline } : entry)),
    );
  };

  const clearIds = () => {
    setIdsFile(null);
    if (idsInputRef.current) idsInputRef.current.value = "";
  };

  const handleSubmit = async () => {
    if (models.length === 0) {
      setLocalError("Choose at least one IFC model (.ifc) to run an audit.");
      return;
    }
    if (busy || submittingRef.current) return;
    submittingRef.current = true;
    try {
      const ok = await onUpload({
        files: models.map(({ file, discipline }) => ({ file, discipline })),
        idsFile,
        expectedEpsg: expectedEpsg.trim(),
        name: name.trim(),
        clashSetIds: selectedClashSetIds,
      });
      if (ok) {
        setModels([]);
        clearIds();
        setName("");
        setExpectedEpsg("");
        setLocalError(null);
      }
    } catch (reason) {
      setLocalError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      submittingRef.current = false;
    }
  };

  return (
    <section className="panel upload-panel" aria-labelledby="upload-panel-title">
      <header className="panel-head">
        <div>
          <span className="panel-kicker">New audit</span>
          <h2 className="panel-title" id="upload-panel-title">
            Run a coordination check
          </h2>
        </div>
        <span className="panel-badge">
          <calcite-icon icon="upload" scale="s" />
          IFC · IDS · Georef
        </span>
      </header>

      {/* IFC dropzone (multi-file) ----------------------------------- */}
      <input
        ref={ifcInputRef}
        type="file"
        accept=".ifc"
        multiple
        className="visually-hidden"
        onChange={(event) => {
          acceptIfcFiles(Array.from(event.target.files ?? []));
          event.target.value = "";
        }}
      />

      {models.length > 0 ? (
        <div className="model-list" aria-label="Staged IFC models">
          {models.map((entry) => (
            <div className="model-row" key={entry.id}>
              <span className="file-icon">
                <calcite-icon icon="file-bim" scale="m" />
              </span>
              <span className="file-meta">
                <span className="file-name" title={entry.file.name}>
                  {entry.file.name}
                </span>
                <span className="file-sub">IFC model · {formatBytes(entry.file.size)}</span>
              </span>
              <select
                className="model-select"
                aria-label={`Discipline for ${entry.file.name}`}
                value={entry.discipline}
                onChange={(event) =>
                  setModelDiscipline(entry.id, event.target.value as Discipline)
                }
              >
                {DISCIPLINE_ORDER.map((discipline) => (
                  <option key={discipline} value={discipline}>
                    {discipline} · {DISCIPLINE_LABELS[discipline]}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="icon-button"
                onClick={() => removeModel(entry.id)}
                aria-label={`Remove ${entry.file.name}`}
                title="Remove model"
              >
                <calcite-icon icon="x" scale="s" />
              </button>
            </div>
          ))}
        </div>
      ) : null}

      <div
        className={joinClassNames(
          "dropzone",
          models.length > 0 && "is-compact",
          ifcDragging && "is-dragging",
        )}
        role="button"
        tabIndex={0}
        aria-label="Choose or drop one or more IFC models"
        onClick={() => ifcInputRef.current?.click()}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            ifcInputRef.current?.click();
          }
        }}
        onDragOver={(event) => {
          event.preventDefault();
          setIfcDragging(true);
        }}
        onDragLeave={() => setIfcDragging(false)}
        onDrop={handleIfcDrop}
      >
        <span className="dropzone-icon">
          <calcite-icon icon={models.length > 0 ? "plus" : "upload"} scale="m" />
        </span>
        {models.length > 0 ? (
          <span className="dropzone-title">
            {ifcDragging
              ? "Release to attach more IFC models"
              : "Add more IFC models · or browse files"}
          </span>
        ) : (
          <>
            <span className="dropzone-title">
              {ifcDragging
                ? "Release to attach the IFC model(s)"
                : "Drop your IFC models here"}
            </span>
            <span className="dropzone-hint">
              or <u>browse files</u> · 1 or more .ifc files, up to {limitMb} MB each
            </span>
          </>
        )}
      </div>

      {/* Shared IDS ruleset ------------------------------------------ */}
      <input
        ref={idsInputRef}
        type="file"
        accept=".ids,.xml"
        className="visually-hidden"
        onChange={(event) => {
          acceptIds(event.target.files?.[0]);
          event.target.value = "";
        }}
      />
      <div
        className={joinClassNames("ids-row", idsDragging && "is-dragging", idsFile && "has-file")}
        onDragOver={(event) => {
          event.preventDefault();
          setIdsDragging(true);
        }}
        onDragLeave={() => setIdsDragging(false)}
        onDrop={handleIdsDrop}
      >
        <span className="field-icon">
          <calcite-icon icon="file-code" scale="s" />
        </span>
        <span className="ids-copy">
          <span className="field-label">
            IDS ruleset <em>optional{isFederated ? " · shared" : ""}</em>
          </span>
          {idsFile ? (
            <span className="ids-name" title={idsFile.name}>
              {idsFile.name} · {formatBytes(idsFile.size)}
            </span>
          ) : (
            <span className="ids-name is-muted">Bundled default_rules.ids will be used</span>
          )}
        </span>
        {idsFile ? (
          <button
            type="button"
            className="icon-button"
            onClick={clearIds}
            aria-label="Remove IDS ruleset"
            title="Remove ruleset"
          >
            <calcite-icon icon="x" scale="s" />
          </button>
        ) : (
          <button type="button" className="mini-button" onClick={() => idsInputRef.current?.click()}>
            Attach
          </button>
        )}
      </div>

      {/* Expected EPSG + audit name ---------------------------------- */}
      <div className="field-grid">
        <label className="field">
          <span className="field-label">
            Expected EPSG <em>optional</em>
          </span>
          <input
            type="text"
            className="text-input"
            placeholder="e.g. EPSG:26918"
            maxLength={32}
            spellCheck={false}
            autoComplete="off"
            value={expectedEpsg}
            onChange={(event) => setExpectedEpsg(event.target.value)}
          />
        </label>
        <label className="field">
          <span className="field-label">
            Audit name <em>optional</em>
          </span>
          <input
            type="text"
            className="text-input"
            placeholder="e.g. Coordination cycle 04"
            maxLength={200}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
      </div>

      {/* Clash sets -------------------------------------------------- */}
      <div className="clash-picker">
        <div className="clash-picker-head">
          <span className="field-label">
            Clash &amp; clearance sets
            <em>
              {selectedClashSetIds.length}/{clashSets.length} selected
            </em>
          </span>
          <button type="button" className="link-button" onClick={onOpenClashSets}>
            <calcite-icon icon="sliders" scale="s" />
            Manage
          </button>
        </div>
        {clashSets.length === 0 ? (
          <div className="clash-empty">No clash sets available — audit will run IDS checks only.</div>
        ) : (
          <div className="clash-list">
            {clashSets.map((set) => {
              const checked = selectedClashSetIds.includes(set.id);
              return (
                <label
                  className={joinClassNames("clash-option", checked && "is-checked")}
                  key={set.id}
                  title={set.description || set.name}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => onToggleClashSet(set.id)}
                    className="visually-hidden"
                  />
                  <span className="clash-check" aria-hidden="true">
                    <calcite-icon icon="check" scale="s" />
                  </span>
                  <span className="clash-copy">
                    <span className="clash-name">{set.name}</span>
                    <span className="clash-meta">
                      <i className={`mode-dot mode-${set.mode}`} />
                      {clashModeSummary(set)}
                      {set.is_default ? " · built-in" : " · custom"}
                    </span>
                  </span>
                </label>
              );
            })}
          </div>
        )}
        {selectedClashSetIds.length === 0 && clashSets.length > 0 ? (
          <div className="clash-hint">Nothing selected — every built-in default set will run.</div>
        ) : null}
      </div>

      {message ? (
        <div className="inline-alert" role="alert">
          <calcite-icon icon="exclamation-mark-triangle" scale="s" />
          <span>{message}</span>
          <button
            type="button"
            className="icon-button"
            aria-label="Dismiss message"
            onClick={() => {
              setLocalError(null);
              onDismissError();
            }}
          >
            <calcite-icon icon="x" scale="s" />
          </button>
        </div>
      ) : null}

      <calcite-button
        kind="brand"
        appearance="solid"
        width="full"
        iconStart="play"
        loading={busy}
        disabled={busy || models.length === 0}
        onClick={() => void handleSubmit()}
      >
        {busy
          ? "Starting audit…"
          : isFederated
            ? `Run federated audit (${models.length} models)`
            : "Run compatibility audit"}
      </calcite-button>

      <div className="upload-demo-row">
        <button type="button" className="demo-button" onClick={() => void onDemo()} disabled={busy}>
          <calcite-icon icon="play" scale="s" />
          Run Demo Audit
        </button>
        <button
          type="button"
          className="demo-button demo-button-primary"
          onClick={() => void onFederatedDemo()}
          disabled={busy}
        >
          <calcite-icon icon="layers" scale="s" />
          Run Federated Demo
        </button>
      </div>

      <p className="upload-footnote">
        <calcite-icon icon="information" scale="s" />
        <span>
          The worker runs IDS checks, clash detection, georeferencing pre-flight and per-model GLB
          conversion asynchronously.
        </span>
      </p>
    </section>
  );
}
