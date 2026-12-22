"""ORM models for GeoBIM QA Validator."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.enums import (
    AuditStatus,
    ClashMode,
    Discipline,
    GeorefStatus,
    IssueSource,
    IssueStatus,
    SourceMode,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def _enum(enum_cls: type, name: str) -> SAEnum:
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        length=32,
        values_callable=lambda cls: [member.value for member in cls],
        validate_strings=True,
    )


class ClashSetConfig(Base):
    """Reusable clash / clearance rule evaluated by IfcClash on every audit."""

    __tablename__ = "clash_set_configs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    mode: Mapped[ClashMode] = mapped_column(_enum(ClashMode, "clash_mode"), nullable=False)
    selector_a: Mapped[str] = mapped_column(String(1024), nullable=False)
    selector_b: Mapped[str] = mapped_column(String(1024), nullable=False)
    source_mode_a: Mapped[SourceMode] = mapped_column(
        _enum(SourceMode, "source_mode_a"), nullable=False, default=SourceMode.INCLUDE
    )
    source_mode_b: Mapped[SourceMode] = mapped_column(
        _enum(SourceMode, "source_mode_b"), nullable=False, default=SourceMode.INCLUDE
    )
    tolerance: Mapped[float | None] = mapped_column(Float, nullable=True)
    clearance: Mapped[float | None] = mapped_column(Float, nullable=True)
    allow_touching: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    check_all: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class AuditRun(Base):
    """One automated QA run over an uploaded IFC model."""

    __tablename__ = "audit_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)

    # Source artifacts in object storage
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    ifc_object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    ids_object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ids_source: Mapped[str] = mapped_column(String(32), nullable=False, default="default")
    ids_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    glb_object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    report_object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # Clash rules selected for this run (snapshot of ids + names)
    clash_set_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    clash_set_names: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    # Pipeline state
    status: Mapped[AuditStatus] = mapped_column(
        _enum(AuditStatus, "audit_status"), nullable=False, default=AuditStatus.QUEUED, index=True
    )
    stage: Mapped[str] = mapped_column(String(64), nullable=False, default="queued")
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Model & IDS metrics (immutable results of the pipeline)
    total_elements: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accuracy_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    specs_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    specs_passed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Federated georeferencing results (evaluated for multi-model audits)
    georef_status: Mapped[GeorefStatus | None] = mapped_column(
        _enum(GeorefStatus, "georef_status"), nullable=True
    )
    georef_report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    expected_epsg: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Rich metadata: bounds, element index, scene anchor, clash set summaries...
    summary: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    issues: Mapped[list[Issue]] = relationship(
        back_populates="audit_run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Issue.severity.desc(), Issue.created_at.asc()",
    )
    models: Mapped[list[AuditModel]] = relationship(
        back_populates="audit_run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AuditModel.filename",
    )


class AuditModel(Base):
    """One IFC model belonging to an audit run (federated coordination)."""

    __tablename__ = "audit_models"
    __table_args__ = (
        CheckConstraint(
            "discipline IN ('ARCH', 'STR', 'MEP', 'SITE', 'OTHER')",
            name="ck_audit_models_discipline",
        ),
        Index("ix_audit_models_audit_id", "audit_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    audit_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("audit_runs.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    discipline: Mapped[Discipline] = mapped_column(
        _enum(Discipline, "discipline"), nullable=False, default=Discipline.OTHER
    )
    ifc_schema: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    length_unit: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    element_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Object storage artifacts
    s3_key_ifc: Mapped[str] = mapped_column(String(512), nullable=False)
    s3_key_glb: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ids_s3_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ids_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Per-model QA results
    ids_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    accuracy_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    glb_node_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    glb_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Geometry / georeferencing (local bounds in IFC metres, global bounds in map units)
    bounds_local: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    bounds_global: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    geolocation: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    audit_run: Mapped[AuditRun] = relationship(back_populates="models")


class Issue(Base):
    """A single IDS non-conformance, clash/clearance or georeferencing finding."""

    __tablename__ = "issues"
    __table_args__ = (
        UniqueConstraint("audit_run_id", "fingerprint", name="uq_issues_audit_fingerprint"),
        Index("ix_issues_audit_severity", "audit_run_id", "severity"),
        Index("ix_issues_audit_status", "audit_run_id", "status"),
        Index("ix_issues_audit_source", "audit_run_id", "source_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    audit_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("audit_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_type: Mapped[IssueSource] = mapped_column(_enum(IssueSource, "issue_source"), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(80), nullable=False)

    title: Mapped[str] = mapped_column(String(320), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    severity: Mapped[int] = mapped_column(Integer, nullable=False)  # 1 (Low) .. 5 (Critical)
    status: Mapped[IssueStatus] = mapped_column(
        _enum(IssueStatus, "issue_status"), nullable=False, default=IssueStatus.UNREVIEWED, index=True
    )

    # Primary element
    ifc_global_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ifc_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    element_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Related element (clash partner)
    related_global_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    related_ifc_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    related_element_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Federation provenance (which model(s) the issue belongs to)
    model_a_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    model_b_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    model_a_discipline: Mapped[Discipline | None] = mapped_column(
        _enum(Discipline, "model_a_discipline"), nullable=True
    )
    model_b_discipline: Mapped[Discipline | None] = mapped_column(
        _enum(Discipline, "model_b_discipline"), nullable=True
    )
    model_a_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    model_b_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Rule provenance
    specification: Mapped[str | None] = mapped_column(String(255), nullable=True)
    requirement: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Geometry (IFC local metres, Z up)
    location: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    location_2: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    distance: Mapped[float | None] = mapped_column(Float, nullable=True)
    clash_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)

    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    assignee: Mapped[str | None] = mapped_column(String(255), nullable=True)
    review_history: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    audit_run: Mapped[AuditRun] = relationship(back_populates="issues")
