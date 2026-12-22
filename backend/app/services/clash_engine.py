"""3D clash and clearance detection service built on IfcClash.

Each configured clash set is evaluated independently (so a bad selector in one
rule cannot abort the whole audit).  Raw results are then deduplicated: the
same unordered element pair found by several clash sets collapses into a single
issue that keeps the highest severity while recording every contributing set.
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.util.selector
from ifcclash.ifcclash import Clasher, ClashSettings

from app.models.enums import ClashMode, Discipline, IssueSource, IssueStatus, SourceMode
from app.schemas import ClashRunSummary, ClashSetRunSummary
from app.services.ifc_model import list_model_elements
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


@dataclass(frozen=True)
class ClashModel:
    """One IFC file taking part in clash detection (federated or single)."""

    ifc_path: Path
    model_id: str | None = None
    filename: str | None = None
    discipline: Discipline | str | None = None

    @property
    def display_name(self) -> str:
        return self.filename or self.ifc_path.name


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


def _build_clash_set_dict(
    rule: ClashRule, a_paths: Sequence[Path], b_paths: Sequence[Path]
) -> dict[str, Any]:
    mode = ClashMode(rule.mode).value
    entry: dict[str, Any] = {
        "name": rule.name,
        "a": [_source(rule, path, rule.source_mode_a, rule.selector_a) for path in a_paths],
        "b": [_source(rule, path, rule.source_mode_b, rule.selector_b) for path in b_paths],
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


def build_clash_set_dict(rule: ClashRule, ifc_path: Path | Sequence[Path]) -> dict[str, Any]:
    """Translate a :class:`ClashRule` into the dict IfcClash expects.

    ``ifc_path`` may be a single path (legacy single-model call) or a sequence
    of paths; IfcClash evaluates the rule across every source in ``a``/``b``.
    """

    paths = [Path(ifc_path)] if isinstance(ifc_path, str | Path) else [Path(path) for path in ifc_path]
    return _build_clash_set_dict(rule, paths, paths)


def _run_single(
    rule: ClashRule, a_paths: Sequence[Path], b_paths: Sequence[Path], workdir: Path
) -> list[dict[str, Any]]:
    settings = ClashSettings()
    # IfcClash is very chatty on its own logger; keep "ifcclash" at WARNING.
    settings.logger = logging.getLogger("ifcclash")
    settings.output = str(workdir / f"clashes-{rule.id[:8]}.json")
    clasher = Clasher(settings)
    clasher.clash_sets = [_build_clash_set_dict(rule, a_paths, b_paths)]
    clasher.clash()
    raw = clasher.clash_sets[0].get("clashes") or {}
    return [value for value in raw.values() if isinstance(value, dict)]


def _normalize_models(ifc_paths: Path | str | Sequence[Path | ClashModel]) -> list[ClashModel]:
    if isinstance(ifc_paths, str | Path):
        path = Path(ifc_paths)
        return [ClashModel(ifc_path=path, filename=path.name)]
    models: list[ClashModel] = []
    for item in ifc_paths:
        if isinstance(item, ClashModel):
            models.append(item)
        else:
            path = Path(item)
            models.append(ClashModel(ifc_path=path, filename=path.name))
    return models


def _matching_paths(
    mode: SourceMode,
    selector: str,
    side: str,
    models: Sequence[ClashModel],
    ifc_cache: dict[Path, ifcopenshell.file | None],
) -> tuple[list[Path], str | None]:
    """Return only the model paths where the rule selector matches elements.

    IfcClash asserts that every source produces at least one geometry; adding
    a source with zero matches (common when a selector targets a discipline
    absent from one file of a federation) would abort the whole clash set.
    """

    chosen = (selector or "").strip()
    paths: list[Path] = []
    for model in models:
        if model.ifc_path not in ifc_cache:
            try:
                ifc_cache[model.ifc_path] = ifcopenshell.open(str(model.ifc_path))
            except Exception:
                ifc_cache[model.ifc_path] = None
        ifc = ifc_cache[model.ifc_path]
        if ifc is None:
            raise RuntimeError(f"Could not open IFC file: {model.ifc_path}")
        all_elements = set(list_model_elements(ifc))
        try:
            if mode is SourceMode.ALL or not chosen:
                elements = all_elements
            elif mode is SourceMode.EXCLUDE:
                elements = all_elements - set(ifcopenshell.util.selector.filter_elements(ifc, chosen))
            else:
                elements = set(ifcopenshell.util.selector.filter_elements(ifc, chosen))
        except Exception as exc:
            return [], f"Invalid selector {selector!r} (mode {mode.value}) on side {side}: {exc}"
        if elements:
            paths.append(model.ifc_path)
    if not paths:
        return [], f"No elements matched selector {selector!r} (mode {mode.value}) on side {side}"
    return paths, None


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


def _model_identity(model: ClashModel | None) -> str | None:
    if model is None:
        return None
    if model.model_id is not None:
        return str(model.model_id)
    return model.display_name


def _discipline(value: Discipline | str | None) -> Discipline | None:
    if value is None:
        return None
    if isinstance(value, Discipline):
        return value
    try:
        return Discipline(str(value))
    except ValueError:
        return None


def _build_issue(occurrences: list[dict[str, Any]], *, multi_model: bool) -> dict[str, Any]:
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
    model_a: ClashModel | None = winner.get("model_a")
    model_b: ClashModel | None = winner.get("model_b")
    identity_a = _model_identity(model_a) or ""
    identity_b = _model_identity(model_b) or ""
    discipline_a = _discipline(model_a.discipline) if model_a is not None else None
    discipline_b = _discipline(model_b.discipline) if model_b is not None else None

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
    if multi_model:
        fingerprint_value = fingerprint(
            "clash", *sorted((f"{identity_a}:{guid_a}", f"{identity_b}:{guid_b}"))
        )
    else:
        fingerprint_value = fingerprint("clash", *sorted((guid_a, guid_b)))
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
            "model_id": str(model_a.model_id) if model_a is not None and model_a.model_id else None,
            "model_name": model_a.display_name if model_a is not None else None,
            "discipline": discipline_a.value if discipline_a is not None else None,
        },
        "b": {
            "global_id": guid_b,
            "ifc_class": winner.get("b_ifc_class"),
            "name": winner.get("b_name"),
            "model_id": str(model_b.model_id) if model_b is not None and model_b.model_id else None,
            "model_name": model_b.display_name if model_b is not None else None,
            "discipline": discipline_b.value if discipline_b is not None else None,
        },
        "severity_rationale": (
            "Hard clash (collision) is always critical"
            if mode == ClashMode.COLLISION.value
            else f"Highest severity across {len(occurrences)} detection(s): {severity}"
        ),
    }

    return {
        "source_type": IssueSource.CLASH,
        "fingerprint": fingerprint_value,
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
        "model_a_id": model_a.model_id if model_a is not None else None,
        "model_a_discipline": discipline_a,
        "model_a_name": model_a.display_name if model_a is not None else None,
        "model_b_id": model_b.model_id if model_b is not None else None,
        "model_b_discipline": discipline_b,
        "model_b_name": model_b.display_name if model_b is not None else None,
        "specification": winner["clash_set_name"][:255],
        "requirement": f"{primary_mode_label} · {len(occurrences)} clash set(s)"[:255],
        "location": _point_dict(points),
        "location_2": _point_dict(points_2),
        "distance": round(distance, 4),
        "clash_mode": mode,
        "details": details,
    }


def run_clash_detection(
    ifc_paths: Path | str | Sequence[Path | ClashModel], rules: list[ClashRule]
) -> ClashRunResult:
    """Run every clash rule across ``ifc_paths`` and deduplicate findings.

    ``ifc_paths`` may be a single path (legacy single-model call) or a
    sequence of paths / :class:`ClashModel` entries.  In federated mode every
    rule is evaluated with all matching models in IfcClash's ``a`` / ``b``
    source arrays, and findings carry model provenance.
    """

    result = ClashRunResult()
    models = _normalize_models(ifc_paths)
    multi_model = len(models) > 1
    if not rules or not models:
        return result

    ifc_cache: dict[Path, ifcopenshell.file | None] = {}
    guid_models: dict[str, list[ClashModel]] = {}
    for model in models:
        try:
            ifc = ifcopenshell.open(str(model.ifc_path))
        except Exception as exc:
            raise RuntimeError(f"Could not open IFC file {model.ifc_path}: {exc}") from exc
        ifc_cache[model.ifc_path] = ifc
        for element in list_model_elements(ifc):
            guid = str(getattr(element, "GlobalId", "") or "")
            if guid:
                guid_models.setdefault(guid, []).append(model)

    def resolve_model(guid: str, side_paths: Sequence[Path]) -> ClashModel | None:
        candidates = guid_models.get(guid, [])
        if not candidates:
            return None
        side_set = set(side_paths)
        for candidate in candidates:
            if candidate.ifc_path in side_set:
                return candidate
        return candidates[0]

    occurrences_by_pair: dict[tuple[tuple[str, str], tuple[str, str]], list[dict[str, Any]]] = {}
    set_summaries: list[ClashSetRunSummary] = []

    with tempfile.TemporaryDirectory(prefix="geobim-clash-") as tmp:
        workdir = Path(tmp)
        for rule in rules:
            mode = ClashMode(rule.mode)
            set_summary = ClashSetRunSummary(id=rule.id, name=rule.name, mode=mode.value)
            a_paths, error_a = _matching_paths(rule.source_mode_a, rule.selector_a, "a", models, ifc_cache)
            if error_a:
                logger.warning("Clash set %r skipped: %s", rule.name, error_a)
                set_summary.error = error_a[:500]
                set_summaries.append(set_summary)
                continue
            b_paths, error_b = _matching_paths(rule.source_mode_b, rule.selector_b, "b", models, ifc_cache)
            if error_b:
                logger.warning("Clash set %r skipped: %s", rule.name, error_b)
                set_summary.error = error_b[:500]
                set_summaries.append(set_summary)
                continue
            try:
                raw_clashes = _run_single(rule, a_paths, b_paths, workdir)
            except Exception as exc:
                logger.warning("Clash set %r failed: %s", rule.name, exc)
                set_summary.error = f"{type(exc).__name__}: {exc}"[:500]
                set_summaries.append(set_summary)
                continue

            set_summary.raw_clashes = len(raw_clashes)
            result.raw_clashes += len(raw_clashes)
            logger.info(
                "Clash set %r (%s) produced %d raw result(s) across %d/%d source(s)",
                rule.name,
                mode.value,
                len(raw_clashes),
                len(a_paths),
                len(b_paths),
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
                model_a = resolve_model(guid_a, a_paths)
                model_b = resolve_model(guid_b, b_paths)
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
                    "model_a": model_a,
                    "model_b": model_b,
                }
                if multi_model:
                    key_a = (_model_identity(model_a) or "", guid_a)
                    key_b = (_model_identity(model_b) or "", guid_b)
                else:
                    key_a = ("", guid_a)
                    key_b = ("", guid_b)
                pair_key = tuple(sorted((key_a, key_b)))
                occurrences_by_pair.setdefault(pair_key, []).append(occurrence)

            set_summaries.append(set_summary)

    issues: list[dict[str, Any]] = []
    kept_per_set: dict[str, int] = {}
    for occurrences in occurrences_by_pair.values():
        issue = _build_issue(occurrences, multi_model=multi_model)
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
    "ClashModel",
    "ClashRule",
    "ClashRunResult",
    "build_clash_set_dict",
    "rule_from_config",
    "run_clash_detection",
]
