import { useRef, useState, type DragEvent } from "react";
import { formatBytes, joinClassNames } from "../lib/format";
import type { ClashSet } from "../types/api";

export interface UploadPayload {
  file: File;
  idsFile: File | null;
  name: string;
  clashSetIds: string[];
}

export interface UploadPanelProps {
  clashSets: ClashSet[];
  selectedClashSetIds: string[];
  onToggleClashSet: (clashSetId: string) => void;
  onUpload: (payload: UploadPayload) => Promise<boolean>;
  onOpenClashSets: () => void;
  busy: boolean;
  error: string | null;
  onDismissError: () => void;
  maxUploadMb: number;
}

const DEFAULT_MAX_MB = 100;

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

/** New-audit intake: IFC model, optional IDS ruleset, clash sets and name. */
export default function UploadPanel({
  clashSets,
  selectedClashSetIds,
  onToggleClashSet,
  onUpload,
  onOpenClashSets,
  busy,
  error,
  onDismissError,
  maxUploadMb,
}: UploadPanelProps) {
  const limitMb = maxUploadMb || DEFAULT_MAX_MB;
  const ifcInputRef = useRef<HTMLInputElement | null>(null);
  const idsInputRef = useRef<HTMLInputElement | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [idsFile, setIdsFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const [ifcDragging, setIfcDragging] = useState(false);
  const [idsDragging, setIdsDragging] = useState(false);

  const message = localError ?? error;

  const acceptIfc = (candidate: File | undefined | null): boolean => {
    if (!candidate) return false;
    if (!hasExtension(candidate.name, [".ifc"])) {
      setLocalError(`"${candidate.name}" is not an IFC model. Only .ifc files are accepted.`);
      return false;
    }
    if (candidate.size === 0) {
      setLocalError(`"${candidate.name}" is empty.`);
      return false;
    }
    if (candidate.size > limitMb * 1024 * 1024) {
      setLocalError(`"${candidate.name}" exceeds the ${limitMb} MB upload limit (${formatBytes(candidate.size)}).`);
      return false;
    }
    setLocalError(null);
    onDismissError();
    setFile(candidate);
    return true;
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
    acceptIfc(event.dataTransfer.files?.[0]);
  };

  const handleIdsDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIdsDragging(false);
    acceptIds(event.dataTransfer.files?.[0]);
  };

  const clearFile = () => {
    setFile(null);
    if (ifcInputRef.current) ifcInputRef.current.value = "";
  };

  const clearIds = () => {
    setIdsFile(null);
    if (idsInputRef.current) idsInputRef.current.value = "";
  };

  const handleSubmit = async () => {
    if (!file || busy) {
      if (!file) setLocalError("Choose an IFC model (.ifc) to run an audit.");
      return;
    }
    const ok = await onUpload({
      file,
      idsFile,
      name: name.trim(),
      clashSetIds: selectedClashSetIds,
    });
    if (ok) {
      clearFile();
      clearIds();
      setName("");
      setLocalError(null);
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
          IFC
        </span>
      </header>

      {/* IFC dropzone ------------------------------------------------- */}
      <input
        ref={ifcInputRef}
        type="file"
        accept=".ifc"
        className="visually-hidden"
        onChange={(event) => {
          acceptIfc(event.target.files?.[0]);
          event.target.value = "";
        }}
      />

      {file ? (
        <div className="file-card">
          <span className="file-icon">
            <calcite-icon icon="file-bim" scale="m" />
          </span>
          <span className="file-meta">
            <span className="file-name" title={file.name}>
              {file.name}
            </span>
            <span className="file-sub">IFC model · {formatBytes(file.size)}</span>
          </span>
          <button type="button" className="icon-button" onClick={clearFile} aria-label="Remove IFC model" title="Remove model">
            <calcite-icon icon="x" scale="s" />
          </button>
        </div>
      ) : (
        <div
          className={joinClassNames("dropzone", ifcDragging && "is-dragging")}
          role="button"
          tabIndex={0}
          aria-label="Choose or drop an IFC model"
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
            <calcite-icon icon="upload" scale="m" />
          </span>
          <span className="dropzone-title">
            {ifcDragging ? "Release to attach the IFC model" : "Drop your IFC model here"}
          </span>
          <span className="dropzone-hint">
            {" "}or <u>browse files</u> · .ifc up to {limitMb} MB
          </span>
        </div>
      )}

      {/* IDS ruleset ------------------------------------------------- */}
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
            IDS ruleset <em>optional</em>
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
          <button type="button" className="icon-button" onClick={clearIds} aria-label="Remove IDS ruleset" title="Remove ruleset">
            <calcite-icon icon="x" scale="s" />
          </button>
        ) : (
          <button type="button" className="mini-button" onClick={() => idsInputRef.current?.click()}>
            Attach
          </button>
        )}
      </div>

      {/* Audit name -------------------------------------------------- */}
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
                <label className={joinClassNames("clash-option", checked && "is-checked")} key={set.id} title={set.description || set.name}>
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
        disabled={busy || !file}
        onClick={() => void handleSubmit()}
      >
        {busy ? "Uploading model…" : "Run compatibility audit"}
      </calcite-button>

      <p className="upload-footnote">
        <calcite-icon icon="information" scale="s" />
        The worker runs IDS checks, clash detection and GLB conversion asynchronously.
      </p>
    </section>
  );
}
