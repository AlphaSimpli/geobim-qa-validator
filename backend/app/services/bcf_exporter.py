"""BCF 3.0 export (topics, viewpoints, comments) built on ``bcf-client``.

Every issue becomes a BCF topic with:

* priority mapped from our 1-5 severity scale,
* status label mapped from the Data Reviewer-style review workflow,
* one comment per review-history entry,
* a viewpoint anchored at the issue location and the involved IFC GlobalIds
  (2 GUIDs for clashes, 1 GUID for IDS non-conformances).

Archives are re-opened with :meth:`BcfXml.load` before being returned so we
never serve a corrupt ``.bcfzip``.
"""

from __future__ import annotations

import tempfile
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from bcf.v3.bcfxml import BcfXml
from bcf.v3.model import Comment
from bcf.v3.model.extensions import (
    ExtensionsPriorities,
    ExtensionsTopicStatuses,
    ExtensionsTopicTypes,
    ExtensionsUsers,
)
from bcf.v3.model.markup import TopicComments

from app.core.config import get_settings
from app.models.enums import ISSUE_STATUS_LABELS, IssueSource, IssueStatus
from app.services.scoring import BCF_PRIORITY_BY_SEVERITY, BCF_PRIORITY_ORDER

TOPIC_TYPE_CLASH = "Clash"
TOPIC_TYPE_IDS = "IDS Compliance"
TOPIC_TYPE_GEOREF = "Georeferencing"
TOPIC_TYPES: tuple[str, ...] = (TOPIC_TYPE_CLASH, TOPIC_TYPE_IDS, TOPIC_TYPE_GEOREF)


def _iso(value: Any) -> str:
    """Format a datetime (or ISO string) as BCF ``dateTime`` (UTC, no tz)."""

    if value is None:
        moment = datetime.now(UTC)
    elif isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
    else:
        text = str(value).replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            moment = datetime.now(UTC)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return list(value) if isinstance(value, Iterable) and not isinstance(value, str) else [value]


def _status_label(status: Any) -> str:
    try:
        return ISSUE_STATUS_LABELS[IssueStatus(status)]
    except ValueError:
        return str(status).replace("_", " ").title()


def _priority(severity: int) -> str:
    return BCF_PRIORITY_BY_SEVERITY.get(int(severity), "Normal")


def _topic_type(issue: Any) -> str:
    source = issue.source_type.value if isinstance(issue.source_type, IssueSource) else str(issue.source_type)
    if source == IssueSource.CLASH.value:
        return TOPIC_TYPE_CLASH
    if source == IssueSource.GEOREF.value:
        return TOPIC_TYPE_GEOREF
    return TOPIC_TYPE_IDS


def _comment_text(entry: dict[str, Any]) -> str:
    note = (entry.get("note") or "").strip()
    parts: list[str] = []
    from_status = entry.get("from_status")
    to_status = entry.get("to_status")
    if from_status and to_status and from_status != to_status:
        parts.append(f"Status: {_status_label(from_status)} → {_status_label(to_status)}")
    from_severity = entry.get("from_severity")
    to_severity = entry.get("to_severity")
    if from_severity is not None and to_severity is not None and from_severity != to_severity:
        parts.append(f"Severity: {from_severity} → {to_severity}")
    if entry.get("action") == "assignment":
        parts.append("Assignment updated")
    summary = "; ".join(parts)
    if note and summary:
        return f"{note}\n\n[{summary}]"
    return note or summary or "Review updated"


def _collect_users(issues: Sequence[Any], default_author: str) -> list[str]:
    users: dict[str, None] = {default_author: None}
    for issue in issues:
        if getattr(issue, "assignee", None):
            users.setdefault(str(issue.assignee), None)
        for entry in _as_list(getattr(issue, "review_history", None)):
            if isinstance(entry, dict) and entry.get("author"):
                users.setdefault(str(entry["author"]), None)
    return list(users.keys())


def _model_provenance(issue: Any) -> list[str]:
    """Describe which discipline file owns each side of a clash/IDS/georef issue."""

    lines: list[str] = []
    for side, name_attr, discipline_attr, guid_attr, element_attr in (
        ("a", "model_a_name", "model_a_discipline", "ifc_global_id", "element_name"),
        ("b", "model_b_name", "model_b_discipline", "related_global_id", "related_element_name"),
    ):
        model_name = getattr(issue, name_attr, None)
        discipline = getattr(issue, discipline_attr, None)
        guid = getattr(issue, guid_attr, None)
        element = getattr(issue, element_attr, None)
        if not any((model_name, discipline, guid)):
            continue
        model_bits: list[str] = []
        if model_name:
            model_bits.append(str(model_name))
        if discipline is not None:
            discipline_value = getattr(discipline, "value", discipline)
            if discipline_value:
                model_bits.append(f"discipline {discipline_value}")
        line = f"Model {side.upper()}: {' · '.join(model_bits)}" if model_bits else f"Model {side.upper()}"
        element_bits: list[str] = []
        if element:
            element_bits.append(str(element))
        if guid:
            element_bits.append(f"GlobalId {guid}")
        if element_bits:
            line += f" — element: {', '.join(element_bits)}"
        lines.append(line)
    return lines


def _topic_description(issue: Any) -> str:
    provenance: list[str] = []
    if getattr(issue, "specification", None):
        provenance.append(f"Specification: {issue.specification}")
    if getattr(issue, "requirement", None):
        provenance.append(f"Requirement: {issue.requirement}")
    if getattr(issue, "assignee", None):
        provenance.append(f"Assignee: {issue.assignee}")
    provenance.append(f"Severity: {issue.severity}/5 ({_priority(issue.severity)})")
    provenance.extend(_model_provenance(issue))
    location = getattr(issue, "location", None)
    if isinstance(location, dict) and {"x", "y", "z"} <= set(location):
        provenance.append(
            f"Location (IFC m): x={float(location['x']):.3f}, "
            f"y={float(location['y']):.3f}, z={float(location['z']):.3f}"
        )
    description = str(getattr(issue, "description", "") or "").strip()
    return "\n\n".join(part for part in (description, "\n".join(provenance)) if part)


def _add_issue_topic(bcf: BcfXml, issue: Any, default_author: str) -> None:
    history = [entry for entry in _as_list(getattr(issue, "review_history", None)) if isinstance(entry, dict)]
    author = (history[0].get("author") if history else None) or default_author
    handler = bcf.add_topic(
        title=str(issue.title),
        description=_topic_description(issue),
        author=str(author),
        topic_type=_topic_type(issue),
        topic_status=_status_label(issue.status),
    )
    handler.topic.priority = _priority(issue.severity)
    if getattr(issue, "assignee", None):
        handler.topic.assigned_to = str(issue.assignee)

    comments: list[Comment] = []
    for entry in history:
        comments.append(
            Comment(
                guid=str(uuid.uuid4()),
                date=_iso(entry.get("at")),
                author=str(entry.get("author") or default_author),
                comment=_comment_text(entry),
            )
        )
    if comments:
        # ``handler.comments`` returns a detached list when the topic has no
        # comments container yet, so assign a new TopicComments explicitly.
        handler.topic.comments = TopicComments(comment=comments)

    location = getattr(issue, "location", None)
    if isinstance(location, dict) and {"x", "y", "z"} <= set(location):
        guids = [
            guid
            for guid in (
                getattr(issue, "ifc_global_id", None),
                getattr(issue, "related_global_id", None),
            )
            if guid
        ]
        if guids:
            point = np.array(
                [float(location["x"]), float(location["y"]), float(location["z"])], dtype=np.float64
            )
            handler.add_viewpoint_from_point_and_guids(point, *guids)


def build_bcf_archive(
    issues: Sequence[Any],
    *,
    project_name: str,
    author: str | None = None,
    verify: bool = True,
) -> bytes:
    """Build a BCF 3.0 ``.bcfzip`` archive containing one topic per issue."""

    settings = get_settings()
    default_author = author or settings.default_author
    issue_list = list(issues)
    users = _collect_users(issue_list, default_author)
    used_types: list[str] = []
    for issue in issue_list:
        topic_type = _topic_type(issue)
        if topic_type not in used_types:
            used_types.append(topic_type)

    bcf = BcfXml.create_new(project_name[:100] or "GeoBIM QA Audit")
    bcf.extensions.topic_statuses = ExtensionsTopicStatuses(
        topic_status=[ISSUE_STATUS_LABELS[status] for status in IssueStatus]
    )
    bcf.extensions.priorities = ExtensionsPriorities(priority=list(BCF_PRIORITY_ORDER))
    bcf.extensions.topic_types = ExtensionsTopicTypes(topic_type=used_types or list(TOPIC_TYPES))
    bcf.extensions.users = ExtensionsUsers(user=users)

    for issue in issue_list:
        _add_issue_topic(bcf, issue, default_author)

    with tempfile.TemporaryDirectory(prefix="geobim-bcf-") as tmp:
        archive = Path(tmp) / "export.bcfzip"
        bcf.save(archive)
        if not archive.is_file() or archive.stat().st_size == 0:
            raise RuntimeError("BCF export produced an empty archive")
        if verify:
            reloaded = BcfXml.load(archive)
            if reloaded is None:
                raise RuntimeError("BCF archive could not be re-opened")
            exported = len(reloaded.topics)
            if exported != len(issue_list):
                raise RuntimeError(
                    f"BCF archive verification failed: expected {len(issue_list)} topics, found {exported}"
                )
        return archive.read_bytes()


__all__ = ["TOPIC_TYPES", "build_bcf_archive"]
