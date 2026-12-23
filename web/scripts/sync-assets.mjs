/**
 * Copies vendor runtime assets into public/ so the app is fully self-hosted
 * (no CDN dependency at runtime, works offline behind nginx):
 *   - @arcgis/core/assets              -> public/arcgis-assets
 *   - @arcgis/map-components/dist/cdn  -> public/arcgis-map-assets
 *   - @esri/calcite-components/dist/cdn/assets -> public/calcite-assets
 *
 * Runs automatically via npm predev / prebuild. Idempotent: a target is only
 * re-copied when the installed package version changes (tracked in
 * public/.vendor-assets.json).
 */
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const nodeModules = join(root, "node_modules");
const publicDir = join(root, "public");
const manifestPath = join(publicDir, ".vendor-assets.json");

function versionOf(pkg) {
  try {
    return JSON.parse(readFileSync(join(nodeModules, pkg, "package.json"), "utf8")).version;
  } catch {
    return null;
  }
}

const targets = [
  {
    pkg: "@arcgis/core",
    from: join(nodeModules, "@arcgis/core/assets"),
    to: join(publicDir, "arcgis-assets"),
  },
  {
    pkg: "@arcgis/map-components",
    from: join(nodeModules, "@arcgis/map-components/dist/cdn"),
    to: join(publicDir, "arcgis-map-assets"),
  },
  {
    pkg: "@esri/calcite-components",
    from: join(nodeModules, "@esri/calcite-components/dist/cdn/assets"),
    to: join(publicDir, "calcite-assets", "assets"),
    cleanTo: join(publicDir, "calcite-assets"),
  },
];

mkdirSync(publicDir, { recursive: true });
let manifest = {};
try {
  manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
} catch {
  manifest = {};
}

let changed = false;
for (const { pkg, from, to, cleanTo } of targets) {
  const version = versionOf(pkg);
  if (!version) {
    console.error(`[sync-assets] Missing ${pkg} in node_modules — run npm install first.`);
    process.exit(1);
  }
  if (!existsSync(from)) {
    console.error(`[sync-assets] Missing asset source ${from}`);
    process.exit(1);
  }
  if (manifest[pkg] === version && existsSync(to)) continue;
  rmSync(cleanTo ?? to, { recursive: true, force: true });
  mkdirSync(dirname(to), { recursive: true });
  cpSync(from, to, { recursive: true });
  manifest[pkg] = version;
  changed = true;
  console.log(`[sync-assets] Copied ${pkg}@${version} -> ${to.slice(root.length + 1)}`);
}

if (changed) {
  writeFileSync(manifestPath, JSON.stringify(manifest, null, 2));
  console.log("[sync-assets] Vendor assets updated.");
} else {
  console.log("[sync-assets] Vendor assets already in sync.");
}
