"""BCF 3.0 and IDS report export endpoints."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.storage import StorageError, get_storage
from app.models.audit import AuditRun, Issue
from app.models.enums import AuditStatus
from app.services.bcf_exporter import build_bcf_archive

router = APIRouter(tags=["exports"])


def _get_audit(db: Session, audit_id: uuid.UUID) -> AuditRun:
    audit = db.get(AuditRun, audit_id)
    if audit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audit run not found")
    return audit


def _bcf_response(archive: bytes, filename: str) -> Response:
    return Response(
        content=archive,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(archive)),
        },
    )


def _export_issues(issues: Sequence[Issue], project_name: str) -> bytes:
    # Exporter works on plain issue data; ORM objects expose the same attributes.
    try:
        return build_bcf_archive(issues, project_name=project_name, verify=True)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"BCF export failed: {type(exc).__name__}: {exc}",
        ) from exc


@router.get("/audits/{audit_id}/exports/bcf")
def export_audit_bcf(audit_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Download every issue of an audit as a single BCF 3.0 archive."""

    audit = _get_audit(db, audit_id)
    if audit.status != AuditStatus.SUCCEEDED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Audit is not finished (status: {audit.status.value})",
        )
    issues = list(
        db.scalars(
            select(Issue)
            .where(Issue.audit_run_id == audit.id)
            .order_by(Issue.severity.desc(), Issue.source_type.asc(), Issue.title.asc())
        ).all()
    )
    archive = _export_issues(issues, audit.name)
    return _bcf_response(archive, f"geobim-audit-{audit.id}.bcfzip")


@router.get("/issues/{issue_id}/exports/bcf")
def export_issue_bcf(issue_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Download a single issue (with review comments and viewpoint) as BCF."""

    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    audit = db.get(AuditRun, issue.audit_run_id)
    project_name = audit.name if audit is not None else "GeoBIM QA Issue"
    archive = _export_issues([issue], project_name)
    return _bcf_response(archive, f"geobim-issue-{issue.id}.bcfzip")


@router.get("/audits/{audit_id}/exports/ids-report")
def export_ids_report(audit_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Download the raw ifctester JSON report for the audit's IDS run."""

    audit = _get_audit(db, audit_id)
    if audit.status != AuditStatus.SUCCEEDED or not audit.report_object_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="IDS report is not available for this audit",
        )
    try:
        payload = get_storage().get_bytes(audit.report_object_key)
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(
        content=payload,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="geobim-ids-report-{audit.id}.json"',
        },
    )


__all__ = ["router"]
