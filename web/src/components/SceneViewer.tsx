import { useCallback, useEffect, useRef, useState } from "react";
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
import { auditSceneUrl } from "../api/client";
import { severityLabel } from "../lib/format";
import {
  ABOVE_GROUND_OPACITY,
  computeCameraPose,
  createMarkerSymbol,
  createSiteGrid,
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
import type { AuditRun, Issue, SceneInfo } from "../types/api";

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

const SEVERITY_LEGEND = [5, 4, 3, 2, 1];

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

interface MaterialBackup {
  component: MeshComponent;
  material: MeshComponent["material"];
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
  const meshRef = useRef<Mesh | null>(null);
  const materialBackupsRef = useRef<MaterialBackup[]>([]);
  const onSelectRef = useRef(onSelectIssue);

  const scene: SceneInfo = audit.summary.scene ?? FALLBACK_SCENE;
  const bounds = audit.summary.model_bounds ?? null;
  const sceneUrl = audit.urls.model_glb ?? auditSceneUrl(audit.id);

  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<string | null>(null);
  const [viewTick, setViewTick] = useState(0);
  const [meshTick, setMeshTick] = useState(0);
  const [retryKey, setRetryKey] = useState(0);
  const [underground, setUnderground] = useState(false);
  const [groundOpacity, setGroundOpacity] = useState(ABOVE_GROUND_OPACITY * 100);
  const [cameraInfo, setCameraInfo] = useState<CameraReadout | null>(null);

  // Latest callbacks/state for imperative ArcGIS handlers.
  const undergroundRef = useRef(underground);
  undergroundRef.current = underground;
  const opacityRef = useRef(groundOpacity);
  opacityRef.current = groundOpacity;

  useEffect(() => {
    onSelectRef.current = onSelectIssue;
  }, [onSelectIssue]);

  /* ---------------------------------------------------------------- */
  /* Mount: build map, grid, camera, GLB mesh                          */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    let frame = 0;
    let view: SceneView | null = null;
    const handles: Array<{ remove: () => void }> = [];

    setStatus("loading");
    setError(null);
    setCameraInfo(null);
    meshRef.current = null;
    materialBackupsRef.current = [];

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
      const meshLayer = new GraphicsLayer({ id: "model-mesh" });
      const markersLayer = new GraphicsLayer({ id: "issue-markers" });
      const map = new ArcgisMap({ basemap, ground });
      map.addMany([siteLayer, meshLayer, markersLayer]);
      for (const graphic of createSiteGrid(scene, bounds)) siteLayer.add(graphic);

      host.map = map;
      await host.viewOnReady();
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
      await view.goTo(cameraFromPose(pose), { animate: false }).catch(() => undefined);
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

      // Stream the GUID-named GLB and place it at the site origin.
      const originPoint = localToPoint(scene, 0, 0, 0);
      const mesh = await meshUtils.createFromGLTF(originPoint, sceneUrl, {
        vertexSpace: "local",
        unit: "meters",
      });
      if (disposed) return;
      meshRef.current = mesh;
      meshLayer.add(new Graphic({ geometry: mesh, attributes: { role: "model" } }));
      await view.whenLayerView(meshLayer).catch(() => undefined);
      if (disposed) return;
      setMeshTick((tick) => tick + 1);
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
      const activeView = view ?? viewRef.current;
      try {
        if (activeView && !activeView.destroyed) activeView.destroy();
      } catch {
        /* map component may have destroyed the view on disconnect */
      }
      viewRef.current = null;
      mapRef.current = null;
      groundRef.current = null;
      markersRef.current = null;
      meshRef.current = null;
      materialBackupsRef.current = [];
    };
    // The canvas is keyed per audit; retryKey forces a clean re-initialisation.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [retryKey, audit.id, sceneUrl]);

  /* ---------------------------------------------------------------- */
  /* Ground opacity                                                    */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const ground = groundRef.current;
    if (!ground) return;
    ground.opacity = Math.min(1, Math.max(0, groundOpacity / 100));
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

  /* ---------------------------------------------------------------- */
  /* Issue markers                                                     */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const layer = markersRef.current;
    if (!layer) return;
    layer.removeAll();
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
  }, [issues, selectedIssueId, scene, viewTick]);

  /* ---------------------------------------------------------------- */
  /* Element highlight (selected issue -> mesh component)              */
  /* ---------------------------------------------------------------- */
  useEffect(() => {
    const mesh = meshRef.current;
    const backups = materialBackupsRef.current;
    for (const backup of backups) {
      backup.component.material = backup.material;
    }
    materialBackupsRef.current = [];
    if (!mesh || !selectedIssueId) return;
    const issue = issues.find((candidate) => candidate.id === selectedIssueId);
    if (!issue) return;
    const components = mesh.components ?? [];
    const paint = (globalId: string | null, color: string) => {
      if (!globalId) return;
      const component = components.find(
        (candidate: MeshComponent) =>
          candidate.name === globalId &&
          !materialBackupsRef.current.some((backup) => backup.component === candidate),
      );
      if (!component) return;
      const original = component.material ?? null;
      materialBackupsRef.current.push({ component, material: original });
      component.material = { ...(original ?? {}), color, roughness: 0.4, metallic: 0.1 };
    };
    paint(issue.ifc_global_id, ELEMENT_HIGHLIGHT_COLOR);
    paint(issue.related_global_id, RELATED_HIGHLIGHT_COLOR);
  }, [issues, selectedIssueId, meshTick, viewTick]);

  const originLabel = scene.origin_label || "Site origin";
  const latText = `${Math.abs(scene.origin_lat).toFixed(4)}° ${scene.origin_lat >= 0 ? "N" : "S"}`;
  const lonText = `${Math.abs(scene.origin_lon).toFixed(4)}° ${scene.origin_lon >= 0 ? "E" : "W"}`;
  const glbNodes = audit.summary.glb?.node_count ?? audit.summary.elements.length;

  return (
    <div className={`scene-shell${underground ? " is-underground" : ""}`}>
      <arcgis-scene
        key={retryKey}
        ref={hostRef}
        class="scene-canvas"
        aria-label={`3D scene of ${audit.original_filename}`}
      />

      {/* Top-left: model / site context */}
      <div className="scene-hud scene-context">
        <div className="scene-context-kicker">
          <calcite-icon icon="cube" scale="s" />
          <span>3D coordination view</span>
        </div>
        <div className="scene-context-title" title={audit.original_filename}>
          {audit.original_filename}
        </div>
        <div className="scene-context-meta">
          <span className="scene-context-site">
            <calcite-icon icon="map-pin" scale="s" />
            {originLabel}
          </span>
          <span className="scene-context-coords">
            {latText} · {lonText}
          </span>
          <span className="scene-context-tag">
            {audit.summary.ifc_schema} · {glbNodes} elements
          </span>
        </div>
      </div>

      {/* Top-right: view controls */}
      <div className="scene-hud scene-controls" role="group" aria-label="Scene view controls">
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

      {underground && status === "ready" ? (
        <div className="scene-underground-flag">
          <calcite-icon icon="view-hide" scale="s" />
          Below ground plane
        </div>
      ) : null}

      {status === "loading" ? (
        <div className="scene-overlay" role="status" aria-live="polite">
          <div className="scene-overlay-card">
            <calcite-loader inline scale="m" />
            <div>
              <div className="scene-overlay-title">Building the 3D scene</div>
              <div className="scene-overlay-text">Streaming the GUID-named GLB model…</div>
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
