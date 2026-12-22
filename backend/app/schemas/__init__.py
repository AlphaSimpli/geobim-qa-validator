"""Pydantic v2 request/response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import (
    AuditStatus,
    ClashMode,
    Discipline,
    GeorefStatus,
    IssueSource,
    IssueStatus,
    SourceMode,
)

# ---------------------------------------------------------------------------
# Shared
# ---------------------------------------------------------------------------


class Vec3(BaseModel):
    x: float
    y: float
    z: float


class Bounds(BaseModel):
    min: list[float]
    max: list[float]


# ---------------------------------------------------------------------------
# Clash sets
# ---------------------------------------------------------------------------


class ClashSetBase(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(default="", max_length=2000)
    mode: ClashMode
    selector_a: str = Field(min_length=1, max_length=1024)
    selector_b: str = Field(min_length=1, max_length=1024)
    source_mode_a: SourceMode = SourceMode.INCLUDE
    source_mode_b: SourceMode = SourceMode.INCLUDE
    tolerance: float | None = Field(default=None, ge=0.0, le=10.0)
    clearance: float | None = Field(default=None, gt=0.0, le=10.0)
    allow_touching: bool = False
    check_all: bool = True

    @model_validator(mode="after")
    def _validate_mode_parameters(self) -> ClashSetBase:
        if self.mode is ClashMode.CLEARANCE:
            if self.clearance is None:
                raise ValueError("clearance (metres) is required for clearance mode")
        elif self.clearance is not None:
            raise ValueError("clearance is only valid for clearance mode")
        if self.mode is ClashMode.INTERSECTION:
            if self.tolerance is None:
                self.tolerance = 0.0
        elif self.tolerance is not None:
            raise ValueError("tolerance is only valid for intersection mode")
        return self


class ClashSetCreate(ClashSetBase):
    pass


class ClashSetRead(ClashSetBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    is_default: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Audit runs
# ---------------------------------------------------------------------------


class ElementInfo(BaseModel):
    global_id: str
    ifc_class: str
    name: str | None = None
    tag: str | None = None
    storey: str | None = None


class SceneInfo(BaseModel):
    origin_lon: float
    origin_lat: float
    origin_z: float = 0.0
    origin_label: str
    unit: Literal["meters"] = "meters"
    up_axis: Literal["Z"] = "Z"


class GlbSummary(BaseModel):
    converter: str
    node_count: int
    size_bytes: int


class IdsSummary(BaseModel):
    title: str | None = None
    specs_total: int = 0
    specs_passed: int = 0
    total_checks: int = 0
    passed_checks: int = 0
    failed_checks: int = 0
    accuracy_pct: float | None = None


class ClashSetRunSummary(BaseModel):
    id: str
    name: str
    mode: str
    raw_clashes: int = 0
    kept_clashes: int = 0
    error: str | None = None


class ClashRunSummary(BaseModel):
    sets: list[ClashSetRunSummary] = Field(default_factory=list)
    raw_clashes: int = 0
    unique_clashes: int = 0


class ModelSummary(BaseModel):
    id: str
    filename: str
    discipline: Discipline = Discipline.OTHER
    ifc_schema: str = ""
    length_unit: str = ""
    element_count: int = 0
    ids: IdsSummary | None = None
    accuracy_pct: float | None = None
    glb: GlbSummary | None = None
    bounds_local: Bounds | None = None
    bounds_global: Bounds | None = None
    georeferenced: bool | None = None


class AuditSummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    ifc_schema: str = "IFC4"
    ifc_classes: dict[str, int] = Field(default_factory=dict)
    model_bounds: Bounds | None = None
    elements: list[ElementInfo] = Field(default_factory=list)
    scene: SceneInfo | None = None
    glb: GlbSummary | None = None
    ids: IdsSummary = Field(default_factory=IdsSummary)
    clash: ClashRunSummary = Field(default_factory=ClashRunSummary)
    models: list[ModelSummary] = Field(default_factory=list)


class AuditModelRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    discipline: Discipline
    ifc_schema: str = ""
    length_unit: str = ""
    element_count: int = 0
    ids_filename: str | None = None
    ids_summary: IdsSummary | None = None
    accuracy_pct: float | None = None
    glb_node_count: int = 0
    glb_size_bytes: int = 0
    bounds_local: Bounds | None = None
    bounds_global: Bounds | None = None
    geolocation: dict[str, Any] | None = None
    created_at: datetime


class IssueStats(BaseModel):
    total_issues: int = 0
    open_issues: int = 0
    closed_issues: int = 0
    critical_clashes: int = 0
    ids_issues: int = 0
    clash_issues: int = 0
    georef_issues: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
    by_status: dict[str, int] = Field(default_factory=dict)
    by_source: dict[str, int] = Field(default_factory=dict)


class GeorefCounts(BaseModel):
    warn: int = 0
    fail: int = 0
    total: int = 0


class GeorefSummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: GeorefStatus | None = None
    expected_epsg: str | None = None
    counts: GeorefCounts = Field(default_factory=GeorefCounts)
    model_count: int = 0
    georeferenced_count: int = 0
    all_georeferenced: bool = False
    pairwise_ok: bool | None = None
    error: str | None = None


class GeorefReportRead(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: GeorefStatus
    expected_epsg: str | None = None
    tolerances: dict[str, float] = Field(default_factory=dict)
    counts: GeorefCounts = Field(default_factory=GeorefCounts)
    models: list[dict[str, Any]] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)
    pairwise: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class AuditUrls(BaseModel):
    self: str
    issues: str
    model_glb: str | None = None
    bcf_export: str | None = None
    ids_report: str | None = None


class AuditRunRead(BaseModel):
    id: UUID
    name: str
    status: AuditStatus
    stage: str
    progress: int
    error_message: str | None = None

    original_filename: str
    ids_filename: str | None = None
    ids_source: str = "default"
    clash_set_ids: list[str] = Field(default_factory=list)
    clash_set_names: list[str] = Field(default_factory=list)

    total_elements: int = 0
    total_checks: int = 0
    passed_checks: int = 0
    failed_checks: int = 0
    accuracy_pct: float | None = None
    specs_total: int = 0
    specs_passed: int = 0

    georef_status: GeorefStatus | None = None
    georef_summary: GeorefSummary | None = None
    georef_report: dict[str, Any] | None = None
    expected_epsg: str | None = None

    summary: AuditSummary = Field(default_factory=AuditSummary)
    models: list[AuditModelRead] = Field(default_factory=list)
    stats: IssueStats = Field(default_factory=IssueStats)
    urls: AuditUrls

    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class AuditRunListResponse(BaseModel):
    items: list[AuditRunRead]
    total: int
    limit: int
    offset: int


# ---------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------


class ReviewHistoryEntry(BaseModel):
    at: datetime
    author: str
    action: str
    from_status: IssueStatus | None = None
    to_status: IssueStatus | None = None
    from_severity: int | None = None
    to_severity: int | None = None
    note: str | None = None


class IssueRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    audit_run_id: UUID
    source_type: IssueSource
    fingerprint: str
    title: str
    description: str
    severity: int
    status: IssueStatus
    ifc_global_id: str | None = None
    ifc_class: str | None = None
    element_name: str | None = None
    related_global_id: str | None = None
    related_ifc_class: str | None = None
    related_element_name: str | None = None
    model_a_id: UUID | None = None
    model_b_id: UUID | None = None
    model_a_discipline: Discipline | None = None
    model_b_discipline: Discipline | None = None
    model_a_name: str | None = None
    model_b_name: str | None = None
    specification: str | None = None
    requirement: str | None = None
    location: Vec3 | None = None
    location_2: Vec3 | None = None
    distance: float | None = None
    clash_mode: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    assignee: str | None = None
    review_history: list[ReviewHistoryEntry] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None = None


class IssueListResponse(BaseModel):
    audit_id: UUID
    items: list[IssueRead]
    total: int
    limit: int
    offset: int
    stats: IssueStats


class IssueUpdate(BaseModel):
    status: IssueStatus | None = None
    severity: int | None = Field(default=None, ge=1, le=5)
    assignee: str | None = Field(default=None, max_length=255)
    note: str | None = Field(default=None, max_length=2000)
    author: str | None = Field(default=None, max_length=255)

    @field_validator("note", "assignee", "author")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


class DependencyHealth(BaseModel):
    status: Literal["up", "down"]
    detail: str | None = None
    latency_ms: float | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    timestamp: datetime
    checks: dict[str, DependencyHealth]
