"""Audit pipeline: fetch model -> IFC introspection -> IDS -> clash -> GLB -> persist.

The pipeline is transport-agnostic: it is executed inline by the API when
``TASK_MODE=inline`` and by the RQ worker in containerised deployments.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from pathlib import Path

import ifcopenshell
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.models.audit import AuditRun, ClashSetConfig, Issue, utcnow
from app.models.enums import AuditStatus, IssueStatus
from app.schemas import AuditSummary, GlbSummary, SceneInfo
from app.services.clash_engine import ClashRule, rule_from_config, run_clash_detection
from app.services.gltf_converter import convert_ifc_to_glb
from app.services.ifc_model import compute_geometry_scan, inspect_model, location_dict
from app.services.qa_ids import run_ids_ruleset, unique_guids

logger = get_logger(__name__)


class AuditPipelineError(RuntimeError):
    """Raised when an audit run fails (after its failure has been persisted)."""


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
        audit.stage = "fetching model"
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

    try:
        with tempfile.TemporaryDirectory(prefix="geobim-audit-") as tmp:
            workdir = Path(tmp)
            ifc_path = workdir / "source.ifc"
            ids_path = workdir / "rules.ids"

            storage.download_to_file(ifc_object_key, ifc_path)
            if ids_object_key:
                storage.download_to_file(ids_object_key, ids_path)
            else:
                if not settings.default_ids_path.is_file():
                    raise FileNotFoundError(f"Default IDS ruleset missing: {settings.default_ids_path}")
                shutil.copyfile(settings.default_ids_path, ids_path)

            _set_progress(audit_uuid, stage="inspecting model", progress=12)
            ifc = ifcopenshell.open(str(ifc_path))
            inspection = inspect_model(ifc)
            if not inspection.elements:
                raise ValueError("The uploaded IFC model does not contain any physical elements")

            _set_progress(audit_uuid, stage="running IDS checks", progress=28)
            ids_result = run_ids_ruleset(ifc_path, ids_path)
            # Report the user-facing original filename, not the temp download path.
            ids_result.report["filename"] = original_filename
            ids_result.report["filepath"] = original_filename
            ids_result.report_text = json.dumps(ids_result.report, indent=2, ensure_ascii=False, default=str)

            _set_progress(audit_uuid, stage="running clash detection", progress=48)
            clash_result = run_clash_detection(ifc_path, rules)

            _set_progress(audit_uuid, stage="computing model bounds", progress=68)
            target_guids: set[str] = set(unique_guids(ids_result.issues))
            for clash_issue in clash_result.issues:
                for key in ("ifc_global_id", "related_global_id"):
                    if clash_issue.get(key):
                        target_guids.add(str(clash_issue[key]))
            scan = compute_geometry_scan(ifc_path, target_global_ids=target_guids)

            # Anchor IDS issues on the failing element's bounding-box centre so
            # the SceneView and BCF viewpoints can fly to them.
            for ids_issue in ids_result.issues:
                if ids_issue.get("location") is None:
                    geom = scan.elements.get(str(ids_issue.get("ifc_global_id") or ""))
                    if geom is not None:
                        ids_issue["location"] = location_dict(geom.center)

            _set_progress(audit_uuid, stage="converting model to GLB", progress=78)
            glb_path = workdir / "model.glb"
            glb = convert_ifc_to_glb(ifc_path, glb_path)
            glb_key = f"audits/{audit_uuid}/model.glb"
            storage.put_file(glb_key, glb_path, "model/gltf-binary")

            _set_progress(audit_uuid, stage="saving results", progress=92)
            report_key = f"audits/{audit_uuid}/ids_report.json"
            storage.put_bytes(report_key, ids_result.report_text.encode("utf-8"), "application/json")

        # Deterministic, duplicate-free issue list.
        issue_payloads = sorted([*clash_result.issues, *ids_result.issues], key=_severity_order)
        seen_fingerprints: set[str] = set()
        unique_payloads: list[dict] = []
        for payload in issue_payloads:
            fp = str(payload["fingerprint"])
            if fp in seen_fingerprints:
                logger.debug("Dropping duplicate issue fingerprint %s", fp)
                continue
            seen_fingerprints.add(fp)
            payload = dict(payload)
            payload.setdefault("status", IssueStatus.UNREVIEWED)
            payload["review_history"] = []
            unique_payloads.append(payload)

        ids_summary = ids_result.summary
        summary = AuditSummary(
            ifc_schema=inspection.ifc_schema,
            ifc_classes=inspection.ifc_classes,
            model_bounds=scan.model_bounds,
            elements=inspection.elements,
            scene=SceneInfo(
                origin_lon=settings.scene_origin_lon,
                origin_lat=settings.scene_origin_lat,
                origin_z=settings.scene_origin_z,
                origin_label=settings.scene_origin_label,
            ),
            glb=GlbSummary(
                converter=glb.converter,
                node_count=glb.node_count,
                size_bytes=glb.size_bytes,
            ),
            ids=ids_summary,
            clash=clash_result.summary,
        )

        with session_scope() as db:
            audit = db.get(AuditRun, audit_uuid)
            if audit is None:
                return "missing"
            db.execute(delete(Issue).where(Issue.audit_run_id == audit_uuid))
            now = utcnow()
            for payload in unique_payloads:
                db.add(Issue(audit_run_id=audit_uuid, created_at=now, updated_at=now, **payload))
            audit.status = AuditStatus.SUCCEEDED
            audit.stage = "completed"
            audit.progress = 100
            audit.completed_at = now
            audit.error_message = None
            audit.glb_object_key = glb_key
            audit.report_object_key = report_key
            audit.clash_set_names = rule_names
            audit.total_elements = inspection.total_elements
            audit.total_checks = ids_summary.total_checks
            audit.passed_checks = ids_summary.passed_checks
            audit.failed_checks = ids_summary.failed_checks
            audit.accuracy_pct = ids_summary.accuracy_pct
            audit.specs_total = ids_summary.specs_total
            audit.specs_passed = ids_summary.specs_passed
            audit.summary = summary.model_dump(mode="json")

        logger.info(
            "Audit %s succeeded: %d elements, %d IDS checks (%.2f%%), %d unique clashes, %d issues",
            audit_id,
            inspection.total_elements,
            ids_summary.total_checks,
            ids_summary.accuracy_pct or 0.0,
            clash_result.summary.unique_clashes,
            len(unique_payloads),
        )
        return AuditStatus.SUCCEEDED.value

    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        logger.exception("Audit %s failed: %s", audit_id, message)
        _mark_failed(audit_uuid, message)
        if raise_on_error:
            raise AuditPipelineError(message) from exc
        return AuditStatus.FAILED.value
