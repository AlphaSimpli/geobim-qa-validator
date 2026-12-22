"""Audit pipeline: fetch model(s) -> IFC introspection -> IDS -> clash -> georef -> GLB -> persist.

The pipeline is transport-agnostic: it is executed inline by the API when
``TASK_MODE=inline`` and by the RQ worker in containerised deployments.

Single-model audits keep the legacy storage layout (``source.ifc``,
``model.glb``, ``ids_report.json``) and fingerprint scheme.  Federated
multi-model audits store per-model artifacts under
``audits/<id>/models/<model-id>/...`` and evaluate cross-model georeferencing
checks.  Georeferencing warnings/failures never abort GLB conversion.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import ifcopenshell
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.models.audit import AuditModel, AuditRun, ClashSetConfig, Issue, utcnow
from app.models.enums import AuditStatus, Discipline, GeorefStatus, IssueStatus
from app.schemas import (
    AuditSummary,
    Bounds,
    GlbSummary,
    IdsSummary,
    ModelSummary,
    SceneInfo,
)
from app.services.clash_engine import ClashModel, ClashRule, rule_from_config, run_clash_detection
from app.services.georef_checker import (
    GeorefTolerances,
    ModelGeoref,
    extract_model_georef,
    normalize_epsg,
    run_georef_checks,
)
from app.services.gltf_converter import GlbResult, convert_ifc_to_glb
from app.services.ifc_model import (
    GeometryScan,
    ModelInspection,
    compute_geometry_scan,
    inspect_model,
    location_dict,
)
from app.services.qa_ids import IdsRunResult, run_ids_ruleset

logger = get_logger(__name__)


class AuditPipelineError(RuntimeError):
    """Raised when an audit run fails (after its failure has been persisted)."""


@dataclass(frozen=True)
class _ModelInput:
    """Detached snapshot of an ``AuditModel`` row used inside the pipeline."""

    id: uuid.UUID
    filename: str
    discipline: Discipline
    s3_key_ifc: str
    s3_key_glb: str
    ids_s3_key: str | None
    ids_filename: str | None
    created_at: datetime


@dataclass
class _ModelWork:
    model: _ModelInput
    ifc_path: Path
    ids_path: Path
    inspection: ModelInspection
    ids_result: IdsRunResult
    scan: GeometryScan | None = None
    georef: ModelGeoref | None = None
    glb: GlbResult | None = None


def _set_progress(audit_id: uuid.UUID, *, stage: str, progress: int) -> None:
    with session_scope() as db:
        audit = db.get(AuditRun, audit_id)
        if audit is not None and audit.status == AuditStatus.RUNNING:
            audit.stage = stage
            audit.progress = progress


def _mark_failed(audit_id: uuid.UUID, error: str) -> None:
    with session_scope() as db:
        audit = db.get(AuditRun, audit_id)
        if audit is not None:
            audit.status = AuditStatus.FAILED
            audit.stage = "failed"
            audit.error_message = error[:2000]
            audit.completed_at = utcnow()


def _severity_order(issue: dict) -> tuple:
    source_rank = 0 if getattr(issue["source_type"], "value", issue["source_type"]) == "clash" else 1
    return (-int(issue["severity"]), source_rank, str(issue["title"]))


def _normalize_issue_payload(payload: dict) -> dict:
    """Coerce provenance fields to ORM-compatible Python types."""

    data = dict(payload)
    for key in ("model_a_id", "model_b_id"):
        value = data.get(key)
        if value is not None and not isinstance(value, uuid.UUID):
            try:
                data[key] = uuid.UUID(str(value))
            except (ValueError, TypeError):
                data[key] = None
    for key in ("model_a_discipline", "model_b_discipline"):
        value = data.get(key)
        if value is not None and not isinstance(value, Discipline):
            try:
                data[key] = Discipline(str(value))
            except ValueError:
                data[key] = None
    for key in ("model_a_name", "model_b_name"):
        data.setdefault(key, None)
    data.setdefault("status", IssueStatus.UNREVIEWED)
    data["review_history"] = []
    return data


def _fallback_georef(work: _ModelWork) -> ModelGeoref:
    bounds_local = (
        work.scan.model_bounds.model_dump(mode="json") if work.scan and work.scan.model_bounds else None
    )
    return ModelGeoref(
        key=str(work.model.id),
        filename=work.model.filename,
        discipline=work.model.discipline,
        ifc_schema=work.inspection.ifc_schema,
        length_unit="UNKNOWN",
        length_unit_scale=1.0,
        bounds_local=bounds_local,
    )


def run_audit(audit_id: str, *, raise_on_error: bool = False) -> str:
    """Execute an audit run end to end.

    Returns the terminal status (``succeeded`` / ``failed`` / ``missing`` /
    current status when skipped).  When ``raise_on_error`` is true the original
    failure is re-raised as :class:`AuditPipelineError` (used by RQ so failed
    jobs are recorded in Redis).
    """

    settings = get_settings()
    storage = get_storage()
    audit_uuid = uuid.UUID(str(audit_id))

    with session_scope() as db:
        audit = db.get(AuditRun, audit_uuid)
        if audit is None:
            logger.warning("Audit %s no longer exists; skipping", audit_id)
            return "missing"
        if audit.status in (AuditStatus.SUCCEEDED, AuditStatus.FAILED):
            # Idempotent guard: never re-run a finished audit (e.g. RQ retry).
            return audit.status.value
        audit.status = AuditStatus.RUNNING
        audit.stage = "fetching models"
        audit.progress = 5
        audit.started_at = utcnow()
        audit.completed_at = None
        audit.error_message = None

        ifc_object_key = audit.ifc_object_key
        ids_object_key = audit.ids_object_key
        original_filename = audit.original_filename
        clash_set_ids = list(audit.clash_set_ids or [])
        rules: list[ClashRule] = []
        for raw_id in clash_set_ids:
            try:
                config = db.get(ClashSetConfig, uuid.UUID(str(raw_id)))
            except (ValueError, TypeError):
                config = None
            if config is not None:
                rules.append(rule_from_config(config))
        rule_names = [rule.name for rule in rules]

        model_rows = list(
            db.scalars(
                select(AuditModel)
                .where(AuditModel.audit_id == audit_uuid)
                .order_by(AuditModel.created_at.asc(), AuditModel.filename.asc())
            ).all()
        )
        if not model_rows:
            # Legacy audit rows created before the audit_models table existed.
            legacy = AuditModel(
                id=uuid.uuid4(),
                audit_id=audit_uuid,
                filename=original_filename,
                discipline=Discipline.OTHER,
                ifc_schema="",
                length_unit="",
                element_count=0,
                s3_key_ifc=ifc_object_key,
                s3_key_glb=f"audits/{audit_uuid}/model.glb",
                ids_s3_key=None,
                ids_filename=audit.ids_filename,
                created_at=utcnow(),
            )
            db.add(legacy)
            db.flush()
            model_rows = [legacy]

        single_model = len(model_rows) == 1
        model_inputs: list[_ModelInput] = []
        for row in model_rows:
            fallback_glb = (
                f"audits/{audit_uuid}/model.glb"
                if single_model
                else f"audits/{audit_uuid}/models/{row.id}/model.glb"
            )
            model_inputs.append(
                _ModelInput(
                    id=row.id,
                    filename=row.filename,
                    discipline=row.discipline,
                    s3_key_ifc=row.s3_key_ifc or ifc_object_key,
                    s3_key_glb=row.s3_key_glb or fallback_glb,
                    ids_s3_key=row.ids_s3_key,
                    ids_filename=row.ids_filename,
                    created_at=row.created_at,
                )
            )
        multi_model = len(model_inputs) > 1
        expected_epsg_raw = audit.expected_epsg or settings.expected_epsg

    try:
        normalized_expected: str | None = None
        if expected_epsg_raw:
            normalized_expected = normalize_epsg(expected_epsg_raw)
            if normalized_expected is None:
                raise ValueError(f"expected_epsg must look like 'EPSG:<code>', got {expected_epsg_raw!r}")
        works: list[_ModelWork] = []
        with tempfile.TemporaryDirectory(prefix="geobim-audit-") as tmp:
            workdir = Path(tmp)
            shared_ids_path: Path | None = None
            default_ids_path: Path | None = None
            if ids_object_key:
                shared_ids_path = workdir / "shared_rules.ids"
                storage.download_to_file(ids_object_key, shared_ids_path)

            total_models = len(model_inputs)
            for index, model in enumerate(model_inputs):
                _set_progress(
                    audit_uuid,
                    stage="inspecting models",
                    progress=12 + int(12 * index / max(total_models, 1)),
                )
                model_dir = workdir / f"model-{index:02d}-{model.id}"
                model_dir.mkdir(parents=True, exist_ok=True)
                ifc_path = model_dir / "source.ifc"
                storage.download_to_file(model.s3_key_ifc, ifc_path)

                if model.ids_s3_key:
                    ids_path = model_dir / "rules.ids"
                    storage.download_to_file(model.ids_s3_key, ids_path)
                elif shared_ids_path is not None:
                    ids_path = shared_ids_path
                else:
                    if default_ids_path is None:
                        if not settings.default_ids_path.is_file():
                            raise FileNotFoundError(
                                f"Default IDS ruleset missing: {settings.default_ids_path}"
                            )
                        default_ids_path = workdir / "default_rules.ids"
                        shutil.copyfile(settings.default_ids_path, default_ids_path)
                    ids_path = default_ids_path

                ifc = ifcopenshell.open(str(ifc_path))
                inspection = inspect_model(ifc)
                if not inspection.elements:
                    message = "The uploaded IFC model does not contain any physical elements"
                    if multi_model:
                        message = f"{message}: {model.filename}"
                    raise ValueError(message)

                _set_progress(
                    audit_uuid,
                    stage="running IDS checks",
                    progress=28 + int(14 * index / max(total_models, 1)),
                )
                ids_result = run_ids_ruleset(
                    ifc_path,
                    ids_path,
                    model_key=str(model.id) if multi_model else None,
                    model_id=model.id,
                    discipline=model.discipline,
                    filename=model.filename,
                )
                works.append(
                    _ModelWork(
                        model=model,
                        ifc_path=ifc_path,
                        ids_path=ids_path,
                        inspection=inspection,
                        ids_result=ids_result,
                    )
                )

            _set_progress(audit_uuid, stage="running clash detection", progress=48)
            clash_models = [
                ClashModel(
                    ifc_path=work.ifc_path,
                    model_id=work.model.id,
                    filename=work.model.filename,
                    discipline=work.model.discipline,
                )
                for work in works
            ]
            clash_result = run_clash_detection(clash_models, rules)

            _set_progress(audit_uuid, stage="computing model bounds", progress=60)
            target_guids: dict[uuid.UUID, set[str]] = {work.model.id: set() for work in works}
            for work in works:
                for ids_issue in work.ids_result.issues:
                    guid = ids_issue.get("ifc_global_id")
                    if guid:
                        target_guids[work.model.id].add(str(guid))
            for clash_issue in clash_result.issues:
                for model_key, guid_key in (
                    ("model_a_id", "ifc_global_id"),
                    ("model_b_id", "related_global_id"),
                ):
                    guid = clash_issue.get(guid_key)
                    if not guid:
                        continue
                    raw_model_id = clash_issue.get(model_key)
                    if raw_model_id is None:
                        for guids in target_guids.values():
                            guids.add(str(guid))
                        continue
                    try:
                        model_uuid = (
                            raw_model_id
                            if isinstance(raw_model_id, uuid.UUID)
                            else uuid.UUID(str(raw_model_id))
                        )
                    except (ValueError, TypeError):
                        continue
                    if model_uuid in target_guids:
                        target_guids[model_uuid].add(str(guid))

            for work in works:
                work.scan = compute_geometry_scan(
                    work.ifc_path, target_global_ids=target_guids[work.model.id]
                )
                # Anchor IDS issues on the failing element's bounding-box centre so
                # the SceneView and BCF viewpoints can fly to them.
                for ids_issue in work.ids_result.issues:
                    if ids_issue.get("location") is None:
                        geom = work.scan.elements.get(str(ids_issue.get("ifc_global_id") or ""))
                        if geom is not None:
                            ids_issue["location"] = location_dict(geom.center)

            _set_progress(audit_uuid, stage="checking georeferencing", progress=70)
            for work in works:
                try:
                    work.georef = extract_model_georef(
                        work.ifc_path,
                        key=str(work.model.id),
                        filename=work.model.filename,
                        discipline=work.model.discipline,
                        bounds_local=work.scan.model_bounds,
                    )
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("Georeferencing extraction failed for %s: %s", work.model.filename, exc)
                    work.georef = _fallback_georef(work)

            georef_status: GeorefStatus | None = None
            georef_report: dict | None = None
            georef_issues: list[dict] = []
            if multi_model:
                tolerances = GeorefTolerances(
                    origin_m=settings.georef_origin_tolerance_m,
                    scale=settings.georef_scale_tolerance,
                    grid_north_deg=settings.georef_grid_north_tolerance_deg,
                )
                try:
                    georef_result = run_georef_checks(
                        [work.georef for work in works if work.georef is not None],
                        expected_epsg=normalized_expected,
                        tolerances=tolerances,
                    )
                except Exception as exc:
                    # Never abort the pipeline (or GLB conversion) on georeferencing errors.
                    logger.exception("Georeferencing checks failed: %s", exc)
                    georef_status = GeorefStatus.FAIL
                    georef_report = {
                        "status": GeorefStatus.FAIL.value,
                        "error": f"{type(exc).__name__}: {exc}",
                        "expected_epsg": normalized_expected,
                        "tolerances": {
                            "origin_m": tolerances.origin_m,
                            "scale": tolerances.scale,
                            "grid_north_deg": tolerances.grid_north_deg,
                        },
                        "counts": {"warn": 0, "fail": 0, "total": 0},
                        "models": [
                            work.georef.to_geolocation_dict() for work in works if work.georef is not None
                        ],
                        "checks": [],
                        "pairwise": [],
                    }
                else:
                    georef_status = georef_result.status
                    georef_report = georef_result.report
                    georef_issues = georef_result.issues

            _set_progress(audit_uuid, stage="converting models to GLB", progress=80)
            for work in works:
                glb_path = work.ifc_path.parent / "model.glb"
                glb = convert_ifc_to_glb(work.ifc_path, glb_path)
                storage.put_file(work.model.s3_key_glb, glb_path, "model/gltf-binary")
                work.glb = glb

            _set_progress(audit_uuid, stage="saving results", progress=92)
            if multi_model:
                total_checks = sum(work.ids_result.summary.total_checks for work in works)
                passed_checks = sum(work.ids_result.summary.passed_checks for work in works)
                failed_checks = sum(work.ids_result.summary.failed_checks for work in works)
                specs_total = sum(work.ids_result.summary.specs_total for work in works)
                specs_passed = sum(work.ids_result.summary.specs_passed for work in works)
                aggregate_ids = IdsSummary(
                    title=f"Federated IDS — {len(works)} models",
                    specs_total=specs_total,
                    specs_passed=specs_passed,
                    total_checks=total_checks,
                    passed_checks=passed_checks,
                    failed_checks=failed_checks,
                    accuracy_pct=(
                        round(100.0 * passed_checks / total_checks, 2) if total_checks > 0 else None
                    ),
                )
            else:
                aggregate_ids = works[0].ids_result.summary

            report_key = f"audits/{audit_uuid}/ids_report.json"
            if multi_model:
                combined_report = {
                    "audit_id": str(audit_uuid),
                    "title": aggregate_ids.title,
                    "summary": aggregate_ids.model_dump(mode="json"),
                    "models": [
                        {
                            "model_id": str(work.model.id),
                            "filename": work.model.filename,
                            "discipline": work.model.discipline.value,
                            "ids_filename": work.model.ids_filename,
                            "report": work.ids_result.report,
                        }
                        for work in works
                    ],
                }
                aggregate_report_text = json.dumps(combined_report, indent=2, ensure_ascii=False, default=str)
                for work in works:
                    per_model_key = f"audits/{audit_uuid}/models/{work.model.id}/ids_report.json"
                    storage.put_bytes(
                        per_model_key, work.ids_result.report_text.encode("utf-8"), "application/json"
                    )
            else:
                aggregate_report_text = works[0].ids_result.report_text
            storage.put_bytes(report_key, aggregate_report_text.encode("utf-8"), "application/json")

        # Deterministic, duplicate-free issue list.
        issue_payloads = sorted(
            [
                *clash_result.issues,
                *(issue for work in works for issue in work.ids_result.issues),
                *georef_issues,
            ],
            key=_severity_order,
        )
        seen_fingerprints: set[str] = set()
        unique_payloads: list[dict] = []
        for payload in issue_payloads:
            fp = str(payload["fingerprint"])
            if fp in seen_fingerprints:
                logger.debug("Dropping duplicate issue fingerprint %s", fp)
                continue
            seen_fingerprints.add(fp)
            unique_payloads.append(_normalize_issue_payload(payload))

        model_summaries: list[ModelSummary] = []
        for work in works:
            assert work.scan is not None and work.georef is not None and work.glb is not None
            bounds_global = (
                Bounds.model_validate(work.georef.bounds_global) if work.georef.bounds_global else None
            )
            model_summaries.append(
                ModelSummary(
                    id=str(work.model.id),
                    filename=work.model.filename,
                    discipline=work.model.discipline,
                    ifc_schema=work.inspection.ifc_schema,
                    length_unit=work.georef.length_unit,
                    element_count=work.inspection.total_elements,
                    ids=work.ids_result.summary,
                    accuracy_pct=work.ids_result.summary.accuracy_pct,
                    glb=GlbSummary(
                        converter=work.glb.converter,
                        node_count=work.glb.node_count,
                        size_bytes=work.glb.size_bytes,
                    ),
                    bounds_local=work.scan.model_bounds,
                    bounds_global=bounds_global,
                    georeferenced=work.georef.georeferenced,
                )
            )

        ifc_classes: dict[str, int] = {}
        for work in works:
            for ifc_class, count in work.inspection.ifc_classes.items():
                ifc_classes[ifc_class] = ifc_classes.get(ifc_class, 0) + count
        schemas = sorted({work.inspection.ifc_schema for work in works})
        local_bounds = [
            work.scan.model_bounds
            for work in works
            if work.scan is not None and work.scan.model_bounds is not None
        ]
        model_bounds: Bounds | None = None
        if local_bounds:
            model_bounds = Bounds(
                min=[min(bound.min[axis] for bound in local_bounds) for axis in range(3)],
                max=[max(bound.max[axis] for bound in local_bounds) for axis in range(3)],
            )
        assert works[0].glb is not None
        aggregate_glb = GlbSummary(
            converter=works[0].glb.converter,
            node_count=sum(work.glb.node_count for work in works if work.glb is not None),
            size_bytes=sum(work.glb.size_bytes for work in works if work.glb is not None),
        )
        summary = AuditSummary(
            ifc_schema=schemas[0] if len(schemas) == 1 else "MIXED",
            ifc_classes=dict(sorted(ifc_classes.items())),
            model_bounds=model_bounds,
            elements=[element for work in works for element in work.inspection.elements],
            scene=SceneInfo(
                origin_lon=settings.scene_origin_lon,
                origin_lat=settings.scene_origin_lat,
                origin_z=settings.scene_origin_z,
                origin_label=settings.scene_origin_label,
            ),
            glb=aggregate_glb,
            ids=aggregate_ids,
            clash=clash_result.summary,
            models=model_summaries,
        )

        with session_scope() as db:
            audit = db.get(AuditRun, audit_uuid)
            if audit is None:
                return "missing"
            db.execute(delete(Issue).where(Issue.audit_run_id == audit_uuid))
            now = utcnow()
            for payload in unique_payloads:
                db.add(Issue(audit_run_id=audit_uuid, created_at=now, updated_at=now, **payload))
            for work in works:
                assert work.scan is not None and work.georef is not None and work.glb is not None
                row = db.get(AuditModel, work.model.id)
                if row is None:
                    row = AuditModel(
                        id=work.model.id,
                        audit_id=audit_uuid,
                        filename=work.model.filename,
                        discipline=work.model.discipline,
                        ifc_schema=work.inspection.ifc_schema,
                        length_unit=work.georef.length_unit,
                        element_count=work.inspection.total_elements,
                        s3_key_ifc=work.model.s3_key_ifc,
                        s3_key_glb=work.model.s3_key_glb,
                        ids_s3_key=work.model.ids_s3_key,
                        ids_filename=work.model.ids_filename,
                        created_at=work.model.created_at,
                    )
                    db.add(row)
                row.ifc_schema = work.inspection.ifc_schema
                row.length_unit = work.georef.length_unit
                row.element_count = work.inspection.total_elements
                row.s3_key_glb = work.model.s3_key_glb
                row.ids_summary = work.ids_result.summary.model_dump(mode="json")
                row.accuracy_pct = work.ids_result.summary.accuracy_pct
                row.glb_node_count = work.glb.node_count
                row.glb_size_bytes = work.glb.size_bytes
                row.bounds_local = (
                    work.scan.model_bounds.model_dump(mode="json")
                    if work.scan.model_bounds is not None
                    else None
                )
                row.bounds_global = work.georef.bounds_global
                row.geolocation = work.georef.to_geolocation_dict()
            audit.status = AuditStatus.SUCCEEDED
            audit.stage = "completed"
            audit.progress = 100
            audit.completed_at = now
            audit.error_message = None
            audit.glb_object_key = works[0].model.s3_key_glb
            audit.report_object_key = report_key
            audit.clash_set_names = rule_names
            audit.total_elements = sum(work.inspection.total_elements for work in works)
            audit.total_checks = aggregate_ids.total_checks
            audit.passed_checks = aggregate_ids.passed_checks
            audit.failed_checks = aggregate_ids.failed_checks
            audit.accuracy_pct = aggregate_ids.accuracy_pct
            audit.specs_total = aggregate_ids.specs_total
            audit.specs_passed = aggregate_ids.specs_passed
            audit.georef_status = georef_status
            audit.georef_report = georef_report
            audit.expected_epsg = normalized_expected
            audit.summary = summary.model_dump(mode="json")

        logger.info(
            "Audit %s succeeded: %d model(s), %d elements, %d IDS checks (%.2f%%), "
            "%d unique clashes, %d issues, georef=%s",
            audit_id,
            len(works),
            sum(work.inspection.total_elements for work in works),
            aggregate_ids.total_checks,
            aggregate_ids.accuracy_pct or 0.0,
            clash_result.summary.unique_clashes,
            len(unique_payloads),
            georef_status.value if georef_status is not None else "n/a",
        )
        return AuditStatus.SUCCEEDED.value

    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        logger.exception("Audit %s failed: %s", audit_id, message)
        _mark_failed(audit_uuid, message)
        if raise_on_error:
            raise AuditPipelineError(message) from exc
        return AuditStatus.FAILED.value
