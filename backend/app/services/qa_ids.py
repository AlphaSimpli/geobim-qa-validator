"""IDS (Information Delivery Specification) validation service.

Wraps ``ifctester`` to validate an IFC model against an IDS 1.0 ruleset and
normalise the result into:

* an audit-level summary (element-level conformance and IDS accuracy %),
* one issue payload per failed requirement facet / element pair,
* the full ifctester JSON report (downloaded from the API).
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import ifcopenshell
from ifctester import ids, reporter

from app.models.enums import IssueSource, IssueStatus
from app.schemas import IdsSummary
from app.services.scoring import compute_accuracy_pct, fingerprint, ids_severity


class IdsValidationError(ValueError):
    """Raised when an uploaded IDS file is not valid IDS 1.0 XML."""


@dataclass
class IdsRunResult:
    summary: IdsSummary = field(default_factory=IdsSummary)
    issues: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)
    report_text: str = ""


def validate_ids_file(ids_path: Path) -> None:
    """Validate that ``ids_path`` is schema-valid IDS 1.0 XML."""

    try:
        ids.open(str(ids_path), validate=True)
    except Exception as exc:  # ifctester raises IdsXmlValidationError and XML errors
        raise IdsValidationError(f"Invalid IDS file: {exc}") from exc


def _element_label(element: Any) -> str:
    name = getattr(element, "Name", None)
    tag = getattr(element, "Tag", None)
    if name and tag and not str(name).startswith(str(tag)):
        return f"{tag} {name}"
    if name:
        return str(name)
    if tag:
        return str(tag)
    return str(getattr(element, "GlobalId", "element"))


def _facet_title(facet_type: str, label: str, element: Any) -> str:
    title = f"{facet_type} {label} — {_element_label(element)}"
    return title if len(title) <= 320 else title[:317] + "…"


def _requirement_text(facet_type: str, label: str, value: str) -> str:
    text = f"{facet_type}: {label}"
    if value:
        text = f"{text} = {value}"
    return text if len(text) <= 255 else text[:252] + "…"


def _truncate(text: str, limit: int = 255) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_facet_value(raw: str) -> str:
    """Turn ifctester's dict repr restrictions into readable text."""

    text = (raw or "").strip()
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return text
        if isinstance(parsed, dict):
            pieces: list[str] = []
            for key, value in parsed.items():
                if isinstance(value, list | tuple):
                    value_text = ", ".join(str(item) for item in value)
                else:
                    value_text = str(value)
                pieces.append(f"{key}: {value_text}")
            return "; ".join(pieces)
    return text


def run_ids_ruleset(ifc_path: Path, ids_path: Path) -> IdsRunResult:
    """Validate ``ifc_path`` against the IDS ruleset at ``ids_path``."""

    ids_doc = ids.open(str(ids_path), validate=True)
    ifc = ifcopenshell.open(str(ifc_path))
    ids_doc.validate(ifc)

    # Machine-readable ifctester report (check/requirement level).
    report = reporter.Json(ids_doc, hide_skipped=False).report()
    # Never leak local temporary paths into the downloadable report.
    report["filename"] = ifc_path.name
    report["filepath"] = ifc_path.name

    total_checks = 0
    failed_checks = 0
    passed_checks = 0
    specs_passed = 0
    issues: list[dict[str, Any]] = []

    for spec in ids_doc.specifications:
        applicable = len(spec.applicable_entities)
        failed_entities = len(spec.failed_entities)
        # Element-level conformance: an element fails the specification if any
        # requirement facet failed for it.
        spec_passed = max(applicable - failed_entities, 0)
        total_checks += applicable
        failed_checks += failed_entities
        passed_checks += spec_passed
        if spec.status:
            specs_passed += 1

        spec_description = (getattr(spec, "description", None) or "").strip()
        for requirement in spec.requirements:
            failures = list(getattr(requirement, "failures", []) or [])
            if not failures:
                continue
            facet_type = type(requirement).__name__
            facet_key = facet_type.lower()
            try:
                label, value = reporter.get_requirement_label_value(requirement)
            except Exception:  # pragma: no cover - defensive for exotic facets
                label, value = facet_key, ""
            label = str(label or facet_type)
            value = _format_facet_value(str(value or ""))
            property_name = getattr(requirement, "baseName", None) if facet_key == "property" else None
            severity = ids_severity(facet_key, target=property_name or label)
            requirement_text = _requirement_text(facet_type, label, value)

            for failure in failures:
                element = failure["element"]
                reason = str(failure.get("reason") or "Requirement not satisfied")
                guid = str(getattr(element, "GlobalId", ""))
                ifc_class = element.is_a()
                element_name = getattr(element, "Name", None)
                element_tag = getattr(element, "Tag", None)
                description = (
                    f"{ifc_class} {guid} ({_element_label(element)}) does not satisfy "
                    f"specification “{spec.name}”. The {facet_type.lower()} requirement "
                    f"“{label}”{f' ({value})' if value else ''} failed: {reason}"
                )
                issues.append(
                    {
                        "source_type": IssueSource.IDS,
                        "fingerprint": fingerprint("ids", spec.name, facet_type, requirement_text, guid),
                        "title": _facet_title(facet_type, label, element),
                        "description": description,
                        "severity": severity,
                        "status": IssueStatus.UNREVIEWED,
                        "ifc_global_id": guid or None,
                        "ifc_class": ifc_class,
                        "element_name": _truncate(_element_label(element)),
                        "related_global_id": None,
                        "related_ifc_class": None,
                        "related_element_name": None,
                        "specification": _truncate(spec.name),
                        "requirement": requirement_text,
                        "location": None,
                        "location_2": None,
                        "distance": None,
                        "clash_mode": None,
                        "details": {
                            "facet_type": facet_type,
                            "facet_label": label,
                            "facet_value": value,
                            "reason": reason,
                            "element_tag": element_tag,
                            "element_name": element_name,
                            "specification": spec.name,
                            "specification_description": spec_description,
                            "specification_status": bool(spec.status),
                            "severity_rationale": f"{facet_type} requirement failure",
                        },
                    }
                )

    accuracy_pct = compute_accuracy_pct(passed_checks, total_checks)
    summary = IdsSummary(
        title=str(ids_doc.info.get("title") or ids_path.stem),
        specs_total=len(ids_doc.specifications),
        specs_passed=specs_passed,
        total_checks=total_checks,
        passed_checks=passed_checks,
        failed_checks=failed_checks,
        accuracy_pct=accuracy_pct,
    )
    report_text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    return IdsRunResult(summary=summary, issues=issues, report=report, report_text=report_text)


def unique_guids(issues: list[dict[str, Any]]) -> list[str]:
    seen: dict[str, None] = {}
    for issue in issues:
        guid = issue.get("ifc_global_id")
        if guid:
            seen.setdefault(guid, None)
    return list(seen)


__all__ = [
    "IdsRunResult",
    "IdsValidationError",
    "run_ids_ruleset",
    "unique_guids",
    "validate_ids_file",
]
