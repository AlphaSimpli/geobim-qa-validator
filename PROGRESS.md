# GeoBIM QA Validator Progress

## Phase 1 — Fixtures & Core Python QA Engine

**DONE.** The deterministic IFC fixtures and core IDS/scoring/clash Python engine are implemented.
Backend test run: 51 passed, 2 skipped. The skips are environmental: `TEST_DATABASE_URL` is not set
(PostgreSQL migration/seed test), and the host `IfcConvert` binary is not available for the
IfcConvert-dependent service test.

## Phase 2 — DB, SeaweedFS S3 Adapter, FastAPI & RQ Worker

**DONE pending live service verification.** Database models/migrations, object-storage adapter,
FastAPI routes, and RQ worker code are implemented. `uv run --frozen pytest -v` now works directly
and passes (51 passed, 2 skipped). Live Docker services were subsequently booted and health, audit,
SeaweedFS, migration, RQ, and worker checks were reported as successful.

## Phase 3 — Docker Compose, `IfcConvert` & Seed Script

**IN PROGRESS.** `docker-compose.yml`, `.env.example`, SeaweedFS configuration, and `web/Dockerfile`
are added and `docker compose config` passes. Live Docker verification reported Alembic migration
`20261220_0001`, SeaweedFS bucket `geobim-qa`, RQ queue `geobim-audits`, and Linux worker
`IfcConvert 0.9.0post1+b5e509b` success.

Targeted follow-up: `./samples` is mounted read-only at `/samples` in `api` and `worker`, and
`SAMPLES_DIR=/samples` is set in Compose and `.env.example`; `Settings.samples_dir` maps from
`SAMPLES_DIR` without container-specific assumptions. The API/worker Dockerfile inherited
`HEALTHCHECK` is overridden by a worker Compose healthcheck that pings `REDIS_URL` and checks RQ
workers registered for `geobim-audits`. The `/api/v1/audits/demo` missing-fixture response changed
from raw 500 to 404; its existing 201 success status is unchanged and tests pass.
The sample `.ifc` seed/generation script is not invoked by `docker-compose.yml`.

## Phase 4 — React 19 + ArcGIS 5.2 + Calcite Frontend

**IN PROGRESS.** Added the missing top-level React entrypoint and cleared frontend TypeScript errors.
The app retains zero-API-key fallback scene rendering, underground navigation, ground-opacity control,
and bidirectional issue-table/scene selection. Targeted frontend follow-up added an explicit loading
state and empty audit state, StrictMode-safe initial audit loading, UploadPanel and demo audit controls,
queued/running 2-second status polling, audit/issue refresh on completion, compact issue status/note
updates, and audit BCF download. Frontend verification:
- `npm run typecheck`: PASS
- `npm run lint`: PASS (0 errors, 0 warnings)
- `npm run build`: PASS (ArcGIS chunk-size warning only)

Exact verification from the final targeted pass:
- Backend `ruff check`: PASS
- Backend `ruff format --check`: PASS (37 files already formatted)
- Backend pytest: 51 passed, 2 skipped
- Frontend typecheck: PASS
- Frontend lint: PASS
- Frontend build: PASS in 48.71s (chunk-size warnings only)
- `docker compose --env-file .env.example config --quiet`: PASS

The two backend skips remain environmental: `TEST_DATABASE_URL` is unset and the host
`IfcConvert` binary is unavailable.

## Phase 5 — CI, E2E Verification & Portfolio README

**NOT STARTED.**

## Infrastructure Checks

- `backend/Dockerfile` downloads an architecture-aware official IfcOpenShell IfcConvert release,
  installs it at `/opt/ifcconvert/IfcConvert`, symlinks `/usr/local/bin/IfcConvert`, and verifies
  `IfcConvert --version` during image build.
- `.gitignore`/nested ignore files exclude `.env`, `.venv/`, `node_modules/`, and `dist/`.
- Docker Compose configuration passes; live boot was not run per instruction.
