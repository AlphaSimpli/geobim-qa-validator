import { useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import esriConfig from "@arcgis/core/config.js";
import Camera from "@arcgis/core/Camera.js";
import Basemap from "@arcgis/core/Basemap.js";
import Graphic from "@arcgis/core/Graphic.js";
import Ground from "@arcgis/core/Ground.js";
import Map from "@arcgis/core/Map.js";
import Point from "@arcgis/core/geometry/Point.js";
import Polyline from "@arcgis/core/geometry/Polyline.js";
import * as meshUtils from "@arcgis/core/geometry/support/meshUtils.js";
import GraphicsLayer from "@arcgis/core/layers/GraphicsLayer.js";
import IconSymbol3DLayer from "@arcgis/core/symbols/IconSymbol3DLayer.js";
import LineSymbol3D from "@arcgis/core/symbols/LineSymbol3D.js";
import LineSymbol3DLayer from "@arcgis/core/symbols/LineSymbol3DLayer.js";
import PointSymbol3D from "@arcgis/core/symbols/PointSymbol3D.js";
import { setAssetPath as setMapAssetPath } from "@arcgis/map-components";
import "@arcgis/map-components/components/arcgis-scene";
import type { ArcgisScene } from "@arcgis/map-components/components/arcgis-scene/customElement";

setMapAssetPath(`${window.location.origin}/arcgis-map-assets`);
esriConfig.assetsPath = "/arcgis-assets";

const params = new URLSearchParams(window.location.search);
const AUDIT_ID = params.get("audit") ?? "";
const MODE = params.get("mode") ?? "above";

const ORIGIN = { lon: 2.3522, lat: 48.8566, z: 0 };
const DEG = Math.PI / 180;
const A = 6378137;
const E2 = 6.69437999014e-3;

function localToLonLat(dx: number, dy: number): { longitude: number; latitude: number } {
  const phi = ORIGIN.lat * DEG;
  const w = Math.sqrt(1 - E2 * Math.sin(phi) ** 2);
  const N = A / w;
  const M = (A * (1 - E2)) / w ** 3;
  return {
    longitude: ORIGIN.lon + dx / (N * Math.cos(phi)) / DEG,
    latitude: ORIGIN.lat + dy / M / DEG,
  };
}

function localToPoint(dx: number, dy: number, dz: number): Point {
  return new Point({ ...localToLonLat(dx, dy), z: ORIGIN.z + dz });
}

function pose(bounds: { min: number[]; max: number[] }, underground: boolean, aspect: number) {
  const cx = (bounds.min[0] + bounds.max[0]) / 2;
  const cy = (bounds.min[1] + bounds.max[1]) / 2;
  const cz = (bounds.min[2] + bounds.max[2]) / 2;
  const radius = Math.max(
    1.5,
    0.5 * Math.hypot(bounds.max[0] - bounds.min[0], bounds.max[1] - bounds.min[1], bounds.max[2] - bounds.min[2]),
  );
  const fov = 42;
  const vHalf = (fov / 2) * DEG;
  const hHalf = Math.atan(Math.tan(vHalf) * Math.max(aspect, 0.6));
  const distance = Math.max(radius / Math.sin(vHalf), radius / Math.sin(hHalf)) * 1.5;
  const heading = 330;
  const tilt = underground ? 116 : 58;
  const targetZ = underground ? cz - 0.15 * (bounds.max[2] - bounds.min[2]) : cz;
  const tiltRad = tilt * DEG;
  const headingRad = heading * DEG;
  const back = distance * Math.sin(tiltRad);
  const east = -back * Math.sin(headingRad);
  const north = -back * Math.cos(headingRad);
  const up = distance * Math.cos(tiltRad);
  const pos = localToPoint(cx + east, cy + north, targetZ + up);
  return { position: pos, heading, tilt, fov, target: localToPoint(cx, cy, targetZ), distance, radius };
}

function Lab() {
  const ref = useRef<HTMLElement & ArcgisScene>(null);
  const under = MODE === "under";

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    let disposed = false;
    (async () => {
      const ground = new Ground({
        surfaceColor: [13, 22, 34],
        opacity: under ? 0.32 : 1,
        navigationConstraint: { type: under ? "none" : "stay-above" },
      });
      (ground as Ground & { undergroundColor: unknown }).undergroundColor = [32, 48, 68];
      const map = new Map({ basemap: new Basemap({ baseLayers: [], title: "None" }), ground });
      const markers = new GraphicsLayer({ id: "markers" });
      const meshes = new GraphicsLayer({ id: "meshes" });
      const site = new GraphicsLayer({ id: "site" });
      map.addMany([site, meshes, markers]);

      // Site grid on the ground plane.
      const min = [-0.2, 0, -1.7];
      const max = [6, 5.2, 3];
      const x0 = Math.floor(min[0] - 5);
      const x1 = Math.ceil(max[0] + 5);
      const y0 = Math.floor(min[1] - 5);
      const y1 = Math.ceil(max[1] + 5);
      const addLine = (a: [number, number], b: [number, number], major: boolean) => {
        const pa = localToPoint(a[0], a[1], 0.02);
        const pb = localToPoint(b[0], b[1], 0.02);
        site.add(
          new Graphic({
            geometry: new Polyline({
              paths: [
                [
                  [pa.longitude!, pa.latitude!, pa.z!],
                  [pb.longitude!, pb.latitude!, pb.z!],
                ],
              ],
              spatialReference: { wkid: 4326 },
            }),
            symbol: new LineSymbol3D({
              symbolLayers: [
                new LineSymbol3DLayer({
                  size: major ? 1.4 : 1,
                  material: { color: major ? [56, 189, 248, 0.3] : [56, 189, 248, 0.12] },
                }),
              ],
            }),
          }),
        );
      };
      for (let x = x0; x <= x1; x += 1) addLine([x, y0], [x, y1], x % 5 === 0);
      for (let y = y0; y <= y1; y += 1) addLine([x0, y], [x1, y], y % 5 === 0);

      el.map = map;
      await el.viewOnReady();
      if (disposed) return;
      const view = el.view;
      view.popupEnabled = false;
      (view.environment as unknown as { atmosphereEnabled?: boolean }).atmosphereEnabled = false;

      const rect = el.getBoundingClientRect();
      const aspect = rect.width / Math.max(rect.height, 1);
      const p = pose({ min, max }, under, aspect);
      await view.goTo(
        new Camera({ position: p.position, heading: p.heading, tilt: p.tilt }),
        { animate: false },
      );
      console.log("[lab] initial pose done; camera", JSON.stringify(view.camera.toJSON()).slice(0, 200));

      const origin = localToPoint(0, 0, 0);
      const mesh = await meshUtils.createFromGLTF(origin, `/api/v1/audits/${AUDIT_ID}/scene`, {
        vertexSpace: "local",
        unit: "meters",
      });
      if (disposed) return;
      meshes.add(new Graphic({ geometry: mesh }));
      const names = mesh.components?.map((c) => c.name) ?? [];
      console.log("[lab] mesh components", names.length);

      const markerDefs = [
        { x: 4.9581, y: 2.65, z: 2.855, color: [248, 113, 113], sev: 5, sel: true },
        { x: 2.9, y: 4.1, z: 2.2, color: [251, 191, 36], sev: 3, sel: false },
        { x: 1.2, y: 1.4, z: 0.4, color: [56, 189, 248], sev: 2, sel: false },
      ];
      for (const def of markerDefs) {
        markers.add(
          new Graphic({
            geometry: localToPoint(def.x, def.y, def.z),
            symbol: new PointSymbol3D({
              symbolLayers: [
                new IconSymbol3DLayer({
                  resource: { primitive: "circle" },
                  size: def.sel ? 26 : 16,
                  outline: { color: [255, 255, 255, def.sel ? 1 : 0.85], size: def.sel ? 2 : 1.2 },
                  material: { color: def.color },
                }),
              ],
            }),
            attributes: { sev: def.sev },
          }),
        );
      }
      await view.goTo(p, { animate: false });
      console.log("[lab] final zoom", view.zoom.toFixed(2), "cameraZ", (view.camera.position.z ?? 0).toFixed(2));
      (window as unknown as Record<string, unknown>).__lab = { view, mesh, markers, map, el, ground };
    })().catch((err) => console.error("[lab] ERROR", err));
    return () => {
      disposed = true;
      const el2 = el;
      try {
        el2?.view?.destroy();
      } catch {
        /* noop */
      }
    };
  }, [under]);

  return <arcgis-scene ref={ref} style={{ width: "100%", height: "100%" }} />;
}

createRoot(document.getElementById("root")!).render(<Lab />);
