# GeoBIM QA Validator Progress

## Phase 1 — Fixtures & Core Python QA Engine

**DONE.** The deterministic IFC fixtures and core IDS/scoring/clash Python engine are implemented.
Backend test run: 51 passed, 2 skipped. The skips are environmental: `TEST_DATABASE_URL` is not set
(PostgreSQL migration/seed test), and the host `IfcConvert` binary is not available for the
IfcConvert-dependent service test.

## Phase 2 — DB, SeaweedFS S3 Adapter, FastAPI & RQ Worker

**DONE pending live service verification.** Database models/migrations, object-storage adapter,
FastAPI routes, and RQ worker code are implemented. `uv run --frozen pytest -v` now works directly
and passes (51 passed, 2 skipped).

## Phase 3 — Docker Compose, `IfcConvert` & Seed Script

**IN PROGRESS.** `docker-compose.yml`, `.env.example`, SeaweedFS configuration, and `web/Dockerfile`
are added and `docker compose config` passes. Live `docker compose up --build`, fixture/sample
seeding, and Linux-worker `IfcConvert` execution remain to be verified. The Compose API command runs
Alembic migrations; the sample `.ifc` seed/generation script is not currently invoked by
`docker-compose.yml`.

## Phase 4 — React 19 + ArcGIS 5.2 + Calcite Frontend

**IN PROGRESS.** Added the missing top-level React entrypoint and cleared frontend TypeScript errors.
The app retains zero-API-key fallback scene rendering, underground navigation, ground-opacity control,
and bidirectional issue-table/scene selection. Frontend verification:
- `npm run typecheck`: PASS
- `npm run lint`: PASS (0 errors)
- `npm run build`: PASS (ArcGIS chunk-size warning only)

## Phase 5 — CI, E2E Verification & Portfolio README

**NOT STARTED.**

## Infrastructure Checks

- `backend/Dockerfile` downloads an architecture-aware official IfcOpenShell IfcConvert release,
  installs it at `/opt/ifcconvert/IfcConvert`, symlinks `/usr/local/bin/IfcConvert`, and verifies
  `IfcConvert --version` during image build.
- `.gitignore`/nested ignore files exclude `.env`, `.venv/`, `node_modules/`, and `dist/`.
- Docker Compose configuration passes; live boot was not run per instruction.
