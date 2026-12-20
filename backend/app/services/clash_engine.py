"""3D clash and clearance detection service built on IfcClash.

Each configured clash set is evaluated independently (so a bad selector in one
rule cannot abort the whole audit).  Raw results are then deduplicated: the
same unordered element pair found by several clash sets collapses into a single
issue that keeps the highest severity while recording every contributing set.
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ifcclash.ifcclash import Clasher, ClashSettings

from app.models.enums import ClashMode, IssueSource, IssueStatus, SourceMode
from app.schemas import ClashRunSummary, ClashSetRunSummary
from app.services.scoring import clash_severity, fingerprint

logger = logging.getLogger(__name__)

MODE_PRIORITY: dict[str, int] = {
    ClashMode.COLLISION.value: 3,
    ClashMode.INTERSECTION.value: 2,
    ClashMode.CLEARANCE.value: 1,
}

MODE_TITLES: dict[str, str] = {
    ClashMode.COLLISION.value: "Hard clash",
    ClashMode.INTERSECTION.value: "Intersection",
    ClashMode.CLEARANCE.value: "Clearance violation",
}

MODE_LABELS: dict[str, str] = {
    ClashMode.COLLISION.value: "hard clash (collision)",
    ClashMode.INTERSECTION.value: "intersection",
    ClashMode.CLEARANCE.value: "clearance",
}


@dataclass(frozen=True)
class ClashRule:
    """Plain, session-independent snapshot of a clash set configuration."""

    id: str
    name: str
    mode: ClashMode
    selector_a: str
    selector_b: str
    source_mode_a: SourceMode = SourceMode.INCLUDE
    source_mode_b: SourceMode = SourceMode.INCLUDE
    tolerance: float | None = None
    clearance: float | None = None
    allow_touching: bool = False
    check_all: bool = True


@dataclass
class ClashRunResult:
    summary: ClashRunSummary = field(default_factory=ClashRunSummary)
    issues: list[dict[str, Any]] = field(default_factory=list)
    raw_clashes: int = 0


def rule_from_config(config: Any) -> ClashRule:
    """Convert an ORM ``ClashSetConfig`` (or anything duck-typed) to a rule."""

    return ClashRule(
        id=str(config.id),
        name=str(config.name),
        mode=ClashMode(config.mode),
        selector_a=str(config.selector_a),
        selector_b=str(config.selector_b),
        source_mode_a=SourceMode(config.source_mode_a),
        source_mode_b=SourceMode(config.source_mode_b),
        tolerance=config.tolerance,
        clearance=config.clearance,
        allow_touching=bool(config.allow_touching),
        check_all=bool(config.check_all),
    )


def _source(rule: ClashRule, ifc_path: Path, mode: SourceMode, selector: str) -> dict[str, str]:
    mode_value = mode.value
    # IfcClash treats an empty selector as "all elements"; for ALL mode the
    # selector is intentionally ignored.
    chosen = "" if mode_value == SourceMode.ALL.value else selector.strip()
    return {"file": str(ifc_path), "mode": mode_value, "selector": chosen}


def build_clash_set_dict(rule: ClashRule, ifc_path: Path) -> dict[str, Any]:
    """Translate a :class:`ClashRule` into the dict IfcClash expects."""

    mode = ClashMode(rule.mode).value
    entry: dict[str, Any] = {
        "name": rule.name,
        "a": [_source(rule, ifc_path, rule.source_mode_a, rule.selector_a)],
        "b": [_source(rule, ifc_path, rule.source_mode_b, rule.selector_b)],
        "mode": mode,
    }
    if mode == ClashMode.COLLISION.value:
        entry["allow_touching"] = bool(rule.allow_touching)
    elif mode == ClashMode.CLEARANCE.value:
        entry["clearance"] = float(rule.clearance if rule.clearance is not None else 0.0)
        entry["check_all"] = bool(rule.check_all)
    elif mode == ClashMode.INTERSECTION.value:
        entry["tolerance"] = float(rule.tolerance if rule.tolerance is not None else 0.0)
        entry["check_all"] = bool(rule.check_all)
    return entry


def _run_single(rule: ClashRule, ifc_path: Path, workdir: Path) -> list[dict[str, Any]]:
    settings = ClashSettings()
    # IfcClash is very chatty on its own logger; keep "ifcclash" at WARNING.
    settings.logger = logging.getLogger("ifcclash")
    settings.output = str(workdir / f"clashes-{rule.id[:8]}.json")
    clasher = Clasher(settings)
    clasher.clash_sets = [build_clash_set_dict(rule, ifc_path)]
    clasher.clash()
    raw = clasher.clash_sets[0].get("clashes") or {}
    return [value for value in raw.values() if isinstance(value, dict)]


def _round_point(point: Any) -> list[float] | None:
    try:
        return [round(float(point[0]), 4), round(float(point[1]), 4), round(float(point[2]), 4)]
    except (TypeError, ValueError, IndexError):
        return None


def _point_dict(point: list[float] | None) -> dict[str, float] | None:
    if not point:
        return None
    return {"x": point[0], "y": point[1], "z": point[2]}


def _short_label(name: str | None, guid: str | None) -> str:
    return (name or "").strip() or (guid or "unknown element")


def _clash_title(winner: dict[str, Any], label_a: str, label_b: str) -> str:
    mode = winner["mode"]
    if mode == ClashMode.CLEARANCE.value and winner.get("clearance"):
        title = (
            f"{MODE_TITLES[mode]}: {label_a} ↔ {label_b} "
            f"({winner['distance'] * 1000:.0f} mm < {winner['clearance'] * 1000:.0f} mm)"
        )
    else:
        title = f"{MODE_TITLES.get(mode, mode)}: {label_a} ↔ {label_b}"
    return title if len(title) <= 320 else title[:317] + "…"


def _build_issue(occurrences: list[dict[str, Any]]) -> dict[str, Any]:
    def rank(occurrence: dict[str, Any]) -> tuple[int, int, float]:
        ratio = occurrence.get("ratio")
        return (
            int(occurrence["severity"]),
            MODE_PRIORITY.get(occurrence["mode"], 0),
            float(ratio) if ratio is not None else 0.0,
        )

    winner = max(occurrences, key=rank)
    # Primary element is side "a" of the winning (most severe) occurrence.
    guid_a = str(winner["a_global_id"])
    guid_b = str(winner["b_global_id"])

    mode = winner["mode"]
    label_a = _short_label(winner.get("a_name"), guid_a)
    label_b = _short_label(winner.get("b_name"), guid_b)
    severity = max(int(o["severity"]) for o in occurrences)
    distance = float(winner["distance"])
    set_names = [o["clash_set_name"] for o in occurrences]

    if mode == ClashMode.CLEARANCE.value and winner.get("clearance"):
        description = (
            f"{winner.get('a_ifc_class') or 'Element'} {label_a} ({guid_a}) is {distance:.3f} m from "
            f"{winner.get('b_ifc_class') or 'Element'} {label_b} ({guid_b}); the required clearance is "
            f"{float(winner['clearance']):.3f} m (ratio {float(winner.get('ratio') or 0.0):.2f}). "
            f"Detected by clash set(s): {', '.join(set_names)}."
        )
    elif mode == ClashMode.INTERSECTION.value:
        description = (
            f"{winner.get('a_ifc_class') or 'Element'} {label_a} ({guid_a}) intersects "
            f"{winner.get('b_ifc_class') or 'Element'} {label_b} ({guid_b}) within the configured "
            f"tolerance. Detected by clash set(s): {', '.join(set_names)}."
        )
    else:
        description = (
            f"{winner.get('a_ifc_class') or 'Element'} {label_a} ({guid_a}) physically clashes with "
            f"{winner.get('b_ifc_class') or 'Element'} {label_b} ({guid_b}). Geometry interpenetrates "
            f"at the reported location (penetration point distance {distance:.3f} m). "
            f"Detected by clash set(s): {', '.join(set_names)}."
        )

    points = _round_point(winner.get("p1"))
    points_2 = _round_point(winner.get("p2"))
    primary_mode_label = MODE_LABELS.get(mode, mode)
    details: dict[str, Any] = {
        "primary_mode": mode,
        "primary_mode_label": primary_mode_label,
        "detected_by": set_names,
        "raw_occurrences": len(occurrences),
        "required_clearance": winner.get("clearance") if mode == ClashMode.CLEARANCE.value else None,
        "ratio": winner.get("ratio"),
        "clash_sets": [
            {
                "id": o["clash_set_id"],
                "name": o["clash_set_name"],
                "mode": o["mode"],
                "type": o.get("clash_type"),
                "severity": o["severity"],
                "distance": o["distance"],
                "required_clearance": o.get("clearance"),
                "ratio": o.get("ratio"),
                "points": {"a": o.get("p1"), "b": o.get("p2")},
            }
            for o in occurrences
        ],
        "a": {
            "global_id": guid_a,
            "ifc_class": winner.get("a_ifc_class"),
            "name": winner.get("a_name"),
        },
        "b": {
            "global_id": guid_b,
            "ifc_class": winner.get("b_ifc_class"),
            "name": winner.get("b_name"),
        },
        "severity_rationale": (
            "Hard clash (collision) is always critical"
            if mode == ClashMode.COLLISION.value
            else f"Highest severity across {len(occurrences)} detection(s): {severity}"
        ),
    }

    return {
        "source_type": IssueSource.CLASH,
        "fingerprint": fingerprint("clash", *sorted((guid_a, guid_b))),
        "title": _clash_title(winner, label_a, label_b),
        "description": description,
        "severity": severity,
        "status": IssueStatus.UNREVIEWED,
        "ifc_global_id": guid_a,
        "ifc_class": winner.get("a_ifc_class"),
        "element_name": label_a[:255],
        "related_global_id": guid_b,
        "related_ifc_class": winner.get("b_ifc_class"),
        "related_element_name": label_b[:255],
        "specification": winner["clash_set_name"][:255],
        "requirement": f"{primary_mode_label} · {len(occurrences)} clash set(s)"[:255],
        "location": _point_dict(points),
        "location_2": _point_dict(points_2),
        "distance": round(distance, 4),
        "clash_mode": mode,
        "details": details,
    }


def run_clash_detection(ifc_path: Path, rules: list[ClashRule]) -> ClashRunResult:
    """Run every clash rule against ``ifc_path`` and deduplicate the findings."""

    result = ClashRunResult()
    if not rules:
        return result

    occurrences_by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    set_summaries: list[ClashSetRunSummary] = []

    with tempfile.TemporaryDirectory(prefix="geobim-clash-") as tmp:
        workdir = Path(tmp)
        for rule in rules:
            mode = ClashMode(rule.mode)
            set_summary = ClashSetRunSummary(id=rule.id, name=rule.name, mode=mode.value)
            try:
                raw_clashes = _run_single(rule, ifc_path, workdir)
            except Exception as exc:
                logger.warning("Clash set %r failed: %s", rule.name, exc)
                set_summary.error = f"{type(exc).__name__}: {exc}"[:500]
                set_summaries.append(set_summary)
                continue

            set_summary.raw_clashes = len(raw_clashes)
            result.raw_clashes += len(raw_clashes)
            logger.info(
                "Clash set %r (%s) produced %d raw result(s)", rule.name, mode.value, len(raw_clashes)
            )

            for raw in raw_clashes:
                guid_a = str(raw.get("a_global_id") or "")
                guid_b = str(raw.get("b_global_id") or "")
                if not guid_a or not guid_b:
                    continue
                distance = float(raw.get("distance") or 0.0)
                clearance = float(rule.clearance) if mode == ClashMode.CLEARANCE and rule.clearance else None
                severity = clash_severity(mode.value, distance=distance, clearance=clearance)
                p1 = _round_point(raw.get("p1"))
                p2 = _round_point(raw.get("p2"))
                occurrence = {
                    "clash_set_id": rule.id,
                    "clash_set_name": rule.name,
                    "mode": mode.value,
                    "clash_type": raw.get("type"),
                    "severity": severity,
                    "distance": round(distance, 4),
                    "clearance": clearance,
                    "ratio": round(distance / clearance, 4) if clearance else None,
                    "p1": p1,
                    "p2": p2,
                    "p1_dict": _point_dict(p1),
                    "p2_dict": _point_dict(p2),
                    "a_global_id": guid_a,
                    "b_global_id": guid_b,
                    "a_ifc_class": raw.get("a_ifc_class"),
                    "b_ifc_class": raw.get("b_ifc_class"),
                    "a_name": raw.get("a_name"),
                    "b_name": raw.get("b_name"),
                }
                pair_key = tuple(sorted((guid_a, guid_b)))
                occurrences_by_pair.setdefault(pair_key, []).append(occurrence)

            set_summaries.append(set_summary)

    issues: list[dict[str, Any]] = []
    kept_per_set: dict[str, int] = {}
    for occurrences in occurrences_by_pair.values():
        issue = _build_issue(occurrences)
        issues.append(issue)
        for set_id in {o["clash_set_id"] for o in occurrences}:
            kept_per_set[set_id] = kept_per_set.get(set_id, 0) + 1

    for set_summary in set_summaries:
        set_summary.kept_clashes = kept_per_set.get(set_summary.id, 0)

    # Most severe first, then hard clashes before clearance findings.
    issues.sort(
        key=lambda issue: (
            -int(issue["severity"]),
            -MODE_PRIORITY.get(str(issue["clash_mode"]), 0),
            str(issue["fingerprint"]),
        )
    )
    result.issues = issues
    result.summary = ClashRunSummary(
        sets=set_summaries,
        raw_clashes=result.raw_clashes,
        unique_clashes=len(issues),
    )
    return result


__all__ = [
    "ClashRule",
    "ClashRunResult",
    "build_clash_set_dict",
    "rule_from_config",
    "run_clash_detection",
]
