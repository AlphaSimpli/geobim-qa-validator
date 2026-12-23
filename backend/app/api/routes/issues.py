"""Issue browsing, filtering and review-workflow endpoints."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.models.audit import AuditRun, Issue, utcnow
from app.models.enums import Discipline, IssueSource, IssueStatus
from app.schemas import IssueListResponse, IssueRead, IssueUpdate
from app.services.scoring import (
    CLOSED_STATUSES,
    InvalidStatusTransition,
    compute_issue_stats,
    validate_transition,
)

router = APIRouter(tags=["issues"])

SortOption = Literal["severity_desc", "severity_asc", "created_desc", "created_asc", "status"]


def _flatten(values: list[str] | None) -> list[str]:
    items: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            cleaned = part.strip()
            if cleaned:
                items.append(cleaned)
    return items


def _parse_statuses(raw: list[str] | None) -> list[IssueStatus]:
    parsed: list[IssueStatus] = []
    for value in _flatten(raw):
        try:
            parsed.append(IssueStatus(value.lower()))
        except ValueError as exc:
            allowed = ", ".join(item.value for item in IssueStatus)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid status filter '{value}'. Allowed: {allowed}",
            ) from exc
    return parsed


def _parse_severities(raw: list[str] | None) -> list[int]:
    parsed: list[int] = []
    for value in _flatten(raw):
        try:
            level = int(value)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid severity filter '{value}' (expected 1-5)",
            ) from exc
        if not 1 <= level <= 5:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid severity filter '{value}' (expected 1-5)",
            )
        parsed.append(level)
    return parsed


def _parse_sources(raw: list[str] | None) -> list[IssueSource]:
    parsed: list[IssueSource] = []
    for value in _flatten(raw):
        try:
            parsed.append(IssueSource(value.lower()))
        except ValueError as exc:
            allowed = ", ".join(item.value for item in IssueSource)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid source_type filter '{value}'. Allowed: {allowed}",
            ) from exc
    return parsed


def _parse_disciplines(raw: list[str] | None) -> list[Discipline]:
    parsed: list[Discipline] = []
    for value in _flatten(raw):
        try:
            parsed.append(Discipline(value.upper()))
        except ValueError as exc:
            allowed = ", ".join(item.value for item in Discipline)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid discipline filter '{value}'. Allowed: {allowed}",
            ) from exc
    return parsed


def _apply_sort(statement: Select, sort: str) -> Select:
    if sort == "severity_asc":
        return statement.order_by(
            Issue.severity.asc(), Issue.source_type.asc(), Issue.title.asc(), Issue.id.asc()
        )
    if sort == "created_desc":
        return statement.order_by(Issue.created_at.desc(), Issue.severity.desc(), Issue.id.asc())
    if sort == "created_asc":
        return statement.order_by(Issue.created_at.asc(), Issue.severity.desc(), Issue.id.asc())
    if sort == "status":
        return statement.order_by(
            Issue.status.asc(), Issue.severity.desc(), Issue.title.asc(), Issue.id.asc()
        )
    return statement.order_by(
        Issue.severity.desc(), Issue.source_type.asc(), Issue.title.asc(), Issue.id.asc()
    )


@router.get("/audits/{audit_id}/issues", response_model=IssueListResponse)
def list_issues(
    audit_id: uuid.UUID,
    status_filter: list[str] | None = Query(
        None,
        alias="status",
        description="unreviewed|in_review|resolved|exception|false_positive",
    ),
    severity: list[str] | None = Query(None, description="1-5; repeat or comma-separate"),
    source_type: list[str] | None = Query(None, description="ids|clash|georef"),
    discipline: list[str] | None = Query(None, description="ARCH|STR|MEP|SITE|OTHER"),
    search: str | None = Query(None, max_length=200),
    sort: SortOption = Query("severity_desc"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> IssueListResponse:
    """List issues for an audit with filters, search, sorting and pagination."""

    if db.get(AuditRun, audit_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audit run not found")

    statuses = _parse_statuses(status_filter)
    severities = _parse_severities(severity)
    sources = _parse_sources(source_type)
    disciplines = _parse_disciplines(discipline)

    conditions = [Issue.audit_run_id == audit_id]
    if statuses:
        conditions.append(Issue.status.in_(statuses))
    if severities:
        conditions.append(Issue.severity.in_(severities))
    if sources:
        conditions.append(Issue.source_type.in_(sources))
    if disciplines:
        conditions.append(
            or_(
                Issue.model_a_discipline.in_(disciplines),
                Issue.model_b_discipline.in_(disciplines),
            )
        )
    if search and search.strip():
        escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conditions.append(
            or_(
                Issue.title.ilike(pattern, escape="\\"),
                Issue.description.ilike(pattern, escape="\\"),
                Issue.element_name.ilike(pattern, escape="\\"),
                Issue.related_element_name.ilike(pattern, escape="\\"),
                Issue.ifc_global_id.ilike(pattern, escape="\\"),
                Issue.specification.ilike(pattern, escape="\\"),
                Issue.requirement.ilike(pattern, escape="\\"),
            )
        )

    total = db.scalar(select(func.count()).select_from(Issue).where(*conditions)) or 0
    statement = _apply_sort(select(Issue).where(*conditions), sort).limit(limit).offset(offset)
    issues = db.scalars(statement).all()
    return IssueListResponse(
        audit_id=audit_id,
        items=[IssueRead.model_validate(issue) for issue in issues],
        total=int(total),
        limit=limit,
        offset=offset,
        stats=compute_issue_stats(db, audit_id),
    )


@router.get("/issues/{issue_id}", response_model=IssueRead)
def get_issue(issue_id: uuid.UUID, db: Session = Depends(get_db)) -> IssueRead:
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    return IssueRead.model_validate(issue)


@router.patch("/issues/{issue_id}", response_model=IssueRead)
def update_issue(issue_id: uuid.UUID, payload: IssueUpdate, db: Session = Depends(get_db)) -> IssueRead:
    """Update review status, severity and assignee; records a history entry."""

    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")

    provided = payload.model_fields_set
    if not (provided & {"status", "severity", "assignee", "note", "author"}):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide at least one of: status, severity, assignee, note",
        )

    old_status = issue.status
    old_severity = issue.severity
    old_assignee = issue.assignee

    new_status = payload.status if payload.status is not None else old_status
    if payload.status is not None:
        try:
            validate_transition(old_status, new_status)
        except InvalidStatusTransition as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    new_severity = payload.severity if payload.severity is not None else old_severity
    new_assignee = payload.assignee if "assignee" in provided else old_assignee
    if isinstance(new_assignee, str):
        new_assignee = new_assignee.strip() or None
    note = payload.note

    status_changed = new_status != old_status
    severity_changed = new_severity != old_severity
    assignee_changed = new_assignee != old_assignee

    if not (status_changed or severity_changed or assignee_changed or note):
        return IssueRead.model_validate(issue)

    now = utcnow()
    actions: list[str] = []
    if status_changed:
        actions.append("status_change")
    if severity_changed:
        actions.append("severity_change")
    if assignee_changed:
        actions.append("assignment")
    if note:
        actions.append("note")

    entry = {
        "at": now.isoformat(),
        "author": payload.author or get_settings().default_author,
        "action": "+".join(actions),
        "from_status": old_status.value if status_changed else None,
        "to_status": new_status.value if status_changed else None,
        "from_severity": old_severity if severity_changed else None,
        "to_severity": new_severity if severity_changed else None,
        "note": note,
    }

    issue.status = new_status
    issue.severity = new_severity
    issue.assignee = new_assignee
    issue.review_history = [*list(issue.review_history or []), entry]
    if status_changed:
        if new_status in CLOSED_STATUSES:
            issue.resolved_at = now
        elif old_status in CLOSED_STATUSES:
            issue.resolved_at = None
    issue.updated_at = now
    db.commit()
    db.refresh(issue)
    return IssueRead.model_validate(issue)
