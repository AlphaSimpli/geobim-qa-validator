# GeoBIM QA Validator — Agent Instructions (`AGENTS.md`)

## Project Purpose
Production-grade, open-source web application that ingests 3D BIM/infrastructure `.ifc` models, runs automated **attribute QA (`IfcTester` / IDS)** and **3D clash & clearance detection (`IfcClash` / `IfcOpenShell` BVH)** asynchronously via a background worker, persists structured audit results (mirroring ArcGIS Data Reviewer severity & workflow statuses), and visualizes models + colliding elements inside an interactive **ArcGIS Maps SDK for JavaScript 5.2 `SceneView`** with underground navigation.

## Hard Architectural Rules
1. **Six services in `docker-compose.yml`:** `web`, `api`, `worker`, `postgres`, `redis`, and `seaweedfs` (S3-compatible object storage). Do **not** use MinIO Community Edition, Kubernetes, Kafka, GraphQL, or Flask.
2. **No synchronous heavy processing in FastAPI:** Upload endpoints must stream `.ifc` files to S3-compatible storage (`boto3`, path-style addressing, configurable via env vars), insert an `AuditRun` row (`QUEUED`), enqueue a Redis RQ job, and return HTTP `202 Accepted`.
3. **No local disk persistence for user uploads:** Temporary worker scratch files must live inside `tempfile.TemporaryDirectory()` and be cleaned up after uploading `.glb` / report artifacts to S3.
4. **IfcOpenShell BVH Gotcha:** Always build the clash geometry tree with `ifcopenshell.geom.tree(backend="opencascade.trianglebvh")` and populate it iteratively using `while True: tree.add_element(iterator.get())` inside an iterator loop. Do **not** call `tree.add_file()` or `tree.add_iterator()`.
5. **Preserve `GlobalId` End-to-End:** Every IFC element's `GlobalId` must stay consistent across `IfcTester`, `IfcClash`, `IfcConvert --use-element-guids`, PostgreSQL tables, API responses, and frontend issue selection.
6. **3D Coordinate Alignment:** When converting with `IfcConvert --center-model`, compute and persist the exact translation vector `(dx, dy, dz)` so clash points `(p1, p2)` and highlight markers align with the centered `.glb` rendered in ArcGIS `SceneView`.
7. **ArcGIS `Mesh.createFromGLTF` Limitation:** A loaded `.glb` is treated as one merged `Mesh` in `SceneView`. Always render failing clash locations and highlighted geometry via dedicated layers (a `GraphicsLayer` with 3D clash markers/boxes at `p1`/`p2` plus an optional separate `clashes.glb` highlight mesh tinted red) so users can click any issue in 3D or in the table bidirectionally.
8. **React 19 + ArcGIS 5.2 Custom Elements:**
   - Install `@arcgis/core`, `@arcgis/map-components`, and `@esri/calcite-components`. Do **not** install `@esri/calcite-components-react` (deprecated for React 19+).
   - Register custom elements with side-effect imports at the top of `src/main.tsx` before React renders.
   - Use **lowercase** custom event handlers in TSX (`onarcgisViewReadyChange`, etc.); keep standard DOM events camelCase (`onClick`).
   - Add the appropriate TypeScript React JSX reference directives in `src/vite-env.d.ts` or `src/main.tsx`.

## Tooling & Verification Commands
- Python (inside `backend/`): `uv` for dependency management, `ruff check .`, `ruff format --check .`, `pytest -v`.
- Frontend (inside `web/`): `npm run typecheck`, `npm run lint`, `npm run build`.
- Never claim a phase is complete until its verification commands actually pass and `PROGRESS.md` is updated.
- Never hardcode secrets or API keys; keep all config in `.env.example` and environment variables.
- Never fabricate test results, mock API data in production code paths, or commit large binary files (>2 MB).
