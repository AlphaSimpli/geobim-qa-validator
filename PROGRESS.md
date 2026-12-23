# GeoBIM QA Validator Progress

## Phase 1 — Fixtures & Core Python QA Engine

**DONE.** Deterministic IFC fixtures and the IDS/scoring/clash Python QA engine are implemented.
Live samples include the compliant and demo buildings. Host pytest currently has `51 passed, 2 skipped`;
the skips are the unset `TEST_DATABASE_URL` Postgres test and unavailable host `IfcConvert` test.

## Phase 2 — DB, SeaweedFS S3 Adapter, FastAPI & RQ Worker

**DONE pending live-only checks in CI.** SQLAlchemy/Alembic, SeaweedFS S3 adapter, FastAPI routes,
and RQ worker are implemented and have been live-verified in Docker: Alembic migration
`20261220_0001`, SeaweedFS bucket `geobim-qa`, RQ queue `geobim-audits`, and health/audit endpoints
passed as reported.

## Phase 3 — Docker Compose, `IfcConvert` & Seed Script

**DONE pending an automated Compose boot.** The six-service Compose stack, `.env.example`, SeaweedFS
configuration, samples mount, Alembic startup, and worker healthcheck are implemented. Live Docker
verification reported `IfcConvert 0.9.0post1+b5e509b`, and `docker compose config --quiet` passes.
Sample seeding/generation remains a separate script rather than a Compose boot action.

## Phase 4 — React 19 + ArcGIS 5.2 + Calcite Frontend

**DONE.** React/ArcGIS/Calcite UI, dark styling, sample upload/demo controls, status polling,
bidirectional issue selection, issue review updates, BCF download, and SceneView GLB rendering are
implemented. Scene loading is gated to succeeded audits. Duplicate in-flight demo/upload submissions
are guarded. Final frontend gates pass or are recorded in [CI](.github/workflows/ci.yml).

## Phase 5 — CI, E2E Verification & Portfolio README

**DONE (CI/e2e live environment checks may remain external).** Added backend/frontend/Compose CI,
portfolio README, architecture Mermaid diagram, ADR summaries, quickstart, and live metrics.
CI supplies a PostgreSQL service for the PostgreSQL migration test; host IfcConvert availability remains
environment-dependent and should be reported rather than fabricated.

## Final verification

- `uv run --frozen ruff check .`: PASS
- `uv run --frozen ruff format --check .`: PASS
- `uv run --frozen pytest -v`: 51 passed, 2 skipped
- `npm run typecheck`: PASS
- `npm run lint`: PASS
- `npm run build`: PASS (ArcGIS chunk-size warnings only)
- `docker compose --env-file .env.example config --quiet`: PASS

Live pipeline metrics reported: compliant 12/12 IDS checks; demo 8/12 IDS checks / 8 issues;
32,148-byte, 13-node GLB with aligned `GlobalId` mesh names; local pipelines under 1 second on ARM64.

## Phase 2A — Federated Multi-Model Core, Georeferencing Engine & Migration

**DONE.** Backend-only federated coordination foundation implemented (no frontend changes in this phase).

- **Migration `20261221_0002_federated_models_and_georef`** (reversible, verified upgrade/downgrade/upgrade
  on SQLite): adds `audit_models` (with `discipline` CHECK constraint, index on `audit_id`, per-model
  storage keys, IDS summary, bounds, geolocation), nullable georef fields on `audit_runs`
  (`georef_status`, `georef_report`, `expected_epsg`), and `issues` provenance columns
  (`model_a_id`, `model_b_id`, `model_a_discipline`, `model_b_discipline`, `model_a_name`, `model_b_name`)
  plus the `georef` issue source.
- **Georeferencing engine** (`backend/app/services/georef_checker.py`): per-model extraction via
  `ifcopenshell.util.geolocation` with IFC2X3 `ePSet_ProjectedCRS` / `ePSet_MapConversion` fallback;
  per-model checks (missing/invalid `IfcProjectedCRS`, `expected_epsg` mismatch, missing/incomplete
  `IfcMapConversion`, invalid/unusual scale, map-unit vs project-unit mismatch); federation checks
  (schema mismatch, CRS mismatch/unreferenced member, length-unit mismatch, origin/scale/grid-north
  drift with configurable tolerances, zero bounding-box overlap fail-fast severity 5). Returns a
  structured `georef_report` and normalized `source_type="georef"` issues; never aborts GLB conversion.
- **Multi-file pipeline** (`pipeline.py`, `clash_engine.py`, `qa_ids.py`): per-model geometry scan,
  per-model IDS execution with per-model or shared `.ids` and aggregate rollup (`accuracy_pct`,
  spec counts), cross-file IfcClash with `model_a_*` / `model_b_*` provenance, per-model
  `IfcConvert --use-element-guids` GLB conversion and per-model storage keys under
  `audits/{id}/models/{model_id}/`, aggregate `ids_report.json`, and BCF topic type `Georeferencing`.
  Single-model uploads, demo audits, legacy storage keys and legacy `by_source` stats remain
  backward compatible.
- **API** (`POST /api/v1/audits`): accepts primary `file` + repeated `files`, repeated `disciplines`
  (or comma-separated `discipline`), shared `ids_file`, per-model repeated `ids_files`, and
  `expected_epsg`; validates counts/values/`.ifc`/`.ids`; federated delete removes per-model
  artifacts and rows.
- **Fixtures**: existing `samples/geobim_demo_building.ifc` and
  `samples/geobim_compliant_building.ifc` are byte-identical (left untouched by
  `samples/generate_fixtures.py`); added four IFC4 fixtures georeferenced in `EPSG:26918`
  (`federated_arch.ifc`, `federated_str.ifc`, `federated_mep.ifc`, `federated_mep_misaligned.ifc`)
  with cross-discipline hard clash, clearance violation, underground footing/pipe clash, IDS metadata
  gaps, and a misaligned CRS (`EPSG:3857`, shifted E/N) for zero-overlap detection.
- **Tests added**: `tests/test_georef.py` (15 tests), `tests/test_federated_api.py` (7 tests),
  `tests/test_infra.py` migration 0002 reversibility/schema checks, `tests/test_services.py`
  multi-model clash set/provenance tests.

### Phase 2A verification

- `uv run --frozen ruff check .`: PASS
- `uv run --frozen ruff format --check .`: PASS (`40 files already formatted`)
- `uv run --frozen pytest -v`: **76 passed, 2 skipped**
  - Skips: PostgreSQL migration test (`TEST_DATABASE_URL` unset on host) and live `IfcConvert`
    binary test (`IfcConvert` not installed on host; exercised inside the Docker worker image).
- `samples/generate_fixtures.py --check`: OK for all four federated fixtures; legacy fixtures KEEP
  (sha256 unchanged).
- Federated probe (3 models, `expected_epsg=EPSG:26918`): succeeded, 13 elements, 12 IDS checks
  (10 passed / 2 failed, accuracy 83.33%), 3 cross-discipline clash issues, `georef_status=pass`;
  4-model misaligned probe: succeeded with `georef_status=fail` and 5 georef issues
  (`expected_epsg_mismatch`, `crs_mismatch`, 3× `zero_bbox_overlap` severity 5) while all GLBs were
  still produced and scene endpoint returned 200.

**Phase 2A complete. Awaiting "continue" for Phase 2B.**

## Phase 2B — FastAPI Endpoints, Federated Demo & BCF Attribution

**DONE.** Backend API, georef report surface and BCF provenance completed; no frontend changes in this phase.

- **`POST /api/v1/audits`** (backward-compatible): still accepts a single `file`; also accepts primary
  `file` + repeated `files`, JSON `models` metadata (`[{filename, discipline, ids_filename?}]`) or
  repeated `disciplines` / comma-separated `discipline`, shared `ids_file`, per-model `ids_files`,
  and `expected_epsg` (`EPSG:<code>`). Metadata validation rejects malformed JSON, wrong counts,
  missing/unknown disciplines, non-`.ifc` / non-`.ids` extensions, path traversal, duplicate
  filenames, conflicting form disciplines, unreferenced/missing per-model IDS files and returns
  `422`; uploads are matched to metadata by filename (order-independent when names are unique).
- **`POST /api/v1/audits/demo-federated`**: enqueues the bundled `federated_arch.ifc`,
  `federated_str.ifc`, `federated_mep.ifc` demo (ARCH/STR/MEP, shared `default_rules.ids`,
  `expected_epsg="EPSG:26918"`), returning `201`; returns `404` naming missing fixtures. Legacy
  `POST /api/v1/audits/demo` remains unchanged.
- **`GET /api/v1/audits/{audit_id}/models/{model_id}/scene`**: streams the model-specific
  GUID-named `.glb` from object storage (`model/gltf-binary`, `inline` filename, `no-store`);
  `404` for unknown audit/model or missing artifact (including cross-audit model IDs), `409` when
  the audit is not `succeeded`; works for both federated per-model keys and legacy single-model
  storage keys. Primary `GET /api/v1/audits/{audit_id}/scene` still serves the first model.
- **`GET /api/v1/audits/{audit_id}/georef`**: returns the structured georef report (`status`,
  `expected_epsg`, tolerances, counts, per-model metadata, checks and `pairwise` alignment
  summaries); `404` when no georef report exists (single-model audits), `409` while the audit is
  queued/running/failed. `run_georef_checks` now emits per-pair alignment data (CRS/schema/unit
  match, global bounds overlap, origin/scale/grid-north deltas, pair check codes, `aligned`) and
  the pipeline error fallback keeps the same report shape.
- **Audit payloads**: added `georef_summary` (`status`, `expected_epsg`, `counts`, `model_count`,
  `georeferenced_count`, `all_georeferenced`, `pairwise_ok`, `error`) to `AuditRunRead`, so detail
  and list responses both expose `models`, `georef_status`, `georef_summary`, `georef_report` and
  `expected_epsg`. Single-model audits keep `georef_status=null` / `georef_summary=null`.
- **BCF export**: topic descriptions now include model provenance lines
  (`Model A: <filename> · discipline <DISC> — element: <name>, GlobalId <guid>` and `Model B: …`
  for clashes and pairwise georef checks) for clash, IDS and georeferencing topics.
- **`source_type=georef`**: verified existing issue filter, stats (`georef_issues`, `by_source`)
  and georef issue payload provenance through API tests.
- **Tests added** (`tests/test_federated_api.py`, 9 new tests, 16 total in file): JSON metadata
  alignment with per-model IDS, single-file metadata backward compatibility, metadata validation
  errors, `demo-federated` (metrics, list/detail summaries, legacy `/demo`, missing-fixture 404),
  per-model `/scene` (federated + legacy keys, 404/409 cases), `/georef` aligned report and
  pairwise checks, `/georef` misaligned report + `source_type=georef` filtering/stats/sorting,
  `/georef` error states (404/409/single-model), and BCF model provenance for clash, IDS and
  georef topics.

### Phase 2B verification

- `uv run --frozen ruff check .`: PASS
- `uv run --frozen ruff format --check .`: PASS (`40 files already formatted`)
- `uv run --frozen pytest -v`: **85 passed, 2 skipped**
  - Skips: `tests/test_infra.py:221` PostgreSQL migration test (`TEST_DATABASE_URL not set`) and
    `tests/test_services.py:280` live `IfcConvert` binary test (`IfcConvert binary not available`
    on host; exercised in the Docker worker image).
- Backward compatibility preserved: single-file uploads, `POST /api/v1/audits/demo`, primary
  `/scene`, legacy storage keys and legacy fixtures; `docker-compose.yml` (`/samples:ro` mount,
  worker Redis healthcheck), `backend/Dockerfile` and Docker volumes untouched.

**Phase 2B complete. Awaiting "continue" for Phase 2C.**

## Phase 2C — Frontend Multi-File Upload, Discipline Layers & Georef HUD

**DONE.** Frontend-only phase; no backend, Docker, Compose or volume changes.

- **Race-condition fixes:** `SceneViewer.tsx` now only requests `GET /audits/{id}/scene` or
  `GET /audits/{id}/models/{model_id}/scene` after `audit.status === "succeeded"` (queued/running
  show a pending overlay instead of triggering `409 Conflict`), and the scene effect is keyed on
  `sceneReady` + the stable model-layer list so layers stream automatically on the
  queued/running → succeeded transition without a manual refresh. **Run Demo Audit**,
  **Run Federated Demo**, **New Audit** and upload submit are disabled immediately while the
  `POST` is in flight, backed by synchronous refs (`submitInFlightRef` in `main.tsx`,
  `submittingRef` in `UploadPanel.tsx`) to suppress same-tick double submits.
- **API client & types:** `web/src/types/api.ts` adds `Discipline`,
  `IssueSource="ids"|"clash"|"georef"`, `GeorefStatus`, `AuditModel`, `GeorefSummary`,
  `GeorefReport` (map conversion, per-model checks, pairwise alignment, findings),
  `GeorefIssueDetails`, per-model `models`/georef fields on `AuditRun`, provenance fields on
  `Issue`, and `IssueStats.georef_issues` / partial `by_source`. `web/src/api/client.ts` adds
  `UploadModelInput`/multi-file `createAudit()` (single-model legacy form shape preserved,
  federated uploads send `file` + repeated `files` + aligned repeated `disciplines`, shared
  `ids_file`, `expected_epsg`, `name`, `clash_set_ids`), `runFederatedDemoAudit()`,
  `auditModelSceneUrl(auditId, modelId)` and `getAuditGeoref(auditId, signal?)`.
- **UploadPanel:** multi-file drop/browse (1+ `.ifc`, max 20, per-file size/empty/extension
  validation), staged model rows with filename/size, auto-detected discipline dropdown
  (`ARCH`/`STR`/`MEP`/`SITE`/`OTHER` via `detectDiscipline()` token keywords incl. `arch`,
  `str`/`struct`, `mep`/`hvac`/`plumb`, `site`/`civil`) and remove button, optional shared
  `.ids`/`.xml` attachment, optional **Expected EPSG** (`e.g. EPSG:26918`) and audit name inputs,
  compact dropzone once files are staged, **Run Demo Audit** + **Run Federated Demo** buttons.
  Adjusted card CSS (`text-align: left`, checkbox contrast, focus rings, high-contrast button
  text/vars, disabled states).
- **SceneViewer:** creates one `GraphicsLayer` per entry in `audit.models` and loads each
  per-model GLB at the shared local origin (`localToPoint(scene, 0, 0, 0)`); legacy responses
  without `models` fall back to `audit.urls.model_glb` / `auditSceneUrl`. Subtle per-discipline
  tints (`ARCH` muted slate, `STR` steel blue, `MEP` amber, `SITE` olive, `OTHER` neutral) keep
  red/orange clash markers loud; opacity blending uses `MeshMaterial.alphaMode = "blend"` below
  1.0. Translucent **Layers** HUD panel with per-discipline visibility checkbox, swatch, model
  count/file label and opacity slider; kept underground toggle, ground opacity slider, camera
  reset, issue markers and bidirectional `GlobalId` highlighting across every matching component
  in all loaded layers. Partial layer failures surface a warning; total failure shows an error
  overlay with Retry.
- **KpiBar:** compact per-model IDS compliance breakdown when `audit.models.length >= 2`
  (discipline dot, filename, accuracy); **Georef Pre-Flight** full-width strip with
  `PASS`/`WARN`/`FAIL` (plus `PENDING`/`N/A`) pill and summary that opens a right-side drawer
  (backdrop/Escape/close) showing per-model EPSG/CRS, schema, length unit + scale, map unit,
  grid north, map conversion offsets (E/N/H/Scale), missing fields, pairwise alignment cards
  (bbox XY overlap area/status, CRS/schema/units match, origin H/V deltas, scale/grid-north
  deltas, overlap volume, check codes) and warn/fail findings. Lazy `getAuditGeoref()` fallback
  when the detail payload lacks `georef_report`; triage legend lists Georef issue count.
- **App (`main.tsx`):** `handleFederatedDemo()` wiring; multi-file upload payload; New Audit
  modal; toolbar actions with both demo buttons; issue-table source pills (`All`, `IDS`,
  `Clash`, `Georef`) with counts + local filtering; `model_a_discipline ↔ model_b_discipline`
  badges (with filenames) in issue rows and the issue inspector; single-model empty state and
  legacy demo preserved. Registered elements remain `arcgis-scene`, `calcite-button`,
  `calcite-icon`, `calcite-loader` (side-effect imports at top of `main.tsx`,
  `@esri/calcite-components/main.css` imported, no `@esri/calcite-components-react`, no custom
  events); `web/src/types/custom-elements.d.ts` unchanged.
- **CSS (`web/src/app.css`):** viewport-fitting dark shell (flex column, `height: 100vh`) with
  scrollable issue table/inspector, responsive breakpoints, drawer animation with reduced-motion
  fallback, styles for all new Phase 2C classes, contrast and alignment fixes, intentional
  centered dropzone only.
- **Changed files (all under `web/src/`):** `types/api.ts`, `api/client.ts`, `lib/format.ts`
  (`detectDiscipline`, discipline/georef labels, `isGeorefDetails`, number/area/volume
  formatting), `lib/scene.ts` (`DISCIPLINE_TINTS`, `disciplineTintHex`, `disciplineTintColor`),
  `components/UploadPanel.tsx`, `components/SceneViewer.tsx`, `components/KpiBar.tsx`,
  `main.tsx`, `app.css`. `samples/` fixtures, `backend/`, `docker-compose.yml`,
  `backend/Dockerfile` and volumes untouched.

### Phase 2C verification (run inside `web/`)

- `npm run typecheck`: **PASS** (`tsc --noEmit`, exit 0, no diagnostics)
- `npm run lint`: **PASS** (`eslint .`, exit 0, no warnings/errors)
- `npm run build`: **PASS** (`tsc --noEmit && vite build`, exit 0, built in 21.04s); non-fatal
  pre-existing chunk-size warning (`arcgis` chunk 3,102.82 kB / `index` chunk 1,785.53 kB over
  the 2500 kB advisory limit). `prebuild` asset sync completed.
- No Git commit, no Docker commands, no backend/Compose changes.

**Phase 2C complete. Awaiting "continue" for Phase 2D.**

## Phase 2D — CI Pipeline, Portfolio README & Final Verification

**DONE.** Documentation and CI only; no application code, backend, frontend source, Compose,
Dockerfiles, fixtures or Git history were modified.

- **CI pipeline (`.github/workflows/ci.yml`):** three jobs on `push` and `pull_request` with
  read-only repository permissions and per-ref concurrency cancellation:
  - **backend:** Ubuntu runner with a PostgreSQL 17 service (`geobim_test`, health-checked
    `pg_isready`); Python 3.12 + uv 0.14.0 via `astral-sh/setup-uv` with uv.lock/pyproject
    caching; runs `uv sync --frozen`, `uv run --frozen ruff check .`,
    `uv run --frozen ruff format --check .`, and `uv run --frozen pytest -v` (with
    `TEST_DATABASE_URL` pointed at the service, inside `backend/`).
  - **frontend:** Ubuntu runner with Node.js 22 + npm cache keyed on `web/package-lock.json`;
    runs `npm ci`, `npm run typecheck`, `npm run lint`, `npm run build` inside `web/`.
  - **compose:** runs `docker compose --env-file .env.example config --quiet`.
  - Actions are pinned to verified full commit SHAs with version comments: `actions/checkout`
    v7 (`3d3c42e`), `actions/setup-node` v7 (`8fccf151`), and `astral-sh/setup-uv` v10.4.2
    (`36300bab`, pinned because setup-uv does not publish a floating `v10` ref). Workflow YAML
    parses cleanly (jobs: `backend`, `frontend`, `compose`).
- **README (`README.md`):** rewritten as the v0.2 portfolio README for
  `AlphaSimpli/geobim-qa-validator`, positioned as an open-standard, self-hosted CI/CD pre-flight
  QA gatekeeper for federated IFC models (`IFC` + `IDS` + `BCF` + georeferencing) rather than a
  desktop CAD/BIM authoring replacement. Includes:
  - v0.2 feature overview (multi-file intake, per-model IDS rollup, cross-file clash provenance,
    georef pre-flight, 3D discipline layers, source filtering, BCF/IDS exports, v0.1 compatibility).
  - Mermaid architecture diagram matching the six-service Compose stack (`web`, `api`, `worker`,
    `postgres`, `redis`, `seaweedfs`) plus the read-only `/samples` mount.
  - Concise ADRs covering async Redis RQ vs. synchronous FastAPI, SeaweedFS vs. MinIO, Debian 13
    (`python:3.12-slim-trixie`) for `IfcConvert` `GLIBC_2.38+`, separate per-discipline `.glb`
    layers vs. `ifcpatch.MergeProjects`, and automated `IfcProjectedCRS`/`IfcMapConversion` +
    bounding-box overlap pre-flight QA.
  - Quickstart (`cp .env.example .env`, `docker compose up --build -d`,
    `http://localhost:5173`, `http://localhost:8000/docs`).
  - Step-by-step aligned federated demo instructions (`ARCH` + `STR` + `MEP` in `EPSG:26918`,
    UI **Run Federated Demo** and `POST /api/v1/audits/demo-federated`) with expected metrics
    (3 models, 13 elements, 12 IDS checks = 10 passed / 2 failed / 83.33%, 6 issues = 3 IDS +
    3 clash, georef `PASS`), and misaligned-fixture instructions (stage
    `federated_arch.ifc`, `federated_str.ifc`, `federated_mep.ifc`,
    `federated_mep_misaligned.ifc`, expected EPSG `EPSG:26918`, UI or curl) with expected
    outcome (`succeeded`, georef `FAIL`, 5 georef issues = `expected_epsg_mismatch`,
    `crs_mismatch`, 3× `zero_bbox_overlap` severity 5, 13 total issues, all 4 GLBs produced).
  - Key API endpoint table, CI description, repository layout, and verification snapshot.
- **Changed files this phase:** `.github/workflows/ci.yml`, `README.md`, `PROGRESS.md`.
  `docker-compose.yml`, `backend/Dockerfile`, `web/Dockerfile`, `samples/`, `backend/` app/tests,
  and `web/` source were untouched. No Git commit was created.

### Final v0.2 verification (run after Phase 2D edits)

- **Backend (`backend/`):**
  - `uv run --frozen ruff check .`: **PASS** (exit 0, `All checks passed!`)
  - `uv run --frozen ruff format --check .`: **PASS** (exit 0, `40 files already formatted`)
  - `uv run --frozen pytest -v`: **PASS** — **85 passed, 2 skipped** in 4.62s (87 collected):
    13 `test_api`, 16 `test_federated_api`, 15 `test_georef`, 6 passed + 1 skipped `test_infra`,
    20 `test_scoring`, 15 passed + 1 skipped `test_services`.
    Skips are the environment-gated PostgreSQL migration test (`TEST_DATABASE_URL` unset on host)
    and live `IfcConvert` binary test (`IfcConvert` not installed on host; exercised in the Docker
    worker image). CI supplies the PostgreSQL 17 service.
- **Frontend (`web/`):**
  - `npm run typecheck`: **PASS** (`tsc --noEmit`, exit 0, no diagnostics)
  - `npm run lint`: **PASS** (`eslint .`, exit 0, no warnings/errors)
  - `npm run build`: **PASS** (exit 0, `prebuild` asset sync completed, `tsc --noEmit && vite build`
    built in 22.14s); non-fatal advisory chunk-size warning only (`arcgis` 3,102.82 kB,
    `index` 1,785.53 kB over the 2500 kB limit).
- **Compose (repo root):**
  - `docker compose --env-file .env.example config --quiet`: **PASS** (exit 0, no output).
- **CI workflow validation:**
  - YAML parsed successfully (`jobs=backend,frontend,compose`; steps: 6 backend, 6 frontend,
    2 compose); action refs resolved to their upstream commits/tags. Live GitHub Actions
    execution was not run because the workflow is uncommitted/unpushed.
- No Git commit, no destructive Docker/volume commands, and no Docker stack rebuild/restart.

**Phase 2D was complete at the time of its verification.**

### Phase 2E — AEC coordination workspace

**DONE.** Replaced the starter dashboard with a compact engineering coordination workspace;
corrected un-georeferenced labels, server-backed issue counts/filtering and pagination, and
added a searchable audit selector, docked issue inspector, dense-marker cap and visibility
toggle. Calcite assets now sync to the runtime asset path. Added the minimal backend issue
discipline filter and updated the application version to `0.2.0`.

#### Phase 2E verification

- **Frontend (`web/`):**
  - `npm run typecheck`: **PASS** (`tsc --noEmit`, exit 0).
  - `npm run lint`: **PASS** (`eslint .`, exit 0).
  - `npm run build`: **PASS** (asset sync and Vite production build; built in 1m 4s).
- **Docker:** `docker compose up -d --build web`: **PASS**; web container restarted and
  `http://localhost:5173/` returned HTTP 200.
- **Live browser at 1440×900:** no Calcite icon errors; Federated Demo rendered all 3
  discipline layers, ARCH visibility/opacity controls and marker visibility toggle worked,
  and the georeference drawer reported PASS (3/3, EPSG:26918).
- **Duplex ARCH + MEP:** UI showed 2,222 total issues (1,243 IDS, 975 clashes, 4 georef),
  IDS and Georef filters returned rows, and the scene label showed
  `Local Origin (Un-georeferenced)`.
- **BCF:** GET returned HTTP 200 and a valid ZIP with `bcf.version`, topic markup and
  viewpoint files. The integrated browser did not surface a download event for the link;
  the endpoint response/archive were verified directly.
- No Git commit was created, and `/tmp/geobim-real-test/` was not modified.

**Phase 2E complete.**
