"""Shared enum types used by ORM models, schemas and services."""

from __future__ import annotations

from enum import StrEnum


class AuditStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class IssueSource(StrEnum):
    IDS = "ids"
    CLASH = "clash"
    GEOREF = "georef"


class Discipline(StrEnum):
    """BIM discipline of an uploaded model in a federated audit."""

    ARCH = "ARCH"
    STR = "STR"
    MEP = "MEP"
    SITE = "SITE"
    OTHER = "OTHER"


class GeorefStatus(StrEnum):
    """Aggregate outcome of the georeferencing checks for an audit."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class IssueStatus(StrEnum):
    """Data Reviewer-style review lifecycle for an issue."""

    UNREVIEWED = "unreviewed"
    IN_REVIEW = "in_review"
    RESOLVED = "resolved"
    EXCEPTION = "exception"
    FALSE_POSITIVE = "false_positive"


class ClashMode(StrEnum):
    """Clash detection modes supported by IfcClash."""

    COLLISION = "collision"
    INTERSECTION = "intersection"
    CLEARANCE = "clearance"


class SourceMode(StrEnum):
    """IfcClash selector modes (all, exclude, include)."""

    ALL = "a"
    EXCLUDE = "e"
    INCLUDE = "i"


ISSUE_STATUS_LABELS: dict[IssueStatus, str] = {
    IssueStatus.UNREVIEWED: "Unreviewed",
    IssueStatus.IN_REVIEW: "In Review",
    IssueStatus.RESOLVED: "Resolved",
    IssueStatus.EXCEPTION: "Exception",
    IssueStatus.FALSE_POSITIVE: "False Positive",
}

CLASH_MODE_LABELS: dict[ClashMode, str] = {
    ClashMode.COLLISION: "Hard clash",
    ClashMode.INTERSECTION: "Intersection",
    ClashMode.CLEARANCE: "Clearance",
}
