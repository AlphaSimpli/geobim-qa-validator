import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Camera from "@arcgis/core/Camera.js";
import Graphic from "@arcgis/core/Graphic.js";
import Ground from "@arcgis/core/Ground.js";
import ArcgisMap from "@arcgis/core/Map.js";
import Basemap from "@arcgis/core/Basemap.js";
import Point from "@arcgis/core/geometry/Point.js";
import type Mesh from "@arcgis/core/geometry/Mesh.js";
import type MeshComponent from "@arcgis/core/geometry/support/MeshComponent.js";
import * as meshUtils from "@arcgis/core/geometry/support/meshUtils.js";
import GraphicsLayer from "@arcgis/core/layers/GraphicsLayer.js";
import type SceneView from "@arcgis/core/views/SceneView.js";
import { setAssetPath as setMapAssetPath } from "@arcgis/map-components";
import "@arcgis/map-components/components/arcgis-scene";
import type { ArcgisScene } from "@arcgis/map-components/components/arcgis-scene/customElement";
import { auditModelSceneUrl, auditSceneUrl } from "../api/client";
import { DISCIPLINE_LABELS, DISCIPLINE_ORDER, severityLabel } from "../lib/format";
import {
  ABOVE_GROUND_OPACITY,
  clamp,
  computeCameraPose,
  createMarkerSymbol,
  createSiteGrid,
  DISCIPLINE_TINTS,
  disciplineTintColor,
  ELEMENT_HIGHLIGHT_COLOR,
  FALLBACK_SCENE,
  GROUND_SURFACE_RGB,
  GROUND_UNDERGROUND_RGB,
  localToPoint,
  RELATED_HIGHLIGHT_COLOR,
  severityHex,
  UNDERGROUND_GROUND_OPACITY,
  type CameraPose,
} from "../lib/scene";
import type { AuditModel, AuditRun, Discipline, Issue, SceneInfo } from "../types/api";

setMapAssetPath("/arcgis-map-assets");

export interface SceneViewerProps {
  audit: AuditRun;
  issues: Issue[];
  selectedIssueId: string | null;
  onSelectIssue: (issueId: string) => void;
}

interface CameraReadout {
  heading: number;
  tilt: number;
  zoom: number;
}

interface LayerSource {
  key: string;
  modelId: string | null;
  filename: string;
  discipline: Discipline;
  url: string;
}

interface ModelLayerEntry {
  source: LayerSource;
  layer: GraphicsLayer;
  mesh: Mesh;
}

const SEVERITY_LEGEND = [5, 4, 3, 2, 1];

function hasValidCoordinates(model: AuditModel): boolean {
  const geolocation = model.geolocation;
  if (!geolocation || geolocation.georeferenced !== true || geolocation.crs_valid !== true) {
    return false;
  }
  const conversion = geolocation.map_conversion;
  if (!conversion || typeof conversion !== "object" || Array.isArray(conversion)) return false;
  return ["Eastings", "Northings", "OrthogonalHeight", "Scale"].every((key) => {
    const value = Reflect.get(conversion, key);
    return typeof value === "number" && Number.isFinite(value);
  });
}

const withTimeout = <T,>(promise: Promise<T>, ms: number, label: string): Promise<T> =>
  new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(
      () => reject(new Error(`${label} timed out after ${ms}ms`)),
      ms,
    );
    promise.then(
      (value) => {
        window.clearTimeout(timeoutId);
        resolve(value);
      },
      (error: unknown) => {
        window.clearTimeout(timeoutId);
        reject(error);
      },
    );
  });

function cameraFromPose(pose: CameraPose): Camera {
  return new Camera({
    position: new Point({
      longitude: pose.longitude,
      latitude: pose.latitude,
      z: pose.z,
      spatialReference: { wkid: 4326 },
    }),
    heading: pose.heading,
    tilt: pose.tilt,
    fov: pose.fov,
  });
}

/**
 * Imperatively hosted ArcGIS SceneView.
 *
 * The `<arcgis-scene>` map component owns the view lifecycle while React owns
 * the surrounding HUD. Every audit gets a fresh canvas (see `SceneViewer`),
 * which keeps teardown deterministic when switching between audits.
 */
function SceneCanvas({ audit, issues, selectedIssueId, onSelectIssue }: SceneViewerProps) {
  const hostRef = useRef<ArcgisScene | null>(null);
  const viewRef = useRef<SceneView | null>(null);
  const mapRef = useRef<ArcgisMap | null>(null);
  const groundRef = useRef<Ground | null>(null);
  const markersRef = useRef<GraphicsLayer | null>(null);
  const layerEntriesRef = useRef<ModelLayerEntry[]>([]);
  const highlightMapRef = useRef<Map<MeshComponent, string>>(new Map());
  const onSelectRef = useRef(onSelectIssue);

  const scene: SceneInfo = audit.summary.scene ?? FALLBACK_SCENE;
  const bounds = audit.summary.model_bounds ?? null;
  const sceneReady = audit.status === "succeeded";
  const models = audit.models ?? [];
  // Stable identity of `audit.models` so polling while queued/running does not
  // rebuild the scene on every tick.
  const modelsKey = models.map((model) => `${model.id}:${model.discipline}:${model.filename}`).join("|");

  const layerSources = useMemo<LayerSource[]>(() => {
    const auditModels = audit.models ?? [];
    if (auditModels.length > 0) {
      return auditModels.map((model) => ({
        key: model.id,
        modelId: model.id,
        filename: model.filename,
        discipline: model.discipline ?? "OTHER",
        url: auditModelSceneUrl(audit.id, model.id),
      }));
    }
    // Legacy single-model audits (or v0.1 payloads without a `models` array).
    return [
      {
        key: "legacy",
        modelId: null,
        filename: audit.original_filename,
        discipline: "OTHER",
        url: audit.urls.model_glb ?? auditSceneUrl(audit.id),
      },
    ];
    // `modelsKey` captures the stable content of `audit.models` across polls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [audit.id, audit.original_filename, audit.urls.model_glb, modelsKey]);

  const availableDisciplines = useMemo<Discipline[]>(() => {
    const present = new Set(layerSources.map((source) => source.discipline));
    return DISCIPLINE_ORDER.filter((discipline) => present.has(discipline));
  }, [layerSources]);

  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<string | null>(null);
  const [loadWarning, setLoadWarning] = useState<string | null>(null);
  const [viewTick, setViewTick] = useState(0);
  const [layersTick, setLayersTick] = useState(0);
  const [retryKey, setRetryKey] = useState(0);
  const [underground, setUnderground] = useState(false);
  const [markersVisible, setMarkersVisible] = useState(true);
  const [groundOpacity, setGroundOpacity] = useState(ABOVE_GROUND_OPACITY * 100);
  const [cameraInfo, setCameraInfo] = useState<CameraReadout | null>(null);
  const [layersOpen, setLayersOpen] = useState(false);
  const [disciplineVisible, setDisciplineVisible] = useState<Partial<Record<Discipline, boolean>>>({});
  const [disciplineOpacity, setDisciplineOpacity] = useState<Partial<Record<Discipline, number>>>({});

  // Latest callbacks/state for imperative ArcGIS handlers.
  const undergroundRef = useRef(underground);
  undergroundRef.current = underground;
  const opacityRef = useRef(groundOpacity);
  opacityRef.current = groundOpacity;
  const visibleRef = useRef(disciplineVisible);
  visibleRef.current = disciplineVisible;
  const layerOpacityRef = useRef(disciplineOpacity);
  layerOpacityRef.current = disciplineOpacity;

  useEffect(() => {
    onSelectRef.current = onSelectIssue;
  }, [onSelectIssue]);

  /**
   * Re-apply discipline tint/opacity and GlobalId highlights across every
   * loaded model layer. Highlighted components ignore the layer opacity so a
   * selected element stays readable even when its discipline is faded.
   */
  const applyLayerAppearance = useCallback(() => {
    const visible = visibleRef.current;
    const opacity = layerOpacityRef.current;
    const highlights = highlightMapRef.current;
    for (const entry of layerEntriesRef.current) {
      const isVisible = visible[entry.source.discipline] ?? true;
      const alpha = clamp((opacity[entry.source.discipline] ?? 100) / 100, 0, 1);
      if (entry.layer.visible !== isVisible) entry.layer.visible = isVisible;
      for (const component of entry.mesh.components ?? []) {
        const highlightColor = highlights.get(component);
        if (highlightColor) {
          component.material = { color: highlightColor, roughness: 0.4, metallic: 0.1 };
        } else {
          component.material = {
            color: disciplineTintColor(entry.source.discipline, alpha),
            alphaMode: alpha < 0.999 ? "blend" : "opaque",
          };
        }
      }
    }
  }, []);

  /* ---------------------------------------------------------------- */
  /* Mount: build map, grid, camera, per-model GLB layers              */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    let frame = 0;
    let view: SceneView | null = null;
    const handles: Array<{ remove: () => void }> = [];

    setStatus(sceneReady ? "loading" : "ready");
    setError(null);
    setLoadWarning(null);
    setCameraInfo(null);
    layerEntriesRef.current = [];
    highlightMapRef.current = new Map();

    const aspectOf = () => {
      const rect = host.getBoundingClientRect();
      return rect.width / Math.max(rect.height, 1);
    };

    (async () => {
      const ground = new Ground({
        surfaceColor: GROUND_SURFACE_RGB,
        opacity: ABOVE_GROUND_OPACITY,
        navigationConstraint: { type: "stay-above" },
      });
      (ground as Ground & { undergroundColor: unknown }).undergroundColor = GROUND_UNDERGROUND_RGB;
      const basemap = new Basemap({ baseLayers: [], title: "Site grid" });
      const siteLayer = new GraphicsLayer({ id: "site-grid", elevationInfo: { mode: "absolute-height" } });
      const modelLayers = layerSources.map(
        (source) =>
          new GraphicsLayer({
            id: `model-${source.key}`,
            title: `${source.discipline} — ${source.filename}`,
          }),
      );
      const markersLayer = new GraphicsLayer({ id: "issue-markers" });
      const map = new ArcgisMap({ basemap, ground });
      map.addMany([siteLayer, ...modelLayers, markersLayer]);
      for (const graphic of createSiteGrid(scene, bounds)) siteLayer.add(graphic);

      host.map = map;
      await withTimeout(host.viewOnReady(), 10000, "Waiting for scene view");
      if (disposed) return;
      view = host.view;
      viewRef.current = view;
      mapRef.current = map;
      groundRef.current = ground;
      markersRef.current = markersLayer;

      view.popupEnabled = false;
      const environment = view.environment as unknown as {
        atmosphereEnabled?: boolean;
        starsEnabled?: boolean;
      };
      environment.atmosphereEnabled = false;
      environment.starsEnabled = true;

      const pose = computeCameraPose(scene, bounds, {
        underground: undergroundRef.current,
        aspect: aspectOf(),
      });
      await withTimeout(
        view.goTo(cameraFromPose(pose), { animate: false }),
        10000,
        "Moving to scene camera",
      ).catch(() => undefined);
      if (disposed) return;

      // Camera readout (throttled with requestAnimationFrame).
      let pendingReadout: CameraReadout | null = null;
      const watchHandle = view.watch("camera", (camera) => {
        if (!view) return;
        pendingReadout = { heading: camera.heading, tilt: camera.tilt, zoom: view.zoom };
        if (frame) return;
        frame = window.requestAnimationFrame(() => {
          frame = 0;
          if (!disposed && pendingReadout) setCameraInfo(pendingReadout);
        });
      });
      handles.push(watchHandle as unknown as { remove: () => void });
      setViewTick((tick) => tick + 1);

      // Marker picking: click selects an issue, hover shows a pointer cursor.
      handles.push(
        view.on("click", (event) => {
          void view
            ?.hitTest(event, { include: [markersLayer] })
            .then((hit) => {
              const result = hit.results.find(
                (candidate) =>
                  "graphic" in candidate &&
                  candidate.graphic?.attributes &&
                  typeof candidate.graphic.attributes.issueId === "string",
              );
              if (result && "graphic" in result && result.graphic?.attributes?.issueId) {
                onSelectRef.current(String(result.graphic.attributes.issueId));
              }
            })
            .catch(() => undefined);
        }) as unknown as { remove: () => void },
      );

      let lastHoverCheck = 0;
      let hovering = false;
      handles.push(
        view.on("pointer-move", (event) => {
          const now = performance.now();
          if (now - lastHoverCheck < 70) return;
          lastHoverCheck = now;
          void view
            ?.hitTest(event, { include: [markersLayer] })
            .then((hit) => {
              if (disposed) return;
              const next = hit.results.some(
                (candidate) =>
                  "graphic" in candidate &&
                  candidate.graphic?.attributes &&
                  typeof candidate.graphic.attributes.issueId === "string",
              );
              if (next !== hovering) {
                hovering = next;
                host.style.cursor = next ? "pointer" : "default";
              }
            })
            .catch(() => undefined);
        }) as unknown as { remove: () => void },
      );

      if (sceneReady) {
        // GLB endpoints are intentionally unavailable (409) until the audit
        // succeeds, so layers are only streamed once the audit has completed.
        const originPoint = localToPoint(scene, 0, 0, 0);
        const entries: ModelLayerEntry[] = [];
        const failures: string[] = [];
        for (const [index, source] of layerSources.entries()) {
          if (disposed) return;
          try {
            const mesh = await withTimeout(
              meshUtils.createFromGLTF(originPoint, source.url, {
                vertexSpace: "local",
                unit: "meters",
              }),
              10000,
              `Loading ${source.filename}`,
            );
            if (disposed) return;
            for (const component of mesh.components ?? []) {
              component.material = {
                color: disciplineTintColor(source.discipline, 1),
                alphaMode: "opaque",
              };
            }
            const layer = modelLayers[index];
            layer.add(
              new Graphic({
                geometry: mesh,
                attributes: {
                  role: "model",
                  modelId: source.modelId,
                  discipline: source.discipline,
                },
              }),
            );
            entries.push({ source, layer, mesh });
          } catch (reason: unknown) {
            const message = reason instanceof Error ? reason.message : String(reason);
            const failure = `${source.filename}: ${message}`;
            failures.push(failure);
            console.warn(`[SceneViewer] Failed to load model layer: ${failure}`);
          }
        }
        if (disposed) return;

        if (entries.length === 0 && layerSources.length > 0) {
          throw new Error(failures[0] ?? "Model layers could not be loaded.");
        }
        layerEntriesRef.current = entries;
        if (failures.length > 0) {
          setLoadWarning(
            `${failures.length} of ${layerSources.length} model layer(s) failed to load — ${failures[0]}`,
          );
        }
        const currentView = view;
        await Promise.all(
          entries.map((entry) =>
            currentView
              ? withTimeout(
                  Promise.resolve().then(() => currentView.whenLayerView(entry.layer)),
                  3000,
                  `Waiting for ${entry.source.filename} layer view`,
                ).catch(() => undefined)
              : Promise.resolve(undefined),
          ),
        );
        if (disposed) return;
        applyLayerAppearance();
        setLayersTick((tick) => tick + 1);
      }
      setStatus("ready");
    })().catch((err: unknown) => {
      if (disposed) return;
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      setStatus("error");
    });

    return () => {
      disposed = true;
      if (frame) window.cancelAnimationFrame(frame);
      for (const handle of handles) {
        try {
          handle.remove();
        } catch {
          /* already removed */
        }
      }
      try {
        host.style.cursor = "default";
      } catch {
        /* element may be gone */
      }
      viewRef.current = null;
      mapRef.current = null;
      groundRef.current = null;
      markersRef.current = null;
      layerEntriesRef.current = [];
      highlightMapRef.current = new Map();
    };
    // The canvas is keyed per audit; `sceneReady` flips once when the audit
    // succeeds and rebuilds the view with the per-model GLB layers.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [retryKey, audit.id, sceneReady, layerSources]);

  /* ---------------------------------------------------------------- */
  /* Discipline visibility / opacity                                   */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    applyLayerAppearance();
  }, [disciplineVisible, disciplineOpacity, layersTick, viewTick, applyLayerAppearance]);

  /* ---------------------------------------------------------------- */
  /* Ground opacity                                                    */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const ground = groundRef.current;
    if (!ground) return;
    ground.opacity = clamp(groundOpacity / 100, 0, 1);
  }, [groundOpacity, viewTick]);

  /* ---------------------------------------------------------------- */
  /* Camera flights (underground toggle + reset)                       */
  /* ---------------------------------------------------------------- */
  const flyToMode = useCallback(
    async (nextUnderground: boolean, animate: boolean) => {
      const view = viewRef.current;
      const ground = groundRef.current;
      const host = hostRef.current;
      if (!view || !ground || !host) return;
      const rect = host.getBoundingClientRect();
      const pose = computeCameraPose(scene, bounds, {
        underground: nextUnderground,
        aspect: rect.width / Math.max(rect.height, 1),
      });
      const options = animate ? { animate: true, duration: 900 } : { animate: false };
      if (nextUnderground) {
        ground.navigationConstraint = { type: "none" };
        await view.goTo(cameraFromPose(pose), options).catch(() => undefined);
      } else {
        await view.goTo(cameraFromPose(pose), options).catch(() => undefined);
        if (!undergroundRef.current) ground.navigationConstraint = { type: "stay-above" };
      }
    },
    [bounds, scene],
  );

  const handleUndergroundChange = (next: boolean) => {
    if (next === undergroundRef.current) return;
    undergroundRef.current = next;
    setUnderground(next);
    const nextOpacity = next ? UNDERGROUND_GROUND_OPACITY * 100 : ABOVE_GROUND_OPACITY * 100;
    opacityRef.current = nextOpacity;
    setGroundOpacity(nextOpacity);
    if (viewRef.current && groundRef.current) {
      void flyToMode(next, true);
    }
  };

  const handleResetView = () => {
    const next = false;
    undergroundRef.current = next;
    setUnderground(next);
    opacityRef.current = ABOVE_GROUND_OPACITY * 100;
    setGroundOpacity(ABOVE_GROUND_OPACITY * 100);
    if (viewRef.current && groundRef.current) {
      void flyToMode(next, true);
    }
  };

  const toggleDiscipline = (discipline: Discipline, visible: boolean) => {
    setDisciplineVisible((current) => ({ ...current, [discipline]: visible }));
  };

  const changeDisciplineOpacity = (discipline: Discipline, value: number) => {
    setDisciplineOpacity((current) => ({ ...current, [discipline]: value }));
  };

  /* ---------------------------------------------------------------- */
  /* Issue markers                                                     */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const layer = markersRef.current;
    if (!layer) return;
    layer.removeAll();
    if (!markersVisible) return;
    const stackByLocation = new globalThis.Map<string, number>();
    const ordered = [...issues].sort((a, b) => {
      if (a.id === selectedIssueId) return 1;
      if (b.id === selectedIssueId) return -1;
      return 0;
    });
    for (const issue of ordered) {
      if (!issue.location) continue;
      const key = `${issue.location.x.toFixed(2)}:${issue.location.y.toFixed(2)}:${issue.location.z.toFixed(2)}`;
      const stackIndex = stackByLocation.get(key) ?? 0;
      stackByLocation.set(key, stackIndex + 1);
      layer.add(
        new Graphic({
          geometry: localToPoint(scene, issue.location.x, issue.location.y, issue.location.z),
          symbol: createMarkerSymbol(issue.severity, issue.id === selectedIssueId, stackIndex),
          attributes: { issueId: issue.id, severity: issue.severity },
        }),
      );
    }
  }, [issues, markersVisible, selectedIssueId, scene, viewTick]);

  /* ---------------------------------------------------------------- */
  /* Element highlight (selected issue -> mesh component, all layers)  */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const highlights = new Map<MeshComponent, string>();
    if (selectedIssueId) {
      const issue = issues.find((candidate) => candidate.id === selectedIssueId);
      if (issue) {
        const paint = (globalId: string | null, color: string) => {
          if (!globalId) return;
          // Highlight every matching component across all loaded layers so
          // federated models sharing a GlobalId light up consistently.
          for (const entry of layerEntriesRef.current) {
            for (const component of entry.mesh.components ?? []) {
              if (component.name === globalId && !highlights.has(component)) {
                highlights.set(component, color);
              }
            }
          }
        };
        paint(issue.ifc_global_id, ELEMENT_HIGHLIGHT_COLOR);
        paint(issue.related_global_id, RELATED_HIGHLIGHT_COLOR);
      }
    }
    highlightMapRef.current = highlights;
    applyLayerAppearance();
  }, [issues, selectedIssueId, layersTick, viewTick, applyLayerAppearance]);

  const hasRealCoordinates = models.length > 0 && models.every(hasValidCoordinates);
  const coordinateSystems = [
    ...new Set(
      models
        .map((model) => model.geolocation?.normalized_crs)
        .filter((crs): crs is string => typeof crs === "string" && crs.length > 0),
    ),
  ];
  const originLabel = hasRealCoordinates
    ? "Georeferenced"
    : "Local Origin (Un-georeferenced)";
  const glbNodes = audit.summary.glb?.node_count ?? audit.summary.elements.length;
  const modelCount = Math.max(models.length, 1);
  const visibleDisciplineCount = availableDisciplines.filter(
    (discipline) => disciplineVisible[discipline] ?? true,
  ).length;
  const pending = audit.status === "queued" || audit.status === "running";

  return (
    <div className={`scene-shell${underground ? " is-underground" : ""}`}>
      <arcgis-scene
        key={retryKey}
        ref={hostRef}
        class="scene-canvas"
        aria-label={`3D scene of ${audit.name}`}
      />

      <div className={`scene-hud scene-context${hasRealCoordinates ? "" : " is-local-origin"}`}>
        <span>{originLabel}</span>
        {hasRealCoordinates && coordinateSystems.length > 0 ? (
          <code>{coordinateSystems.join(" · ")}</code>
        ) : null}
        <span className="scene-context-tag">
          {modelCount} {modelCount === 1 ? "model" : "models"} · {audit.summary.ifc_schema} · {glbNodes} elements
        </span>
        {loadWarning ? (
          <div className="scene-warning" role="status">
            <calcite-icon icon="exclamation-mark-triangle" scale="s" />
            <span>{loadWarning}</span>
          </div>
        ) : null}
      </div>

      {/* Top-right: layers + view controls */}
      <div className="scene-hud scene-controls" role="group" aria-label="Scene view controls">
        {layerSources.length > 0 ? (
          <div className="scene-layers">
            <button
              type="button"
              className="scene-layers-toggle"
              aria-expanded={layersOpen}
              aria-controls="scene-layers-panel"
              onClick={() => setLayersOpen((open) => !open)}
            >
              <span className="scene-control-label">
                <calcite-icon icon="layers" scale="s" />
                Layers
              </span>
              <span className="scene-layers-summary">
                {visibleDisciplineCount}/{availableDisciplines.length} visible
                <calcite-icon icon={layersOpen ? "chevron-up" : "chevron-down"} scale="s" />
              </span>
            </button>
            {layersOpen ? (
              <div className="scene-layers-panel" id="scene-layers-panel">
                {availableDisciplines.map((discipline) => {
                  const visible = disciplineVisible[discipline] ?? true;
                  const opacity = disciplineOpacity[discipline] ?? 100;
                  const members = layerSources.filter(
                    (source) => source.discipline === discipline,
                  );
                  const memberLabel =
                    members.length > 1
                      ? `${members.length} models`
                      : (members[0]?.filename ?? "");
                  return (
                    <div
                      className={`scene-layer-row${visible ? "" : " is-hidden"}`}
                      key={discipline}
                    >
                      <div className="scene-layer-head">
                        <label className="scene-layer-check">
                          <input
                            type="checkbox"
                            checked={visible}
                            onChange={(event) => toggleDiscipline(discipline, event.target.checked)}
                          />
                          <i
                            className="scene-layer-swatch"
                            style={{ background: DISCIPLINE_TINTS[discipline].hex }}
                            aria-hidden="true"
                          />
                          <span className="scene-layer-name">
                            {discipline}
                            <em>{DISCIPLINE_LABELS[discipline]}</em>
                          </span>
                        </label>
                        <span className="scene-layer-value">{Math.round(opacity)}%</span>
                      </div>
                      {memberLabel ? (
                        <div
                          className="scene-layer-files"
                          title={members.map((member) => member.filename).join(", ")}
                        >
                          {memberLabel}
                        </div>
                      ) : null}
                      <input
                        type="range"
                        min={0}
                        max={100}
                        step={5}
                        value={Math.round(opacity)}
                        disabled={!visible}
                        aria-label={`${discipline} layer opacity`}
                        className="range-input"
                        style={{ ["--range-progress" as string]: `${Math.round(opacity)}%` }}
                        onChange={(event) =>
                          changeDisciplineOpacity(discipline, Number(event.target.value))
                        }
                      />
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="scene-control-toggle">
          <div className="scene-control-copy">
            <span className="scene-control-label">
              <calcite-icon icon={underground ? "view-hide" : "view-visible"} scale="s" />
              Underground view
            </span>
            <span className="scene-control-hint">Inspect foundations below the ground plane</span>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={underground}
            aria-label="Toggle underground view"
            className={`toggle${underground ? " is-on" : ""}`}
            onClick={() => handleUndergroundChange(!underground)}
          >
            <span className="toggle-thumb" />
          </button>
        </div>
        <div className="scene-control-opacity">
          <div className="scene-control-row">
            <span className="scene-control-label">Ground opacity</span>
            <span className="scene-control-value">{Math.round(groundOpacity)}%</span>
          </div>
          <input
            type="range"
            min={0}
            max={100}
            step={5}
            value={Math.round(groundOpacity)}
            aria-label="Ground opacity"
            className="range-input"
            style={{ ["--range-progress" as string]: `${Math.round(groundOpacity)}%` }}
            onChange={(event) => setGroundOpacity(Number(event.target.value))}
          />
        </div>
        <button
          type="button"
          className="scene-reset"
          aria-pressed={markersVisible}
          onClick={() => setMarkersVisible((visible) => !visible)}
        >
          <calcite-icon icon={markersVisible ? "view-visible" : "view-hide"} scale="s" />
          {markersVisible ? "Hide issue markers" : "Show issue markers"}
        </button>
        <button type="button" className="scene-reset" onClick={handleResetView}>
          <calcite-icon icon="reset" scale="s" />
          Reset view
        </button>
      </div>

      {/* Bottom-left: severity legend */}
      <div className="scene-hud scene-legend" aria-label="Marker severity legend">
        {SEVERITY_LEGEND.map((level) => (
          <span className="legend-item" key={level} title={`Severity ${level} — ${severityLabel(level)}`}>
            <i className="legend-dot" style={{ background: severityHex(level) }} />
            <span className="legend-code">S{level}</span>
            <span className="legend-label">{severityLabel(level)}</span>
          </span>
        ))}
      </div>

      {/* Bottom-right: camera readout */}
      <div className="scene-hud scene-readout" aria-hidden={!cameraInfo}>
        {cameraInfo ? (
          <>
            <span>HDG {Math.round(((cameraInfo.heading % 360) + 360) % 360)}°</span>
            <span>TILT {Math.round(cameraInfo.tilt)}°</span>
            <span>Z {cameraInfo.zoom.toFixed(1)}</span>
          </>
        ) : (
          <span>Drag to orbit · Scroll to zoom</span>
        )}
      </div>

      {underground && status === "ready" && !pending ? (
        <div className="scene-underground-flag">
          <calcite-icon icon="view-hide" scale="s" />
          Below ground plane
        </div>
      ) : null}

      {pending ? (
        <div className="scene-overlay is-pending" role="status" aria-live="polite">
          <div className="scene-overlay-card">
            <calcite-loader inline scale="m" />
            <div>
              <div className="scene-overlay-title">
                {audit.status === "queued" ? "Audit queued" : "Audit running"}
              </div>
              <div className="scene-overlay-text">
                {audit.stage
                  ? `${audit.stage} · ${audit.progress}% — 3D layers will load when the audit completes.`
                  : "3D layers will load when the audit completes."}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {status === "loading" && sceneReady ? (
        <div className="scene-overlay" role="status" aria-live="polite">
          <div className="scene-overlay-card">
            <calcite-loader inline scale="m" />
            <div>
              <div className="scene-overlay-title">Building the 3D scene</div>
              <div className="scene-overlay-text">
                Streaming {layerSources.length > 1 ? `${layerSources.length} discipline GLB layers` : "the GUID-named GLB model"}…
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {audit.status === "failed" && status !== "error" ? (
        <div className="scene-overlay is-failed" role="alert">
          <div className="scene-overlay-card is-error">
            <calcite-icon icon="exclamation-mark-triangle" scale="l" />
            <div>
              <div className="scene-overlay-title">Audit failed</div>
              <div className="scene-overlay-text">
                {audit.error_message ?? "No 3D scene is available for this audit."}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {status === "error" ? (
        <div className="scene-overlay" role="alert">
          <div className="scene-overlay-card is-error">
            <calcite-icon icon="exclamation-mark-triangle" scale="l" />
            <div>
              <div className="scene-overlay-title">3D scene could not be loaded</div>
              <div className="scene-overlay-text">{error ?? "Unexpected error while preparing the scene."}</div>
              <button type="button" className="scene-retry" onClick={() => setRetryKey((key) => key + 1)}>
                <calcite-icon icon="refresh" scale="s" />
                Retry
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** Public entry point: a stable wrapper that remounts the canvas per audit. */
export default function SceneViewer(props: SceneViewerProps) {
  return <SceneCanvas key={props.audit.id} {...props} />;
}
