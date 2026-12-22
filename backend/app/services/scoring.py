"""Severity, accuracy and review-workflow scoring rules.

All rules are deterministic and unit-tested so KPI values are reproducible.
"""

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.audit import Issue
from app.models.enums import ClashMode, IssueSource, IssueStatus
from app.schemas import IssueStats

# ---------------------------------------------------------------------------
# Review workflow (Data Reviewer style)
# ---------------------------------------------------------------------------

OPEN_STATUSES: frozenset[IssueStatus] = frozenset({IssueStatus.UNREVIEWED, IssueStatus.IN_REVIEW})
CLOSED_STATUSES: frozenset[IssueStatus] = frozenset(
    {IssueStatus.RESOLVED, IssueStatus.EXCEPTION, IssueStatus.FALSE_POSITIVE}
)

#: Allowed review status transitions. Same-state updates are always permitted.
ALLOWED_TRANSITIONS: dict[IssueStatus, frozenset[IssueStatus]] = {
    IssueStatus.UNREVIEWED: frozenset(
        {IssueStatus.IN_REVIEW, IssueStatus.RESOLVED, IssueStatus.EXCEPTION, IssueStatus.FALSE_POSITIVE}
    ),
    IssueStatus.IN_REVIEW: frozenset(
        {IssueStatus.UNREVIEWED, IssueStatus.RESOLVED, IssueStatus.EXCEPTION, IssueStatus.FALSE_POSITIVE}
    ),
    IssueStatus.RESOLVED: frozenset({IssueStatus.IN_REVIEW}),
    IssueStatus.EXCEPTION: frozenset({IssueStatus.IN_REVIEW}),
    IssueStatus.FALSE_POSITIVE: frozenset({IssueStatus.IN_REVIEW}),
}


class InvalidStatusTransition(ValueError):
    """Raised when a requested review status transition is not allowed."""


def validate_transition(current: IssueStatus, new: IssueStatus) -> None:
    """Validate a review status transition, raising on invalid moves."""

    if current == new:
        return
    if new not in ALLOWED_TRANSITIONS[current]:
        allowed = ", ".join(sorted(s.value for s in ALLOWED_TRANSITIONS[current]))
        raise InvalidStatusTransition(
            f"Cannot move issue from '{current.value}' to '{new.value}'. Allowed: {allowed}."
        )


def is_open_status(status: IssueStatus) -> bool:
    return status in OPEN_STATUSES


# ---------------------------------------------------------------------------
# Severity model (1 = Low ... 5 = Critical)
# ---------------------------------------------------------------------------

SEVERITY_LABELS: dict[int, str] = {
    5: "Critical",
    4: "Major",
    3: "Moderate",
    2: "Minor",
    1: "Low",
}

#: BCF 3.0 priority values associated with our 1-5 severity scale.
BCF_PRIORITY_BY_SEVERITY: dict[int, str] = {
    5: "Critical",
    4: "Major",
    3: "Normal",
    2: "Minor",
    1: "Low",
}

BCF_PRIORITY_ORDER: tuple[str, ...] = ("Critical", "Major", "Normal", "Minor", "Low")

#: Properties whose absence has life-safety / structural implications.
CRITICAL_IDS_PROPERTIES: frozenset[str] = frozenset({"FireRating", "LoadBearing"})


def ids_severity(facet_type: str, target: str | None = None) -> int:
    """Map an IDS requirement failure to severity 1-5."""

    facet = facet_type.strip().lower()
    if facet == "property":
        return 4 if (target or "") in CRITICAL_IDS_PROPERTIES else 3
    if facet == "material":
        return 3
    if facet in {"attribute", "classification", "partof"}:
        return 2
    if facet == "entity":
        return 2
    return 3


def clash_severity(
    mode: str | ClashMode, distance: float | None = None, clearance: float | None = None
) -> int:
    """Map a clash/clearance result to severity 1-5.

    * ``collision`` (hard clash) -> 5 (Critical)
    * ``intersection``            -> 4 (Major)
    * ``clearance``               -> 4 / 3 / 2 depending on how close the measured
      distance is to the required clearance (lower ratio = more severe).
    """

    value = mode.value if isinstance(mode, ClashMode) else str(mode)
    if value == ClashMode.COLLISION.value:
        return 5
    if value == ClashMode.INTERSECTION.value:
        return 4
    if value == ClashMode.CLEARANCE.value:
        if not clearance or clearance <= 0:
            return 2
        ratio = max(0.0, float(distance or 0.0)) / float(clearance)
        # Small epsilon so exact boundary ratios (e.g. 35 %) are not lost to
        # binary floating point representation (0.035 / 0.1 == 0.35000000000000003).
        if ratio <= 0.35 + 1e-9:
            return 4
        if ratio <= 0.70 + 1e-9:
            return 3
        return 2
    return 3


# ---------------------------------------------------------------------------
# Accuracy / KPI scoring
# ---------------------------------------------------------------------------


def compute_accuracy_pct(passed_checks: int, total_checks: int) -> float | None:
    """Percentage of passed IDS requirement checks (``None`` when no checks)."""

    if total_checks <= 0:
        return None
    return round(100.0 * passed_checks / total_checks, 2)


def fingerprint(*parts: str) -> str:
    """Stable fingerprint used to deduplicate issues inside an audit run."""

    joined = "|".join(part.strip().lower() for part in parts)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()


def compute_issue_stats(session: Session, audit_run_id: uuid.UUID) -> IssueStats:
    """Aggregate live issue KPIs for an audit run using SQL grouping."""

    rows = session.execute(
        select(Issue.source_type, Issue.status, Issue.severity, func.count())
        .where(Issue.audit_run_id == audit_run_id)
        .group_by(Issue.source_type, Issue.status, Issue.severity)
    ).all()

    by_severity = {str(level): 0 for level in range(1, 6)}
    by_status = {status.value: 0 for status in IssueStatus}
    # Keep the legacy single-model keys always present; newer sources (georef)
    # only appear when the audit actually contains findings from them.
    by_source = {IssueSource.IDS.value: 0, IssueSource.CLASH.value: 0}
    total = 0
    open_issues = 0
    critical_clashes = 0

    for source, status, severity, count in rows:
        total += count
        by_severity[str(severity)] = by_severity.get(str(severity), 0) + count
        by_status[status.value] = by_status.get(status.value, 0) + count
        source_value = source.value if isinstance(source, IssueSource) else str(source)
        by_source[source_value] = by_source.get(source_value, 0) + count
        if status in OPEN_STATUSES:
            open_issues += count
            if source == IssueSource.CLASH and severity >= 4:
                critical_clashes += count

    return IssueStats(
        total_issues=total,
        open_issues=open_issues,
        closed_issues=total - open_issues,
        critical_clashes=critical_clashes,
        ids_issues=by_source.get(IssueSource.IDS.value, 0),
        clash_issues=by_source.get(IssueSource.CLASH.value, 0),
        georef_issues=by_source.get(IssueSource.GEOREF.value, 0),
        by_severity=by_severity,
        by_status=by_status,
        by_source=by_source,
    )
