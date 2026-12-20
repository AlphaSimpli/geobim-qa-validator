"""Audit run endpoints: upload, demo run, status, scene GLB and deletion."""

from __future__ import annotations

import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.logging import get_logger
from app.core.storage import StorageError, ensure_storage_ready, get_storage
from app.models.audit import AuditRun, ClashSetConfig
from app.models.enums import AuditStatus
from app.schemas import AuditRunListResponse, AuditRunRead, AuditSummary, AuditUrls
from app.services.qa_ids import IdsValidationError, validate_ids_file
from app.services.scoring import compute_issue_stats
from app.workers.queue import QueueUnavailableError, enqueue_audit

router = APIRouter(tags=["audits"])
logger = get_logger(__name__)

IFC_HEADER_MARKER = b"ISO-10303-21"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def audit_to_read(db: Session, audit: AuditRun) -> AuditRunRead:
    """Serialize an audit row together with live issue KPIs and URLs."""

    prefix = get_settings().api_prefix.rstrip("/")
    base = f"{prefix}/audits/{audit.id}"
    succeeded = audit.status == AuditStatus.SUCCEEDED
    try:
        summary = AuditSummary.model_validate(audit.summary or {})
    except Exception:  # pragma: no cover - tolerate legacy/partial summaries
        summary = AuditSummary()
    urls = AuditUrls(
        self=base,
        issues=f"{base}/issues",
        model_glb=f"{base}/scene" if succeeded and audit.glb_object_key else None,
        bcf_export=f"{base}/exports/bcf" if succeeded else None,
        ids_report=f"{base}/exports/ids-report" if succeeded and audit.report_object_key else None,
    )
    return AuditRunRead(
        id=audit.id,
        name=audit.name,
        status=audit.status,
        stage=audit.stage,
        progress=audit.progress,
        error_message=audit.error_message,
        original_filename=audit.original_filename,
        ids_filename=audit.ids_filename,
        ids_source=audit.ids_source,
        clash_set_ids=list(audit.clash_set_ids or []),
        clash_set_names=list(audit.clash_set_names or []),
        total_elements=audit.total_elements,
        total_checks=audit.total_checks,
        passed_checks=audit.passed_checks,
        failed_checks=audit.failed_checks,
        accuracy_pct=audit.accuracy_pct,
        specs_total=audit.specs_total,
        specs_passed=audit.specs_passed,
        summary=summary,
        stats=compute_issue_stats(db, audit.id),
        urls=urls,
        created_at=audit.created_at,
        started_at=audit.started_at,
        completed_at=audit.completed_at,
    )


def _get_audit_or_404(db: Session, audit_id: uuid.UUID) -> AuditRun:
    audit = db.get(AuditRun, audit_id)
    if audit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audit run not found")
    return audit


def _parse_clash_set_ids(raw_values: list[str] | None) -> list[str]:
    """Accept repeated form fields and/or comma-separated values."""

    parsed: list[str] = []
    for value in raw_values or []:
        for part in str(value).split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in parsed:
                parsed.append(cleaned)
    return parsed


def _resolve_clash_configs(db: Session, raw_ids: list[str]) -> list[ClashSetConfig]:
    if not raw_ids:
        return list(
            db.scalars(
                select(ClashSetConfig)
                .where(ClashSetConfig.is_default.is_(True))
                .order_by(ClashSetConfig.name.asc())
            ).all()
        )
    configs: list[ClashSetConfig] = []
    for raw in raw_ids:
        try:
            config_id = uuid.UUID(raw)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid clash set id: {raw}",
            ) from exc
        config = db.get(ClashSetConfig, config_id)
        if config is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unknown clash set id: {raw}",
            )
        configs.append(config)
    return configs


def _launch_audit(
    db: Session,
    *,
    name: str,
    original_filename: str,
    ifc_bytes: bytes,
    ids_bytes: bytes | None,
    ids_filename: str | None,
    ids_source: str,
    clash_configs: list[ClashSetConfig],
) -> AuditRun:
    """Persist artifacts + audit row, then schedule the pipeline."""

    storage = get_storage()
    audit_id = uuid.uuid4()
    ifc_key = f"audits/{audit_id}/source.ifc"
    ids_key = f"audits/{audit_id}/rules.ids" if ids_bytes is not None else None
    audit = AuditRun(
        id=audit_id,
        name=name,
        original_filename=original_filename,
        ifc_object_key=ifc_key,
        ids_object_key=ids_key,
        ids_source=ids_source,
        ids_filename=ids_filename,
        clash_set_ids=[str(config.id) for config in clash_configs],
        clash_set_names=[config.name for config in clash_configs],
        status=AuditStatus.QUEUED,
        stage="queued",
        progress=0,
        summary={},
    )
    try:
        ensure_storage_ready()
        storage.put_bytes(ifc_key, ifc_bytes, "model/ifc")
        if ids_bytes is not None and ids_key is not None:
            storage.put_bytes(ids_key, ids_bytes, "application/xml")
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Object storage is unavailable: {exc}",
        ) from exc

    db.add(audit)
    db.commit()

    try:
        enqueue_audit(str(audit_id))
    except QueueUnavailableError as exc:
        audit.status = AuditStatus.FAILED
        audit.stage = "failed"
        audit.error_message = str(exc)[:2000]
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Task queue is unavailable: {exc}",
        ) from exc

    # In inline mode the pipeline has already finished in another session.
    db.expire_all()
    refreshed = db.get(AuditRun, audit_id)
    assert refreshed is not None
    return refreshed


def _clean_name(name: str | None, fallback: str) -> str:
    cleaned = (name or "").strip()
    return (cleaned or fallback)[:200]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("", response_model=AuditRunRead, status_code=status.HTTP_201_CREATED)
def create_audit(
    file: UploadFile = File(..., description="IFC model to validate (.ifc)"),
    ids_file: UploadFile | None = File(None, description="Optional IDS 1.0 ruleset (.ids)"),
    name: str | None = Form(None),
    clash_set_ids: list[str] | None = Form(None),
    db: Session = Depends(get_db),
) -> AuditRunRead:
    """Upload an IFC model (and optional IDS ruleset) and start an audit run."""

    settings = get_settings()
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".ifc"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only .ifc files are accepted")
    ifc_bytes = file.file.read()
    if not ifc_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The uploaded IFC file is empty")
    if len(ifc_bytes) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"IFC file exceeds the {settings.max_upload_mb} MB upload limit",
        )
    if IFC_HEADER_MARKER not in ifc_bytes[:2048]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded file does not look like a STEP/IFC file (missing ISO-10303-21 header)",
        )

    ids_bytes: bytes | None = None
    ids_filename: str | None = None
    ids_source = "default"
    if ids_file is not None and (ids_file.filename or "").strip():
        ids_filename = Path(ids_file.filename or "").name
        if not ids_filename.lower().endswith((".ids", ".xml")):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="IDS ruleset must be a .ids file"
            )
        ids_bytes = ids_file.file.read()
        if not ids_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="The uploaded IDS file is empty"
            )
        if len(ids_bytes) > 5 * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="IDS ruleset is too large"
            )
        try:
            with _temp_ids_file(ids_bytes) as tmp_path:
                validate_ids_file(tmp_path)
        except IdsValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        ids_source = "uploaded"

    clash_configs = _resolve_clash_configs(db, _parse_clash_set_ids(clash_set_ids))
    audit = _launch_audit(
        db,
        name=_clean_name(name, Path(filename).stem or "IFC Audit"),
        original_filename=filename,
        ifc_bytes=ifc_bytes,
        ids_bytes=ids_bytes,
        ids_filename=ids_filename,
        ids_source=ids_source,
        clash_configs=clash_configs,
    )
    return audit_to_read(db, audit)


@router.post("/demo", response_model=AuditRunRead, status_code=status.HTTP_201_CREATED)
def create_demo_audit(db: Session = Depends(get_db)) -> AuditRunRead:
    """Run the bundled demo building against the default IDS and clash sets."""

    settings = get_settings()
    if not settings.demo_ifc_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Demo fixture is missing: {settings.demo_ifc_path}",
        )
    ids_bytes: bytes | None = None
    if settings.default_ids_path.is_file():
        ids_bytes = settings.default_ids_path.read_bytes()
    clash_configs = _resolve_clash_configs(db, [])
    audit = _launch_audit(
        db,
        name="Demo — GeoBIM Building Coordination Audit",
        original_filename=settings.demo_ifc_path.name,
        ifc_bytes=settings.demo_ifc_path.read_bytes(),
        ids_bytes=ids_bytes,
        ids_filename=settings.default_ids_path.name if ids_bytes is not None else None,
        ids_source="default",
        clash_configs=clash_configs,
    )
    return audit_to_read(db, audit)


@router.get("", response_model=AuditRunListResponse)
def list_audits(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> AuditRunListResponse:
    total = db.scalar(select(func.count()).select_from(AuditRun)) or 0
    audits = db.scalars(
        select(AuditRun).order_by(AuditRun.created_at.desc(), AuditRun.id.desc()).limit(limit).offset(offset)
    ).all()
    return AuditRunListResponse(
        items=[audit_to_read(db, audit) for audit in audits],
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.get("/{audit_id}", response_model=AuditRunRead)
def get_audit(audit_id: uuid.UUID, db: Session = Depends(get_db)) -> AuditRunRead:
    return audit_to_read(db, _get_audit_or_404(db, audit_id))


@router.delete("/{audit_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_audit(audit_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    audit = _get_audit_or_404(db, audit_id)
    storage = get_storage()
    keys = [audit.ifc_object_key, audit.ids_object_key, audit.glb_object_key, audit.report_object_key]
    for key in keys:
        if not key:
            continue
        try:
            storage.delete(key)
        except Exception as exc:
            logger.warning("Could not delete object %s for audit %s: %s", key, audit_id, exc)
    db.delete(audit)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{audit_id}/scene")
def get_audit_scene(audit_id: uuid.UUID, db: Session = Depends(get_db)) -> StreamingResponse:
    """Stream the GUID-named GLB model for the ArcGIS SceneView."""

    audit = _get_audit_or_404(db, audit_id)
    if audit.status != AuditStatus.SUCCEEDED or not audit.glb_object_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Scene is not available (audit status: {audit.status.value})",
        )
    storage = get_storage()
    try:
        if not storage.exists(audit.glb_object_key):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scene artifact not found")
        chunks = storage.iter_bytes(audit.glb_object_key)
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return StreamingResponse(
        chunks,
        media_type="model/gltf-binary",
        headers={
            "Content-Disposition": f'inline; filename="geobim-{audit.id}.glb"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


@contextmanager
def _temp_ids_file(data: bytes) -> Iterator[Path]:
    with tempfile.NamedTemporaryFile(prefix="geobim-ids-", suffix=".ids", delete=False) as handle:
        handle.write(data)
        temp_name = handle.name
    path = Path(temp_name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


__all__ = ["audit_to_read", "router"]
