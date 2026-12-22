# GeoBIM QA Validator

[![CI](https://github.com/AlphaSimpli/geobim-qa-validator/actions/workflows/ci.yml/badge.svg)](https://github.com/AlphaSimpli/geobim-qa-validator/actions/workflows/ci.yml)

**v0.2 — an open-standard, self-hosted CI/CD pre-flight QA gatekeeper for federated IFC models.**

GeoBIM QA Validator checks federated building and infrastructure deliverables before they are accepted into a common data environment. Upload one IFC model or a federation of discipline models, attach shared or per-model IDS rules, and optionally assert an expected EPSG code. The service runs attribute validation (IFC + IDS), cross-model clash and clearance detection, and automated georeferencing pre-flight QA, then presents the results in a 3D scene alongside reviewable issues and BCF exports.

It is **not** a desktop CAD/BIM authoring or model-editing replacement: it does not design geometry or edit IFC source files. It is a headless-first, self-hosted QA gate built on open standards:

- **IFC** (IFC2X3 / IFC4 / IFC4X3) for federated discipline models
- **IDS 1.0** (`IfcTester`) for information-delivery requirements
- **BCF 3.0** (`bcf-client`) for issue handoff to BIM review tools
- **Georeferencing** (`IfcProjectedCRS`, `IfcMapConversion`, EPSG codes) for federation alignment checks

## What it checks in v0.2

- **Federated intake:** stage 1 to 20 `.ifc` files, one per discipline (`ARCH`, `STR`, `MEP`, `SITE`, `OTHER`; filename keywords are auto-detected in the UI). Attach a shared `.ids` ruleset (or per-model rulesets through the API), set an optional `Expected EPSG`, and choose clash sets.
- **Per-model and rolled-up IDS validation:** each model is checked with `IfcTester`; per-model accuracy is stored and shown beside the aggregate KPI score, with a per-model breakdown for federated audits.
- **Cross-model clash and clearance detection:** `IfcClash` / IfcOpenShell evaluates hard clashes, clearances, and underground clashes across all uploaded files, retaining `model_a_*` / `model_b_*` provenance and element `GlobalId`s.
- **Georeferencing pre-flight:** extracts CRS, schema, length unit, `IfcMapConversion` offsets/scale, grid north, and local/global bounds per model. It flags missing/invalid CRS, `expected_epsg` mismatch, missing or incomplete map conversion, unusual scale/unit mismatch, schema/CRS/unit mismatches across models, origin/scale/grid-north drift, and **zero global bounding-box overlap** as a high-severity georef finding. Georef failures never abort GLB conversion, so misaligned models remain inspectable.
- **3D coordination view:** ArcGIS Maps SDK for JavaScript 5.2 `SceneView` loads one `.glb` layer per model with subtle discipline tints, a Layers HUD for per-discipline visibility and opacity, an underground view toggle, ground-opacity control, clash markers, and bidirectional `GlobalId` highlighting across loaded layers.
- **Triage and export:** issue table with `All` / `IDS` / `Clash` / `Georef` source filters, `model_a_discipline ↔ model_b_discipline` badges, review status/notes, BCF 3.0 downloads (full audit or single issue), and raw IDS report export.
- **v0.1 compatibility:** single-IFC uploads, `POST /api/v1/audits/demo`, `GET /api/v1/audits/{id}/scene`, and the original sample buildings continue to work.

## Architecture

```mermaid
flowchart LR
  Client["Browser / CI client"]
  Web["web<br/>React 19 + Vite 7<br/>ArcGIS SceneView 5.2"]
  API["api<br/>FastAPI + SQLAlchemy<br/>Alembic migrations"]
  Worker["worker<br/>RQ + IfcOpenShell<br/>IfcTester / IfcClash / IfcConvert"]
  PG[("postgres:17-alpine<br/>audit + issue state")]
  Redis[("redis:8-alpine<br/>RQ queue geobim-audits")]
  S3[("seaweedfs S3<br/>bucket geobim-qa")]
  Samples["samples/<br/>mounted read-only at /samples:ro"]

  Client -->|"HTTP :5173"| Web
  Web -->|"/api REST proxy"| API
  API -->|"read/write audit metadata"| PG
  API -->|"enqueue audit job"| Redis
  Redis -->|"dispatch job"| Worker
  Worker -->|"status, issues, reports"| PG
  API -->|"store uploads, stream GLB/BCF"| S3
  Worker -->|"read IFC/IDS, write per-model GLB"| S3
  Samples -.->|"demo fixtures + default ruleset"| API
  Samples -.->|"default ruleset"| Worker
```

Docker Compose defines exactly six services: `web`, `api`, `worker`, `postgres`, `redis`, and `seaweedfs`. The `api` and `worker` services share the same backend image and read `./samples` read-only from `/samples`.

## Architecture decisions (ADRs)

- **Async Redis RQ rather than synchronous FastAPI processing.** Upload and demo endpoints persist an audit, enqueue a job on Redis, and return `201` immediately with a queued audit. The RQ worker performs IFC introspection, IDS, clash detection, georeferencing, and GLB conversion outside the request cycle. This keeps the API responsive, isolates CPU/memory-heavy IFC geometry work, and allows workers to scale independently; the frontend polls status and only requests scene artifacts after `succeeded`. Inline execution (`TASK_MODE=inline`) is retained for tests.
- **SeaweedFS rather than MinIO.** SeaweedFS provides an S3-compatible API with a small local Docker footprint and path-style `boto3` access (`S3_ADDRESSING_STYLE=path`). It stores user uploads, per-model `.glb` artifacts, and derived reports under deterministic keys (`audits/{id}/...`), with no local-disk persistence for user uploads in the worker.
- **Debian 13 (`python:3.12-slim-trixie`) for `IfcConvert`.** The official Linux `IfcConvert` 0.9.0post1 release requires `GLIBC_2.38+`, which is newer than older Debian bases provide. The backend image uses `python:3.12-slim-trixie` and `ARG TARGETARCH` to install the matching `linux64` or `linuxarm64` binary, then verifies `IfcConvert --version` and Python imports (`ifcopenshell`, `ifctester`, `ifcclash`, `bcf`) at build time.
- **Separate per-discipline `.glb` layers instead of `ifcpatch.MergeProjects`.** Each uploaded IFC is converted independently with `IfcConvert --use-element-guids` (world-space metres around a shared local origin) and keeps its own storage key and SpatialReference-free GLB. This preserves discipline provenance, enables per-discipline visibility/opacity in the Layers HUD, avoids a monolithic merge step, and lets partial model loads fail without hiding the rest of the federation. glTF node/mesh names are aligned to IFC `GlobalId`s for issue highlighting.
- **Automated `IfcMapConversion` / `IfcProjectedCRS` plus bounding-box overlap pre-flight QA.** Misaligned federation files can silently produce misleading "0 clashes". Per-model checks validate projected CRS and map conversion completeness, scale, and units; federation checks compare schema, CRS, length units, origin/scale/grid-north drift, and global bounding-box overlap. Zero overlap emits a severity-5 `source_type="georef"` finding while GLBs are still produced, so reviewers can open the misaligned models and see both the georef report and 3D scene.

## Quickstart

```bash
cp .env.example .env
docker compose up --build -d
```

- **Web UI:** <http://localhost:5173>
- **API docs (Swagger):** <http://localhost:8000/docs>
- **Liveness check:** <http://localhost:8000/api/v1/health/live>

At startup the `api` container runs `alembic upgrade head` before serving `uvicorn`. The worker consumes the `geobim-audits` RQ queue. Uploaded files and generated artifacts persist in the `seaweedfs_data` volume; audit metadata persists in `postgres_data`. Use `docker compose down` (without `-v`) to stop the stack while keeping volumes.

## Testing the federated demos

### Aligned federation demo (`ARCH` + `STR` + `MEP` in `EPSG:26918`)

In the UI, click **Run Federated Demo** (available on the empty-state upload card and in the toolbar), or enqueue the same demo through the API:

```bash
curl -sS -X POST http://localhost:8000/api/v1/audits/demo-federated
```

The request returns `201` with a queued audit; once the worker finishes, the audit reports:

- **3 models:** `federated_arch.ifc` (`ARCH`), `federated_str.ifc` (`STR`), `federated_mep.ifc` (`MEP`), all in `EPSG:26918` with `expected_epsg="EPSG:26918"`
- **13 elements**, **12 IDS checks** (10 passed / 2 failed, `83.33%` accuracy), **3 clash sets**
- **6 issues:** 3 IDS + 3 cross-discipline clash issues
- **Georef Pre-Flight:** `PASS` — all 3 models georeferenced, no warnings/failures, all 3 pairwise alignments valid

Open the audit to see the three discipline layers (slate `ARCH`, steel-blue `STR`, amber `MEP`), toggle layers/opacity in the **Layers** HUD, click issues to highlight matching `GlobalId` geometry, and open the **Georef Pre-Flight** strip for per-model CRS/map-conversion details and pairwise bounding-box overlap. The structured report is also available at:

```bash
curl -sS http://localhost:8000/api/v1/audits/<audit-id>/georef
```

### Misaligned federation fixture (`federated_mep_misaligned.ifc`)

In a **New Audit** panel, stage these four files and keep their auto-detected or manually selected disciplines:

| File | Discipline |
| --- | --- |
| `samples/federated_arch.ifc` | `ARCH` |
| `samples/federated_str.ifc` | `STR` |
| `samples/federated_mep.ifc` | `MEP` |
| `samples/federated_mep_misaligned.ifc` | `MEP` |

Set **Expected EPSG** to `EPSG:26918`. Leave the shared `.ids` field empty to use the bundled `samples/default_rules.ids`, or attach it explicitly. The same upload can be submitted with `curl`:

```bash
curl -sS -X POST http://localhost:8000/api/v1/audits \
  -F "file=@samples/federated_arch.ifc" \
  -F "files=@samples/federated_str.ifc" \
  -F "files=@samples/federated_mep.ifc" \
  -F "files=@samples/federated_mep_misaligned.ifc" \
  -F "disciplines=ARCH" \
  -F "disciplines=STR" \
  -F "disciplines=MEP" \
  -F "disciplines=MEP" \
  -F "expected_epsg=EPSG:26918" \
  -F "name=Misaligned federation pre-flight"
```

Expected outcome:

- The audit still finishes as `succeeded`; georef failure does **not** abort the run or GLB conversion.
- **Georef status:** `FAIL` with **5 georef issues**: 1 `expected_epsg_mismatch` (the misaligned model declares `EPSG:3857`), 1 federation `crs_mismatch`, and 3 `zero_bbox_overlap` findings (severity 5) pairing the misaligned MEP model with each aligned model.
- **Total:** 13 issues across 4 models (3 IDS + 5 clash + 5 georef); all four GLBs are produced and visible in the SceneView.
- In the UI, use the **Georef** source pill to filter the georef findings and open **Georef Pre-Flight** to see the `EPSG:3857` model versus the `EPSG:26918` models and zero pairwise XY overlap.

### Legacy single-model demo

Click **Run Demo Audit** or call `POST /api/v1/audits/demo` to exercise the original `geobim_demo_building.ifc` audit and primary `/scene` endpoint.

## Key API endpoints

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/audits` | Single or multi-file IFC upload with optional IDS, disciplines, `expected_epsg`, clash sets |
| `POST` | `/api/v1/audits/demo` | Legacy single-model demo audit |
| `POST` | `/api/v1/audits/demo-federated` | Aligned ARCH + STR + MEP demo in `EPSG:26918` |
| `GET` | `/api/v1/audits/{id}` | Audit detail including `models`, `georef_status`, `georef_summary`, `georef_report` |
| `GET` | `/api/v1/audits/{id}/issues` | Filterable issues (`source_type`, severity, status, search, sort) |
| `GET` | `/api/v1/audits/{id}/georef` | Structured georeferencing report (per-model + pairwise) |
| `GET` | `/api/v1/audits/{id}/scene` | Primary model GLB (legacy-compatible) |
| `GET` | `/api/v1/audits/{id}/models/{model_id}/scene` | Per-discipline model GLB (`409` until audit succeeds) |
| `PATCH` | `/api/v1/issues/{issue_id}` | Update review status, severity, assignee, and notes |
| `GET` | `/api/v1/audits/{id}/exports/bcf` | Download all issues as a BCF 3.0 archive |
| `GET` | `/api/v1/audits/{id}/exports/ids-report` | Download raw `IfcTester` JSON report |

Clash set configuration is available under `/api/v1/clash-sets`. Full schemas are documented at `/docs`.

## Continuous integration

`.github/workflows/ci.yml` runs three jobs on pushes and pull requests:

- **backend:** Python 3.12 via `uv` 0.14.0, PostgreSQL 17 service (`TEST_DATABASE_URL`), then `uv sync --frozen`, `uv run --frozen ruff check .`, `uv run --frozen ruff format --check .`, and `uv run --frozen pytest -v` inside `backend/`.
- **frontend:** Node.js 22, `npm ci`, `npm run typecheck`, `npm run lint`, and `npm run build` inside `web/`.
- **compose:** `docker compose --env-file .env.example config --quiet`.

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/` | FastAPI routes, SQLAlchemy models, Alembic migrations, RQ worker, IDS/clash/georef/GLB services, pytest suite |
| `web/` | React 19 + Vite 7 + ArcGIS Maps SDK 5.2 + Calcite UI frontend and ESLint/TypeScript config |
| `samples/` | Deterministic IFC/IDS fixtures and `generate_fixtures.py` |
| `docker/` | SeaweedFS S3 identity config |
| `.github/workflows/ci.yml` | Backend, frontend, and Compose CI jobs |
| `docker-compose.yml` | Six-service local stack |
| `PROGRESS.md` | Phase-by-phase implementation and verification log |

## Verification snapshot

Host verification on 2026-12-22, after the Phase 2D README/CI update:

- Backend (`backend/`): `uv run --frozen ruff check .` **PASS**; `uv run --frozen ruff format --check .` **PASS** (`40 files already formatted`); `uv run --frozen pytest -v` **PASS** — **85 passed, 2 skipped** (PostgreSQL test skipped without `TEST_DATABASE_URL`; host `IfcConvert` test skipped without the binary).
- Frontend (`web/`): `npm run typecheck` **PASS**; `npm run lint` **PASS**; `npm run build` **PASS** (Vite build; non-fatal ArcGIS chunk-size advisory).
- Compose (repo root): `docker compose --env-file .env.example config --quiet` **PASS**.

The two environment-gated backend tests are exercised where their prerequisites exist: CI supplies a PostgreSQL 17 service for the migration test, and the Docker backend image installs and build-verifies `IfcConvert` 0.9.0post1.
