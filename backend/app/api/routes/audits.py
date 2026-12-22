"""Audit run endpoints: upload, demo run, status, scene GLB and deletion."""

from __future__ import annotations

import json
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_db
from app.core.logging import get_logger
from app.core.storage import StorageError, ensure_storage_ready, get_storage
from app.models.audit import AuditModel, AuditRun, ClashSetConfig, Issue, utcnow
from app.models.enums import AuditStatus, Discipline
from app.schemas import (
    AuditModelRead,
    AuditRunListResponse,
    AuditRunRead,
    AuditSummary,
    AuditUrls,
    GeorefCounts,
    GeorefReportRead,
    GeorefSummary,
)
from app.services.georef_checker import normalize_epsg
from app.services.qa_ids import IdsValidationError, validate_ids_file
from app.services.scoring import compute_issue_stats
from app.workers.queue import QueueUnavailableError, enqueue_audit

router = APIRouter(tags=["audits"])
logger = get_logger(__name__)

IFC_HEADER_MARKER = b"ISO-10303-21"
MAX_FEDERATED_MODELS = 20
FEDERATED_DEMO_EPSG = "EPSG:26918"
FEDERATED_DEMO_FIXTURES: tuple[tuple[str, Discipline], ...] = (
    ("federated_arch.ifc", Discipline.ARCH),
    ("federated_str.ifc", Discipline.STR),
    ("federated_mep.ifc", Discipline.MEP),
)


@dataclass
class _PendingModel:
    filename: str
    discipline: Discipline
    ifc_bytes: bytes
    ids_bytes: bytes | None = None
    ids_filename: str | None = None


@dataclass
class _ModelMetadata:
    filename: str
    discipline: Discipline
    ids_filename: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_georef_summary(audit: AuditRun) -> GeorefSummary | None:
    report = audit.georef_report
    if not isinstance(report, dict) or not report:
        return None
    report_models = [item for item in (report.get("models") or []) if isinstance(item, dict)]
    georeferenced = sum(1 for item in report_models if item.get("georeferenced") is True)
    counts_raw = report.get("counts") if isinstance(report.get("counts"), dict) else {}
    pairwise = [item for item in (report.get("pairwise") or []) if isinstance(item, dict)]
    overlap_pairs = [item for item in pairwise if item.get("bounds_overlap") is not None]
    pairwise_ok = all(bool(item.get("bounds_overlap")) for item in overlap_pairs) if overlap_pairs else None
    status = report.get("status") or (audit.georef_status.value if audit.georef_status else None)
    return GeorefSummary(
        status=status,
        expected_epsg=report.get("expected_epsg") or audit.expected_epsg,
        counts=GeorefCounts(
            warn=int(counts_raw.get("warn", 0) or 0),
            fail=int(counts_raw.get("fail", 0) or 0),
            total=int(counts_raw.get("total", 0) or 0),
        ),
        model_count=len(report_models) or len(audit.models),
        georeferenced_count=georeferenced,
        all_georeferenced=bool(report_models) and georeferenced == len(report_models),
        pairwise_ok=pairwise_ok,
        error=str(report["error"]) if report.get("error") else None,
    )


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
        georef_status=audit.georef_status,
        georef_summary=_build_georef_summary(audit),
        georef_report=audit.georef_report,
        expected_epsg=audit.expected_epsg,
        summary=summary,
        models=[AuditModelRead.model_validate(model) for model in audit.models],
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


def _validate_ifc_upload(upload: UploadFile, settings: Settings) -> tuple[str, bytes]:
    filename = (upload.filename or "").strip()
    if not filename.lower().endswith(".ifc"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only .ifc files are accepted")
    ifc_bytes = upload.file.read()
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
    return filename, ifc_bytes


def _validate_ids_upload(upload: UploadFile) -> tuple[str, bytes]:
    ids_filename = Path(upload.filename or "").name
    if not ids_filename.lower().endswith((".ids", ".xml")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="IDS ruleset must be a .ids file")
    ids_bytes = upload.file.read()
    if not ids_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The uploaded IDS file is empty")
    if len(ids_bytes) > 5 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="IDS ruleset is too large"
        )
    try:
        with _temp_ids_file(ids_bytes) as tmp_path:
            validate_ids_file(tmp_path)
    except IdsValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ids_filename, ids_bytes


def _parse_disciplines(raw_values: list[str] | None, singular: str | None, count: int) -> list[Discipline]:
    values: list[str] = []
    for value in raw_values or []:
        for part in str(value).split(","):
            cleaned = part.strip()
            if cleaned:
                values.append(cleaned)
    if values and len(values) != count:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Expected {count} discipline value(s) for {count} IFC file(s), got {len(values)}",
        )
    if not values and singular and singular.strip():
        values = [singular.strip()] * count
    if not values:
        return [Discipline.OTHER] * count
    parsed: list[Discipline] = []
    allowed = ", ".join(member.value for member in Discipline)
    for value in values:
        try:
            parsed.append(Discipline(value.upper()))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid discipline '{value}'. Allowed: {allowed}",
            ) from exc
    return parsed


def _parse_expected_epsg(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    normalized = normalize_epsg(raw)
    if normalized is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="expected_epsg must look like 'EPSG:<code>' (for example 'EPSG:26918')",
        )
    return normalized


def _parse_models_metadata(raw: str | None) -> list[_ModelMetadata] | None:
    """Parse the optional JSON ``models`` metadata form field."""

    if raw is None or not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"models metadata must be valid JSON: {exc.msg}",
        ) from exc
    if not isinstance(payload, list) or not payload:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "models metadata must be a non-empty JSON array of "
                "{filename, discipline, ids_filename?} objects"
            ),
        )
    allowed = ", ".join(member.value for member in Discipline)
    parsed: list[_ModelMetadata] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"models[{index}] must be a JSON object",
            )
        filename_raw = item.get("filename")
        if not isinstance(filename_raw, str) or not filename_raw.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"models[{index}].filename is required",
            )
        filename = filename_raw.strip()
        if Path(filename).name != filename or "/" in filename or "\\" in filename:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"models[{index}].filename must be a plain file name",
            )
        if not filename.lower().endswith(".ifc"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"models[{index}].filename must end with .ifc",
            )

        discipline_raw = item.get("discipline")
        if not isinstance(discipline_raw, str) or not discipline_raw.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"models[{index}].discipline is required",
            )
        try:
            discipline = Discipline(discipline_raw.strip().upper())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid discipline '{discipline_raw}' in models[{index}]. Allowed: {allowed}",
            ) from exc

        ids_filename: str | None = None
        ids_raw = item.get("ids_filename")
        if ids_raw is not None:
            if not isinstance(ids_raw, str) or not ids_raw.strip():
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"models[{index}].ids_filename must be a non-empty string when provided",
                )
            ids_filename = ids_raw.strip()
            if Path(ids_filename).name != ids_filename or "/" in ids_filename or "\\" in ids_filename:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"models[{index}].ids_filename must be a plain file name",
                )
            if not ids_filename.lower().endswith((".ids", ".xml")):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"models[{index}].ids_filename must be a .ids file",
                )
        parsed.append(_ModelMetadata(filename=filename, discipline=discipline, ids_filename=ids_filename))

    seen: set[str] = set()
    for entry in parsed:
        if entry.filename in seen:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Duplicate filename in models metadata: {entry.filename}",
            )
        seen.add(entry.filename)
    return parsed


def _align_models_metadata(
    metadata: list[_ModelMetadata], ifc_uploads: list[tuple[str, bytes]]
) -> list[_ModelMetadata]:
    if len(metadata) != len(ifc_uploads):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Expected {len(ifc_uploads)} models metadata entr(y/ies) for "
                f"{len(ifc_uploads)} IFC file(s), got {len(metadata)}"
            ),
        )
    uploaded_names = [Path(name).name for name, _ in ifc_uploads]
    by_name = {entry.filename: entry for entry in metadata}
    if len(set(uploaded_names)) == len(uploaded_names) and set(uploaded_names) == set(by_name):
        return [by_name[name] for name in uploaded_names]
    if all(entry.filename == name for entry, name in zip(metadata, uploaded_names, strict=True)):
        return list(metadata)
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=(
            "models metadata filenames must match the uploaded IFC files "
            f"(metadata: {[entry.filename for entry in metadata]}, uploads: {uploaded_names})"
        ),
    )


def _resolve_per_model_ids(
    metadata: list[_ModelMetadata] | None,
    ifc_count: int,
    submitted_ids: list[UploadFile],
    shared_ids_bytes: bytes | None,
    shared_ids_filename: str | None,
) -> list[tuple[str, bytes] | None]:
    slots: list[tuple[str, bytes] | None] = [None] * ifc_count
    if metadata is not None and any(entry.ids_filename for entry in metadata):
        uploads_by_name: dict[str, UploadFile] = {}
        for upload in submitted_ids:
            name = Path(upload.filename or "").name
            if name in uploads_by_name:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Duplicate per-model IDS file name: {name}",
                )
            uploads_by_name[name] = upload
        referenced: set[str] = set()
        for index, entry in enumerate(metadata):
            if entry.ids_filename is None:
                continue
            referenced.add(entry.ids_filename)
            upload = uploads_by_name.get(entry.ids_filename)
            if upload is None:
                if shared_ids_bytes is not None and shared_ids_filename == entry.ids_filename:
                    continue
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=(
                        f"models metadata references IDS file '{entry.ids_filename}' "
                        "which was not uploaded via ids_files"
                    ),
                )
            slots[index] = _validate_ids_upload(upload)
        unreferenced = sorted(set(uploads_by_name) - referenced)
        if unreferenced:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=("ids_files upload(s) not referenced in models metadata: " + ", ".join(unreferenced)),
            )
        return slots
    if submitted_ids:
        if len(submitted_ids) != ifc_count:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"Expected {ifc_count} per-model IDS file(s) aligned with the "
                    f"{ifc_count} IFC file(s), got {len(submitted_ids)}"
                ),
            )
        for index, upload in enumerate(submitted_ids):
            slots[index] = _validate_ids_upload(upload)
    return slots


def _launch_audit(
    db: Session,
    *,
    name: str,
    models: list[_PendingModel],
    shared_ids_bytes: bytes | None,
    shared_ids_filename: str | None,
    ids_source: str,
    clash_configs: list[ClashSetConfig],
    expected_epsg: str | None,
) -> AuditRun:
    """Persist artifacts + audit/model rows, then schedule the pipeline."""

    storage = get_storage()
    audit_id = uuid.uuid4()
    single_model = len(models) == 1
    if single_model and models[0].ids_bytes is not None and shared_ids_bytes is None:
        shared_ids_bytes = models[0].ids_bytes
        shared_ids_filename = models[0].ids_filename

    shared_ids_key = f"audits/{audit_id}/rules.ids" if shared_ids_bytes is not None else None
    now = utcnow()
    audit_models: list[AuditModel] = []
    upload_plan: list[tuple[str, bytes, str]] = []

    for pending in models:
        model_id = uuid.uuid4()
        if single_model:
            ifc_key = f"audits/{audit_id}/source.ifc"
            glb_key = f"audits/{audit_id}/model.glb"
            ids_key: str | None = None
        else:
            ifc_key = f"audits/{audit_id}/models/{model_id}/source.ifc"
            glb_key = f"audits/{audit_id}/models/{model_id}/model.glb"
            if pending.ids_bytes is not None:
                ids_key = f"audits/{audit_id}/models/{model_id}/rules.ids"
            else:
                ids_key = None
        upload_plan.append((ifc_key, pending.ifc_bytes, "model/ifc"))
        if ids_key is not None and pending.ids_bytes is not None:
            upload_plan.append((ids_key, pending.ids_bytes, "application/xml"))

        if not single_model and pending.ids_bytes is not None:
            effective_ids_filename = pending.ids_filename
        elif shared_ids_bytes is not None:
            effective_ids_filename = shared_ids_filename
        else:
            effective_ids_filename = pending.ids_filename

        audit_models.append(
            AuditModel(
                id=model_id,
                audit_id=audit_id,
                filename=pending.filename,
                discipline=pending.discipline,
                ifc_schema="",
                length_unit="",
                element_count=0,
                s3_key_ifc=ifc_key,
                s3_key_glb=glb_key,
                ids_s3_key=ids_key,
                ids_filename=effective_ids_filename,
                ids_summary=None,
                accuracy_pct=None,
                glb_node_count=0,
                glb_size_bytes=0,
                bounds_local=None,
                bounds_global=None,
                geolocation=None,
                created_at=now,
            )
        )

    if shared_ids_key is not None and shared_ids_bytes is not None:
        upload_plan.append((shared_ids_key, shared_ids_bytes, "application/xml"))

    per_model_names = [pending.ids_filename for pending in models if pending.ids_filename]
    if shared_ids_bytes is not None:
        audit_ids_filename = shared_ids_filename
    elif per_model_names:
        audit_ids_filename = ", ".join(per_model_names)[:255]
    else:
        audit_ids_filename = None

    audit = AuditRun(
        id=audit_id,
        name=name,
        original_filename=models[0].filename,
        ifc_object_key=audit_models[0].s3_key_ifc,
        ids_object_key=shared_ids_key,
        ids_source=ids_source,
        ids_filename=audit_ids_filename,
        clash_set_ids=[str(config.id) for config in clash_configs],
        clash_set_names=[config.name for config in clash_configs],
        status=AuditStatus.QUEUED,
        stage="queued",
        progress=0,
        expected_epsg=expected_epsg,
        summary={},
    )
    try:
        ensure_storage_ready()
        for key, data, content_type in upload_plan:
            storage.put_bytes(key, data, content_type)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Object storage is unavailable: {exc}",
        ) from exc

    db.add(audit)
    db.add_all(audit_models)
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
    file: UploadFile | None = File(
        None, description="Primary IFC model to validate (.ifc); may also be sent via files"
    ),
    files: list[UploadFile] | None = File(
        None, description="Additional IFC models for federated coordination (.ifc)"
    ),
    models: str | None = Form(
        None,
        description=(
            "Optional JSON array of model metadata objects: "
            '[{"filename": "arch.ifc", "discipline": "ARCH", "ids_filename": "arch.ids"}]'
        ),
    ),
    ids_file: UploadFile | None = File(None, description="Optional shared IDS 1.0 ruleset (.ids)"),
    ids_files: list[UploadFile] | None = File(
        None, description="Optional per-model IDS rulesets aligned with the IFC files"
    ),
    discipline: str | None = Form(None, description="Discipline applied to all uploaded models"),
    disciplines: list[str] | None = Form(
        None, description="Disciplines aligned with the IFC files (ARCH, STR, MEP, SITE, OTHER)"
    ),
    expected_epsg: str | None = Form(None, description="Expected EPSG code, e.g. EPSG:26918"),
    name: str | None = Form(None),
    clash_set_ids: list[str] | None = Form(None),
    db: Session = Depends(get_db),
) -> AuditRunRead:
    """Upload one or more IFC models and optional IDS ruleset(s), then start an audit.

    Single-model uploads remain fully backward compatible.  Federated uploads
    send the primary model as ``file`` (or all models via repeated ``files``),
    optionally with JSON ``models`` metadata, ``disciplines``, ``ids_file`` /
    ``ids_files`` and ``expected_epsg``.
    """

    settings = get_settings()
    ifc_uploads: list[tuple[str, bytes]] = []
    if file is not None and (file.filename or "").strip():
        ifc_uploads.append(_validate_ifc_upload(file, settings))
    for extra in files or []:
        if not (extra.filename or "").strip():
            continue
        ifc_uploads.append(_validate_ifc_upload(extra, settings))
    if not ifc_uploads:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one .ifc file is required (use 'file' or repeated 'files')",
        )
    if len(ifc_uploads) > MAX_FEDERATED_MODELS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"At most {MAX_FEDERATED_MODELS} IFC models can be audited at once",
        )

    parsed_metadata = _parse_models_metadata(models)
    aligned_metadata = (
        _align_models_metadata(parsed_metadata, ifc_uploads) if parsed_metadata is not None else None
    )

    shared_ids_bytes: bytes | None = None
    shared_ids_filename: str | None = None
    if ids_file is not None and (ids_file.filename or "").strip():
        shared_ids_filename, shared_ids_bytes = _validate_ids_upload(ids_file)

    submitted_ids = [upload for upload in (ids_files or []) if (upload.filename or "").strip()]
    per_model_ids = _resolve_per_model_ids(
        aligned_metadata,
        len(ifc_uploads),
        submitted_ids,
        shared_ids_bytes,
        shared_ids_filename,
    )
    parsed_expected_epsg = _parse_expected_epsg(expected_epsg)

    if aligned_metadata is not None:
        metadata_disciplines = [entry.discipline for entry in aligned_metadata]
        has_form_disciplines = bool((discipline or "").strip()) or any(
            str(value).strip() for value in (disciplines or [])
        )
        if has_form_disciplines:
            form_disciplines = _parse_disciplines(disciplines, discipline, len(ifc_uploads))
            if form_disciplines != metadata_disciplines:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Discipline form fields conflict with models metadata",
                )
        parsed_disciplines = metadata_disciplines
    else:
        parsed_disciplines = _parse_disciplines(disciplines, discipline, len(ifc_uploads))

    pending_models = [
        _PendingModel(
            filename=filename,
            discipline=parsed_disciplines[index],
            ifc_bytes=ifc_bytes,
            ids_bytes=per_model_ids[index][1] if per_model_ids[index] is not None else None,
            ids_filename=per_model_ids[index][0] if per_model_ids[index] is not None else None,
        )
        for index, (filename, ifc_bytes) in enumerate(ifc_uploads)
    ]
    ids_source = (
        "uploaded"
        if shared_ids_bytes is not None or any(ids is not None for ids in per_model_ids)
        else "default"
    )
    default_name = (
        Path(pending_models[0].filename).stem
        if len(pending_models) == 1
        else f"Federated Audit — {len(pending_models)} models"
    )
    clash_configs = _resolve_clash_configs(db, _parse_clash_set_ids(clash_set_ids))
    audit = _launch_audit(
        db,
        name=_clean_name(name, default_name),
        models=pending_models,
        shared_ids_bytes=shared_ids_bytes,
        shared_ids_filename=shared_ids_filename,
        ids_source=ids_source,
        clash_configs=clash_configs,
        expected_epsg=parsed_expected_epsg,
    )
    return audit_to_read(db, audit)


@router.post("/demo", response_model=AuditRunRead, status_code=status.HTTP_201_CREATED)
def create_demo_audit(db: Session = Depends(get_db)) -> AuditRunRead:
    """Run the bundled demo building against the default IDS and clash sets."""

    settings = get_settings()
    if not settings.demo_ifc_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Demo fixture is missing: {settings.demo_ifc_path}",
        )
    ids_bytes: bytes | None = None
    if settings.default_ids_path.is_file():
        ids_bytes = settings.default_ids_path.read_bytes()
    clash_configs = _resolve_clash_configs(db, [])
    audit = _launch_audit(
        db,
        name="Demo — GeoBIM Building Coordination Audit",
        models=[
            _PendingModel(
                filename=settings.demo_ifc_path.name,
                discipline=Discipline.OTHER,
                ifc_bytes=settings.demo_ifc_path.read_bytes(),
            )
        ],
        shared_ids_bytes=ids_bytes,
        shared_ids_filename=settings.default_ids_path.name if ids_bytes is not None else None,
        ids_source="default",
        clash_configs=clash_configs,
        expected_epsg=None,
    )
    return audit_to_read(db, audit)


@router.post("/demo-federated", response_model=AuditRunRead, status_code=status.HTTP_201_CREATED)
def create_demo_federated_audit(db: Session = Depends(get_db)) -> AuditRunRead:
    """Run the bundled ARCH + STR + MEP federated demo in EPSG:26918."""

    settings = get_settings()
    missing = [name for name, _ in FEDERATED_DEMO_FIXTURES if not (settings.samples_dir / name).is_file()]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Federated demo fixture(s) are missing: {', '.join(missing)}",
        )
    ids_bytes: bytes | None = None
    if settings.default_ids_path.is_file():
        ids_bytes = settings.default_ids_path.read_bytes()
    pending_models = [
        _PendingModel(
            filename=name,
            discipline=discipline,
            ifc_bytes=(settings.samples_dir / name).read_bytes(),
        )
        for name, discipline in FEDERATED_DEMO_FIXTURES
    ]
    clash_configs = _resolve_clash_configs(db, [])
    audit = _launch_audit(
        db,
        name="Federated Demo — ARCH + STR + MEP Coordination Audit",
        models=pending_models,
        shared_ids_bytes=ids_bytes,
        shared_ids_filename=settings.default_ids_path.name if ids_bytes is not None else None,
        ids_source="default",
        clash_configs=clash_configs,
        expected_epsg=FEDERATED_DEMO_EPSG,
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
    keys: set[str] = set()
    for key in (
        audit.ifc_object_key,
        audit.ids_object_key,
        audit.glb_object_key,
        audit.report_object_key,
    ):
        if key:
            keys.add(key)
    for model in audit.models:
        for key in (model.s3_key_ifc, model.s3_key_glb, model.ids_s3_key):
            if key:
                keys.add(key)
        keys.add(f"audits/{audit_id}/models/{model.id}/ids_report.json")
        keys.add(f"audits/{audit_id}/models/{model.id}/source.ifc")
        keys.add(f"audits/{audit_id}/models/{model.id}/model.glb")
    for key in sorted(keys):
        try:
            storage.delete(key)
        except Exception as exc:
            logger.warning("Could not delete object %s for audit %s: %s", key, audit_id, exc)
    db.execute(delete(Issue).where(Issue.audit_run_id == audit_id))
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


@router.get("/{audit_id}/georef", response_model=GeorefReportRead)
def get_audit_georef(audit_id: uuid.UUID, db: Session = Depends(get_db)) -> GeorefReportRead:
    """Return the structured georeferencing pre-flight report for an audit."""

    audit = _get_audit_or_404(db, audit_id)
    if audit.status != AuditStatus.SUCCEEDED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Georeferencing report is not available (audit status: {audit.status.value})",
        )
    report = audit.georef_report
    if not isinstance(report, dict) or not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Georeferencing report is not available for this audit",
        )
    payload = dict(report)
    payload.setdefault(
        "status",
        audit.georef_status.value if audit.georef_status is not None else "fail",
    )
    if payload.get("expected_epsg") is None:
        payload["expected_epsg"] = audit.expected_epsg
    return GeorefReportRead.model_validate(payload)


@router.get("/{audit_id}/models/{model_id}/scene")
def get_audit_model_scene(
    audit_id: uuid.UUID, model_id: uuid.UUID, db: Session = Depends(get_db)
) -> StreamingResponse:
    """Stream the GUID-named GLB for one discipline model of an audit."""

    audit = _get_audit_or_404(db, audit_id)
    model = db.get(AuditModel, model_id)
    if model is None or model.audit_id != audit_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audit model not found")
    if audit.status != AuditStatus.SUCCEEDED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Scene is not available (audit status: {audit.status.value})",
        )
    if not model.s3_key_glb:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scene artifact not found")
    storage = get_storage()
    try:
        if not storage.exists(model.s3_key_glb):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scene artifact not found")
        chunks = storage.iter_bytes(model.s3_key_glb)
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return StreamingResponse(
        chunks,
        media_type="model/gltf-binary",
        headers={
            "Content-Disposition": f'inline; filename="geobim-{audit.id}-{model.id}.glb"',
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
