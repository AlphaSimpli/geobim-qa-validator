/**
 * Pure helpers behind the ArcGIS SceneView: local ENU <-> WGS84 conversion,
 * camera framing, issue markers and the procedural site grid.
 *
 * IFC geometry is expressed in local metres (X east, Y north, Z up) around
 * the site origin kept in `audit.summary.scene`. ArcGIS renders in WGS84
 * degrees, so every local point is converted with a local ellipsoid tangent
 * approximation that is accurate to millimetres across a building site.
 */
import Graphic from "@arcgis/core/Graphic.js";
import Point from "@arcgis/core/geometry/Point.js";
import Polyline from "@arcgis/core/geometry/Polyline.js";
import IconSymbol3DLayer from "@arcgis/core/symbols/IconSymbol3DLayer.js";
import LineSymbol3D from "@arcgis/core/symbols/LineSymbol3D.js";
import LineSymbol3DLayer from "@arcgis/core/symbols/LineSymbol3DLayer.js";
import PointSymbol3D from "@arcgis/core/symbols/PointSymbol3D.js";
import type { Bounds, Discipline, SceneInfo } from "../types/api";

const DEG = Math.PI / 180;
const WGS84_A = 6_378_137;
const WGS84_E2 = 6.69437999014e-3;

export const FALLBACK_SCENE: SceneInfo = {
  origin_lon: 2.3522,
  origin_lat: 48.8566,
  origin_z: 0,
  origin_label: "Model origin",
  unit: "meters",
  up_axis: "Z",
};

export const FALLBACK_BOUNDS: Bounds = { min: [-3, -3, -1.5], max: [3, 3, 3] };

export const VIEW_HEADING = 330;
export const ABOVE_TILT = 58;
export const UNDERGROUND_TILT = 116;
export const CAMERA_FOV = 42;
export const CAMERA_MARGIN = 1.5;

export const SEVERITY_RGB: Record<number, [number, number, number]> = {
  5: [248, 113, 113],
  4: [251, 146, 60],
  3: [251, 191, 36],
  2: [56, 189, 248],
  1: [148, 163, 184],
};

export const SEVERITY_HEX: Record<number, string> = {
  5: "#f87171",
  4: "#fb923c",
  3: "#fbbf24",
  2: "#38bdf8",
  1: "#94a3b8",
};

/** Material colour applied to the selected issue's element. */
export const ELEMENT_HIGHLIGHT_COLOR = "#22d3ee";
/** Material colour applied to the related element of a clash. */
export const RELATED_HIGHLIGHT_COLOR = "#fb923c";

/**
 * Muted discipline tints. Kept deliberately low-saturation so red/orange
 * clash markers and the cyan/orange element highlights stay legible on top.
 */
export const DISCIPLINE_TINTS: Record<Discipline, { rgb: [number, number, number]; hex: string }> = {
  ARCH: { rgb: [130, 148, 170], hex: "#8294aa" },
  STR: { rgb: [86, 132, 184], hex: "#5684b8" },
  MEP: { rgb: [212, 160, 84], hex: "#d4a054" },
  SITE: { rgb: [138, 150, 96], hex: "#8a9660" },
  OTHER: { rgb: [160, 170, 182], hex: "#a0aab6" },
};

export function disciplineTintHex(discipline: Discipline): string {
  return (DISCIPLINE_TINTS[discipline] ?? DISCIPLINE_TINTS.OTHER).hex;
}

export function disciplineTintColor(
  discipline: Discipline,
  alpha = 1,
): [number, number, number, number] {
  const [r, g, b] = (DISCIPLINE_TINTS[discipline] ?? DISCIPLINE_TINTS.OTHER).rgb;
  return [r, g, b, clamp(alpha, 0, 1)];
}

export const GROUND_SURFACE_RGB: [number, number, number] = [13, 22, 34];
export const GROUND_UNDERGROUND_RGB: [number, number, number] = [24, 36, 54];
export const GRID_RGB: [number, number, number] = [56, 189, 248];

export const ABOVE_GROUND_OPACITY = 1;
export const UNDERGROUND_GROUND_OPACITY = 0.35;

export function severityRgb(severity: number): [number, number, number] {
  return SEVERITY_RGB[severity] ?? SEVERITY_RGB[3];
}

export function severityHex(severity: number): string {
  return SEVERITY_HEX[severity] ?? SEVERITY_HEX[3];
}

export function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

export interface LonLat {
  longitude: number;
  latitude: number;
}

/** Convert local east/north metres to WGS84 degrees around the site origin. */
export function localToLonLat(scene: SceneInfo, east: number, north: number): LonLat {
  const phi = scene.origin_lat * DEG;
  const w = Math.sqrt(1 - WGS84_E2 * Math.sin(phi) ** 2);
  const primeVertical = WGS84_A / w;
  const meridional = (WGS84_A * (1 - WGS84_E2)) / w ** 3;
  return {
    longitude: scene.origin_lon + east / (primeVertical * Math.cos(phi)) / DEG,
    latitude: scene.origin_lat + north / meridional / DEG,
  };
}

export function localToPoint(scene: SceneInfo, east: number, north: number, up: number): Point {
  const { longitude, latitude } = localToLonLat(scene, east, north);
  return new Point({ longitude, latitude, z: scene.origin_z + up });
}

export interface ModelSize {
  min: [number, number, number];
  max: [number, number, number];
  center: [number, number, number];
  size: [number, number, number];
  radius: number;
}

function asTriple(values: number[] | null | undefined, fallback: [number, number, number]): [number, number, number] {
  if (!Array.isArray(values) || values.length < 3) return fallback;
  const parsed = values.slice(0, 3).map((value) => Number(value));
  return parsed.every((value) => Number.isFinite(value)) ? [parsed[0], parsed[1], parsed[2]] : fallback;
}

/** Normalise model bounds (local metres) with safe fallbacks. */
export function modelSize(bounds: Bounds | null | undefined): ModelSize {
  const fallbackMin: [number, number, number] = [-3, -3, -1.5];
  const fallbackMax: [number, number, number] = [3, 3, 3];
  const rawMin = asTriple(bounds?.min, fallbackMin);
  const rawMax = asTriple(bounds?.max, fallbackMax);
  const min: [number, number, number] = [0, 0, 0];
  const max: [number, number, number] = [0, 0, 0];
  for (let axis = 0; axis < 3; axis += 1) {
    min[axis] = Math.min(rawMin[axis], rawMax[axis]);
    max[axis] = Math.max(rawMin[axis], rawMax[axis]);
    if (max[axis] - min[axis] < 0.5) {
      const mid = (min[axis] + max[axis]) / 2;
      min[axis] = mid - 0.5;
      max[axis] = mid + 0.5;
    }
  }
  const size: [number, number, number] = [max[0] - min[0], max[1] - min[1], max[2] - min[2]];
  const center: [number, number, number] = [
    (min[0] + max[0]) / 2,
    (min[1] + max[1]) / 2,
    (min[2] + max[2]) / 2,
  ];
  const radius = Math.max(1.2, 0.5 * Math.hypot(size[0], size[1], size[2]));
  return { min, max, center, size, radius };
}

export interface CameraPose {
  longitude: number;
  latitude: number;
  z: number;
  heading: number;
  tilt: number;
  fov: number;
}

/**
 * Frame the model with a sphere-fit camera. `aspect` is the viewport
 * width/height ratio so narrow layouts back the camera off horizontally.
 */
export function computeCameraPose(
  scene: SceneInfo,
  bounds: Bounds | null | undefined,
  options: { underground: boolean; aspect: number; heading?: number },
): CameraPose {
  const model = modelSize(bounds);
  const aspect = clamp(Number.isFinite(options.aspect) && options.aspect > 0 ? options.aspect : 1.6, 0.55, 4);
  const verticalHalf = (CAMERA_FOV / 2) * DEG;
  const horizontalHalf = Math.atan(Math.tan(verticalHalf) * aspect);
  const distance =
    Math.max(model.radius / Math.sin(verticalHalf), model.radius / Math.sin(horizontalHalf)) * CAMERA_MARGIN;
  const heading = options.heading ?? VIEW_HEADING;
  const tilt = options.underground ? UNDERGROUND_TILT : ABOVE_TILT;
  const tiltRad = tilt * DEG;
  const headingRad = heading * DEG;
  const targetUp = options.underground ? model.center[2] - 0.15 * model.size[2] : model.center[2];
  const horizontal = distance * Math.sin(tiltRad);
  const east = model.center[0] - horizontal * Math.sin(headingRad);
  const north = model.center[1] - horizontal * Math.cos(headingRad);
  const up = targetUp + distance * Math.cos(tiltRad);
  const { longitude, latitude } = localToLonLat(scene, east, north);
  return {
    longitude,
    latitude,
    z: scene.origin_z + up,
    heading,
    tilt,
    fov: CAMERA_FOV,
  };
}

/** Create a 3D point symbol for an issue marker (size/outline change on selection). */
export function createMarkerSymbol(severity: number, selected: boolean, stackIndex = 0): PointSymbol3D {
  const [r, g, b] = severityRgb(severity);
  const main = new IconSymbol3DLayer({
    resource: { primitive: "circle" },
    size: selected ? 24 : 14,
    outline: { color: [255, 255, 255, selected ? 1 : 0.82], size: selected ? 2.4 : 1.2 },
    material: { color: [r, g, b, 1] },
  });
  const layers: IconSymbol3DLayer[] = [main];
  if (selected) {
    layers.push(
      new IconSymbol3DLayer({
        resource: { primitive: "circle" },
        size: 40,
        material: { color: [r, g, b, 0.22] },
      }),
    );
  }
  const symbol = new PointSymbol3D({ symbolLayers: layers });
  if (stackIndex > 0) {
    symbol.verticalOffset = { screenLength: stackIndex * 18 };
  }
  return symbol;
}

function roundStep(value: number): number {
  const exponent = Math.floor(Math.log10(value));
  const power = 10 ** exponent;
  const fraction = value / power;
  if (fraction <= 1) return power;
  if (fraction <= 2) return 2 * power;
  if (fraction <= 5) return 5 * power;
  return 10 * power;
}

/**
 * Procedural coordination grid drawn around the model footprint on the
 * ground plane. Keeps the scene legible at building scale without relying on
 * external tile services (works fully offline behind nginx).
 */
export function createSiteGrid(scene: SceneInfo, bounds: Bounds | null | undefined): Graphic[] {
  const model = modelSize(bounds);
  const extent = Math.max(model.size[0], model.size[1], 4);
  const step = roundStep(extent / 10);
  const pad = step * 2.4;
  const xStart = Math.floor((model.min[0] - pad) / step) * step;
  const xEnd = Math.ceil((model.max[0] + pad) / step) * step;
  const yStart = Math.floor((model.min[1] - pad) / step) * step;
  const yEnd = Math.ceil((model.max[1] + pad) / step) * step;
  const columns = Math.min(48, Math.round((xEnd - xStart) / step));
  const rows = Math.min(48, Math.round((yEnd - yStart) / step));

  const minor = new LineSymbol3D({
    symbolLayers: [new LineSymbol3DLayer({ size: 1, material: { color: [...GRID_RGB, 0.11] } })],
  });
  const major = new LineSymbol3D({
    symbolLayers: [new LineSymbol3DLayer({ size: 1.25, material: { color: [...GRID_RGB, 0.27] } })],
  });

  const z = scene.origin_z + 0.02;
  const graphics: Graphic[] = [];
  const addLine = (eastA: number, northA: number, eastB: number, northB: number, isMajor: boolean) => {
    const a = localToLonLat(scene, eastA, northA);
    const b = localToLonLat(scene, eastB, northB);
    graphics.push(
      new Graphic({
        geometry: new Polyline({
          paths: [
            [
              [a.longitude, a.latitude, z],
              [b.longitude, b.latitude, z],
            ],
          ],
          spatialReference: { wkid: 4326 },
        }),
        symbol: isMajor ? major : minor,
        attributes: { role: "site-grid" },
      }),
    );
  };

  for (let i = 0; i <= columns; i += 1) {
    const east = xStart + i * step;
    const isMajor = Math.round(east / step) % 5 === 0;
    addLine(east, yStart, east, yEnd, isMajor);
  }
  for (let j = 0; j <= rows; j += 1) {
    const north = yStart + j * step;
    const isMajor = Math.round(north / step) % 5 === 0;
    addLine(xStart, north, xEnd, north, isMajor);
  }
  return graphics;
}
