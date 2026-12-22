"""Georeferencing extraction and federated CRS consistency checks.

Per-model extraction reads the IFC projected CRS, map conversion parameters,
grid north, project length unit and ``IfcSite`` coordinates (including the
IFC2X3 ``ePSet_ProjectedCRS`` / ``ePSet_MapConversion`` fallback).  Local
geometry bounds are transformed into map coordinates with
``ifcopenshell.util.geolocation.auto_local2global``.

The federation checks compare all models of a multi-file audit and emit
normalised ``source_type="georef"`` issue payloads.  Findings never abort the
pipeline: callers persist the report and continue with GLB conversion.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.util.element
import ifcopenshell.util.geolocation as geo_util
import ifcopenshell.util.unit as unit_util
import numpy as np

from app.models.enums import Discipline, GeorefStatus, IssueSource, IssueStatus
from app.schemas import Bounds
from app.services.scoring import fingerprint

EPSG_PATTERN = re.compile(r"^EPSG:\d+$", re.IGNORECASE)
REQUIRED_MAP_CONVERSION_FIELDS: tuple[str, ...] = (
    "Eastings",
    "Northings",
    "OrthogonalHeight",
    "XAxisAbscissa",
    "XAxisOrdinate",
    "Scale",
)
DEFAULT_ORIGIN_TOLERANCE_M = 0.05
DEFAULT_SCALE_TOLERANCE = 0.001
DEFAULT_GRID_NORTH_TOLERANCE_DEG = 0.05
MIN_PLAUSIBLE_SCALE = 0.9
MAX_PLAUSIBLE_SCALE = 1.1

_UNIT_ALIASES: dict[str, str] = {
    "METER": "METRE",
    "METERS": "METRE",
    "METRES": "METRE",
    "MILLIMETER": "MILLIMETRE",
    "MILLIMETERS": "MILLIMETRE",
    "MILLIMETRES": "MILLIMETRE",
    "CENTIMETER": "CENTIMETRE",
    "CENTIMETERS": "CENTIMETRE",
    "CENTIMETRES": "CENTIMETRE",
    "FEET": "FOOT",
    "US SURVEY FOOT": "FOOT_US",
    "US SURVEY FEET": "FOOT_US",
}


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GeorefTolerances:
    """Configurable tolerances for federated georeferencing drift checks."""

    origin_m: float = DEFAULT_ORIGIN_TOLERANCE_M
    scale: float = DEFAULT_SCALE_TOLERANCE
    grid_north_deg: float = DEFAULT_GRID_NORTH_TOLERANCE_DEG


@dataclass
class ModelGeoref:
    """Extracted georeferencing facts for one IFC model."""

    key: str
    filename: str
    discipline: Discipline
    ifc_schema: str
    length_unit: str
    length_unit_scale: float
    crs: dict[str, Any] | None = None
    crs_name: str | None = None
    crs_valid: bool = False
    map_conversion: dict[str, float | None] | None = None
    map_conversion_missing: list[str] = field(default_factory=list)
    map_unit: str | None = None
    grid_north_deg: float = 0.0
    site: dict[str, Any] | None = None
    bounds_local: dict[str, list[float]] | None = None
    bounds_global: dict[str, list[float]] | None = None
    georeferenced: bool = False

    @property
    def normalized_crs(self) -> str | None:
        return normalize_epsg(self.crs_name)

    @property
    def scale(self) -> float | None:
        if self.map_conversion is None:
            return None
        return self.map_conversion.get("Scale")

    def label(self) -> str:
        return f"{self.filename} ({self.discipline.value})"

    def to_geolocation_dict(self) -> dict[str, Any]:
        """JSON-safe payload persisted in ``audit_models.geolocation``."""

        return {
            "ifc_schema": self.ifc_schema,
            "length_unit": self.length_unit,
            "length_unit_scale": self.length_unit_scale,
            "crs": self.crs,
            "crs_name": self.crs_name,
            "crs_valid": self.crs_valid,
            "normalized_crs": self.normalized_crs,
            "map_conversion": self.map_conversion,
            "map_conversion_missing": list(self.map_conversion_missing),
            "map_unit": self.map_unit,
            "grid_north_deg": self.grid_north_deg,
            "site": self.site,
            "georeferenced": self.georeferenced,
        }

    def to_report_dict(self, checks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        payload = {
            "model_id": self.key,
            "filename": self.filename,
            "discipline": self.discipline.value,
            **self.to_geolocation_dict(),
            "bounds_local": self.bounds_local,
            "bounds_global": self.bounds_global,
            "checks": [
                {
                    "code": check["code"],
                    "level": check["level"],
                    "severity": check["severity"],
                    "title": check["title"],
                    "message": check["message"],
                    "details": check["details"],
                }
                for check in (checks or [])
            ],
        }
        return payload


@dataclass
class GeorefCheckResult:
    """Outcome of georeferencing checks for a set of models."""

    status: GeorefStatus
    report: dict[str, Any]
    issues: list[dict[str, Any]] = field(default_factory=list)
    models: dict[str, ModelGeoref] = field(default_factory=dict)


@dataclass(frozen=True)
class GeorefModelInput:
    """Input descriptor for the convenience :func:`check_georeferencing` helper."""

    key: str
    filename: str
    discipline: Discipline | str
    ifc_path: Path
    bounds_local: Bounds | dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Small normalisation helpers
# ---------------------------------------------------------------------------


def normalize_epsg(value: str | None) -> str | None:
    """Return an upper-case ``EPSG:<digits>`` code, or ``None`` if invalid."""

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        text = f"EPSG:{text}"
    if not EPSG_PATTERN.match(text):
        return None
    return text.upper()


def _canonical_unit(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).strip().upper().replace("_", " ").split())
    if not text:
        return None
    return _UNIT_ALIASES.get(text, text)


def _unit_label(unit_entity: Any) -> str | None:
    if unit_entity is None:
        return None
    if isinstance(unit_entity, str):
        return _canonical_unit(unit_entity)
    try:
        name = unit_util.get_full_unit_name(unit_entity)
    except Exception:
        name = getattr(unit_entity, "Name", None)
    return _canonical_unit(name)


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _bounds_to_dict(bounds: Bounds | dict[str, Any] | None) -> dict[str, list[float]] | None:
    if bounds is None:
        return None
    if isinstance(bounds, Bounds):
        data = bounds.model_dump()
    elif isinstance(bounds, dict):
        data = bounds
    else:
        return None
    try:
        minimum = [round(float(v), 4) for v in data["min"]]
        maximum = [round(float(v), 4) for v in data["max"]]
    except (KeyError, TypeError, ValueError):
        return None
    if len(minimum) < 3 or len(maximum) < 3:
        return None
    return {"min": minimum[:3], "max": maximum[:3]}


def _dms_to_dd(values: Sequence[Any] | None) -> float | None:
    if not values:
        return None
    try:
        parts = [float(part) for part in values]
    except (TypeError, ValueError):
        return None
    if not parts or not all(math.isfinite(part) for part in parts):
        return None
    sign = -1.0 if any(part < 0 for part in parts) else 1.0
    parts = [abs(part) for part in parts] + [0.0] * max(0, 4 - len(parts))
    degrees, minutes, seconds, microseconds = parts[:4]
    dd = degrees + minutes / 60.0 + seconds / 3600.0 + microseconds / 3_600_000_000.0
    return round(sign * dd, 8)


# ---------------------------------------------------------------------------
# Per-model extraction
# ---------------------------------------------------------------------------


def _extract_crs(ifc: ifcopenshell.file) -> tuple[dict[str, Any] | None, str | None, str | None, bool]:
    raw: dict[str, Any] | None = None
    if ifc.schema == "IFC2X3":
        projects = ifc.by_type("IfcProject")
        if projects:
            try:
                raw = ifcopenshell.util.element.get_pset(projects[0], "ePSet_ProjectedCRS") or None
            except Exception:
                raw = None
    else:
        try:
            raw = geo_util.get_crs(ifc)
        except Exception:
            raw = None
        if not raw:
            crs_entities = ifc.by_type("IfcProjectedCRS")
            if crs_entities:
                raw = crs_entities[0].get_info()
    if not raw:
        return None, None, None, False

    info: dict[str, Any] = {}
    for field_name in (
        "type",
        "Name",
        "Description",
        "GeodeticDatum",
        "VerticalDatum",
        "MapProjection",
        "MapZone",
    ):
        value = raw.get(field_name)
        if value is not None:
            info[field_name] = str(value)
    map_unit = _unit_label(raw.get("MapUnit"))
    if map_unit:
        info["MapUnit"] = map_unit
    crs_name = str(raw.get("Name")).strip() if raw.get("Name") is not None else None
    if crs_name == "":
        crs_name = None
    valid = bool(crs_name and EPSG_PATTERN.match(crs_name))
    return info, crs_name, map_unit, valid


def _extract_map_conversion(ifc: ifcopenshell.file) -> tuple[dict[str, float | None] | None, list[str]]:
    raw: dict[str, Any] | None = None
    if ifc.schema == "IFC2X3":
        projects = ifc.by_type("IfcProject")
        if projects:
            try:
                pset = ifcopenshell.util.element.get_pset(projects[0], "ePSet_MapConversion")
            except Exception:
                pset = None
            if pset:
                raw = dict(pset)
    else:
        for operation in ifc.by_type("IfcCoordinateOperation"):
            if operation.is_a("IfcMapConversion") or operation.is_a("IfcMapConversionScaled"):
                raw = {name: getattr(operation, name, None) for name in REQUIRED_MAP_CONVERSION_FIELDS}
                break
    if raw is None:
        return None, list(REQUIRED_MAP_CONVERSION_FIELDS)

    values: dict[str, float | None] = {}
    missing: list[str] = []
    for name in REQUIRED_MAP_CONVERSION_FIELDS:
        number = _as_float(raw.get(name))
        values[name] = number
        if number is None:
            missing.append(name)
    return values, missing


def _extract_site(ifc: ifcopenshell.file) -> dict[str, Any] | None:
    sites = ifc.by_type("IfcSite")
    if not sites:
        return None
    site = sites[0]
    latitude = _dms_to_dd(getattr(site, "RefLatitude", None))
    longitude = _dms_to_dd(getattr(site, "RefLongitude", None))
    elevation = _as_float(getattr(site, "RefElevation", None))
    if latitude is None and longitude is None and elevation is None:
        return None
    return {
        "name": getattr(site, "Name", None),
        "latitude": latitude,
        "longitude": longitude,
        "elevation": elevation,
    }


def _compute_global_bounds(
    ifc: ifcopenshell.file,
    bounds_local: dict[str, list[float]] | None,
) -> dict[str, list[float]] | None:
    if not bounds_local:
        return None
    minimum = np.asarray(bounds_local["min"], dtype=float)
    maximum = np.asarray(bounds_local["max"], dtype=float)
    points: list[np.ndarray] = []
    for x in (minimum[0], maximum[0]):
        for y in (minimum[1], maximum[1]):
            for z in (minimum[2], maximum[2]):
                # Geometry scan bounds are always SI metres (world coordinates);
                # auto_local2global returns map units (metres for our fixtures).
                local = np.eye(4)
                local[:3, 3] = [x, y, z]
                try:
                    global_matrix = geo_util.auto_local2global(ifc, local)
                except Exception:
                    return None
                points.append(np.asarray(global_matrix[:3, 3], dtype=float))
    if not points:
        return None
    stacked = np.vstack(points)
    return {
        "min": [round(float(v), 4) for v in stacked.min(axis=0)],
        "max": [round(float(v), 4) for v in stacked.max(axis=0)],
    }


def extract_model_georef(
    ifc_path: Path,
    *,
    key: str,
    filename: str,
    discipline: Discipline | str = Discipline.OTHER,
    bounds_local: Bounds | dict[str, Any] | None = None,
    ifc_file: ifcopenshell.file | None = None,
) -> ModelGeoref:
    """Extract georeferencing facts for a single IFC model."""

    ifc = ifc_file if ifc_file is not None else ifcopenshell.open(str(ifc_path))
    discipline_value = discipline if isinstance(discipline, Discipline) else Discipline(discipline)
    schema = str(ifc.schema)

    try:
        unit_entity = unit_util.get_project_unit(ifc, "LENGTHUNIT")
        length_unit = _unit_label(unit_entity) or "UNKNOWN"
    except Exception:
        length_unit = "UNKNOWN"
    try:
        length_unit_scale = float(unit_util.calculate_unit_scale(ifc, "LENGTHUNIT") or 1.0)
    except Exception:
        length_unit_scale = 1.0

    crs_info, crs_name, map_unit, crs_valid = _extract_crs(ifc)
    map_conversion, missing = _extract_map_conversion(ifc)
    try:
        grid_north = float(geo_util.get_grid_north(ifc))
    except Exception:
        grid_north = 0.0
    if not math.isfinite(grid_north):
        grid_north = 0.0

    scale = map_conversion.get("Scale") if map_conversion else None
    georeferenced = bool(crs_valid and map_conversion is not None and not missing and scale and scale > 0)
    local_bounds = _bounds_to_dict(bounds_local)
    global_bounds = _compute_global_bounds(ifc, local_bounds) if georeferenced else None

    return ModelGeoref(
        key=str(key),
        filename=filename,
        discipline=discipline_value,
        ifc_schema=schema,
        length_unit=length_unit,
        length_unit_scale=length_unit_scale,
        crs=crs_info,
        crs_name=crs_name,
        crs_valid=crs_valid,
        map_conversion=map_conversion,
        map_conversion_missing=missing,
        map_unit=map_unit,
        grid_north_deg=round(grid_north, 6),
        site=_extract_site(ifc),
        bounds_local=local_bounds,
        bounds_global=global_bounds,
        georeferenced=georeferenced,
    )


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _check(
    code: str,
    level: str,
    severity: int,
    title: str,
    message: str,
    model_ids: Sequence[str],
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "level": level,
        "severity": int(severity),
        "title": title if len(title) <= 320 else title[:317] + "…",
        "message": message,
        "model_ids": [str(model_id) for model_id in model_ids],
        "details": details or {},
    }


def _model_checks(model: ModelGeoref, expected_epsg: str | None) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    label = model.label()

    if model.crs is None:
        checks.append(
            _check(
                "crs_missing",
                "fail",
                4,
                f"Georeferencing: missing IfcProjectedCRS — {model.filename}",
                f"{label} does not declare an IfcProjectedCRS; a valid EPSG-coded coordinate "
                "reference system is required for federated coordination.",
                [model.key],
            )
        )
    elif not model.crs_valid:
        checks.append(
            _check(
                "crs_invalid",
                "fail",
                4,
                f"Georeferencing: invalid CRS name — {model.filename}",
                f"{label} declares CRS name {model.crs_name!r}; the CRS name must match "
                "'EPSG:<digits>' (for example 'EPSG:26918').",
                [model.key],
                {"crs_name": model.crs_name},
            )
        )
    elif expected_epsg and model.normalized_crs != expected_epsg:
        checks.append(
            _check(
                "expected_epsg_mismatch",
                "fail",
                4,
                f"Georeferencing: CRS {model.normalized_crs} does not match expected "
                f"{expected_epsg} — {model.filename}",
                f"{label} is georeferenced in {model.normalized_crs}, but the audit expects {expected_epsg}.",
                [model.key],
                {"crs": model.normalized_crs, "expected_epsg": expected_epsg},
            )
        )

    if model.map_conversion is None:
        checks.append(
            _check(
                "map_conversion_missing",
                "fail",
                4,
                f"Georeferencing: missing IfcMapConversion — {model.filename}",
                f"{label} has no IfcMapConversion (or IFC2X3 ePSet_MapConversion); local "
                "coordinates cannot be transformed to map coordinates.",
                [model.key],
            )
        )
    elif model.map_conversion_missing:
        checks.append(
            _check(
                "map_conversion_incomplete",
                "fail",
                4,
                f"Georeferencing: incomplete IfcMapConversion — {model.filename}",
                f"{label} is missing map conversion parameter(s): {', '.join(model.map_conversion_missing)}.",
                [model.key],
                {"missing": list(model.map_conversion_missing)},
            )
        )
    else:
        scale = model.scale
        if scale is None or scale <= 0:
            checks.append(
                _check(
                    "map_conversion_scale_invalid",
                    "fail",
                    4,
                    f"Georeferencing: non-positive map conversion scale — {model.filename}",
                    f"{label} declares a non-positive map conversion Scale ({scale}); "
                    "the scale must be greater than zero.",
                    [model.key],
                    {"scale": scale},
                )
            )
        elif not MIN_PLAUSIBLE_SCALE <= scale <= MAX_PLAUSIBLE_SCALE:
            checks.append(
                _check(
                    "map_conversion_scale_unusual",
                    "warn",
                    3,
                    f"Georeferencing: unusual map conversion scale — {model.filename}",
                    f"{label} declares Scale={scale}, which is outside the typical range "
                    f"[{MIN_PLAUSIBLE_SCALE}, {MAX_PLAUSIBLE_SCALE}]. Verify the map conversion.",
                    [model.key],
                    {"scale": scale},
                )
            )

    if model.map_unit and model.length_unit and model.map_unit != model.length_unit:
        checks.append(
            _check(
                "map_unit_mismatch",
                "warn",
                3,
                f"Georeferencing: map unit {model.map_unit} differs from project unit "
                f"{model.length_unit} — {model.filename}",
                f"{label} uses project length unit {model.length_unit} but the projected CRS "
                f"MapUnit is {model.map_unit}.",
                [model.key],
                {"map_unit": model.map_unit, "project_unit": model.length_unit},
            )
        )

    return checks


def _bbox_overlap(a: dict[str, list[float]], b: dict[str, list[float]]) -> dict[str, float]:
    dx = min(a["max"][0], b["max"][0]) - max(a["min"][0], b["min"][0])
    dy = min(a["max"][1], b["max"][1]) - max(a["min"][1], b["min"][1])
    dz = min(a["max"][2], b["max"][2]) - max(a["min"][2], b["min"][2])
    xy_area = max(0.0, dx) * max(0.0, dy)
    volume = xy_area * max(0.0, dz)
    return {"xy_overlap_area_m2": xy_area, "overlap_volume_m3": volume}


def _federation_checks(
    models: list[ModelGeoref], tolerances: GeorefTolerances
) -> tuple[list[dict[str, Any]], bool]:
    checks: list[dict[str, Any]] = []
    if len(models) < 2:
        return checks, False
    all_keys = [model.key for model in models]

    schemas = {model.ifc_schema for model in models}
    if len(schemas) > 1:
        breakdown = ", ".join(f"{model.filename}={model.ifc_schema}" for model in models)
        checks.append(
            _check(
                "schema_mismatch",
                "warn",
                3,
                "Georeferencing: IFC schema mismatch across federated models",
                f"Federated models use different IFC schemas ({breakdown}); verify that "
                "coordinate conventions are consistent across exports.",
                all_keys,
                {"schemas": {model.filename: model.ifc_schema for model in models}},
            )
        )

    valid_crs_models = [model for model in models if model.crs_valid]
    unreferenced = [model for model in models if not model.crs_valid]
    if valid_crs_models and unreferenced:
        names = ", ".join(model.label() for model in unreferenced)
        checks.append(
            _check(
                "crs_unreferenced_member",
                "fail",
                4,
                "Georeferencing: federated model(s) without a valid CRS",
                f"Some federated models declare a valid projected CRS while these do not: {names}.",
                [model.key for model in unreferenced],
                {"models": {model.filename: model.crs_name for model in unreferenced}},
            )
        )

    geo_ready = [model for model in models if model.georeferenced]
    incomplete = [model for model in models if model.crs_valid and not model.georeferenced]
    if geo_ready and incomplete:
        names = ", ".join(model.label() for model in incomplete)
        checks.append(
            _check(
                "unreferenced_member",
                "fail",
                4,
                "Georeferencing: federated model(s) without a complete map conversion",
                f"Some federated models are fully georeferenced while these are not: {names}.",
                [model.key for model in incomplete],
                {"models": {model.filename: model.crs_name for model in incomplete}},
            )
        )

    crs_groups: dict[str, list[ModelGeoref]] = {}
    for model in valid_crs_models:
        crs_groups.setdefault(model.normalized_crs or "", []).append(model)
    if len(crs_groups) > 1:
        breakdown = ", ".join(f"{model.filename}={model.normalized_crs}" for model in valid_crs_models)
        checks.append(
            _check(
                "crs_mismatch",
                "fail",
                4,
                "Georeferencing: CRS mismatch across federated models",
                f"Federated models declare different projected CRS: {breakdown}.",
                [model.key for model in valid_crs_models],
                {"crs": {model.filename: model.normalized_crs for model in valid_crs_models}},
            )
        )

    units = {model.length_unit for model in models if model.length_unit and model.length_unit != "UNKNOWN"}
    if len(units) > 1:
        breakdown = ", ".join(f"{model.filename}={model.length_unit}" for model in models)
        checks.append(
            _check(
                "length_unit_mismatch",
                "warn",
                3,
                "Georeferencing: length unit mismatch across federated models",
                f"Federated models use different project length units ({breakdown}).",
                all_keys,
                {"units": {model.filename: model.length_unit for model in models}},
            )
        )

    geo_models = [model for model in models if model.georeferenced and model.bounds_global]
    bbox_failed = False
    for index, first in enumerate(geo_models):
        for second in geo_models[index + 1 :]:
            assert first.bounds_global is not None and second.bounds_global is not None
            overlap = _bbox_overlap(first.bounds_global, second.bounds_global)
            if overlap["xy_overlap_area_m2"] <= 1e-9:
                bbox_failed = True
                checks.append(
                    _check(
                        "zero_bbox_overlap",
                        "fail",
                        5,
                        f"Georeferencing: zero bounding-box overlap — {first.filename} ↔ {second.filename}",
                        f"Global bounding boxes of {first.label()} and {second.label()} have zero "
                        "horizontal overlap. Their map coordinates place the models in different "
                        "locations; check CRS, Eastings/Northings and scale before coordinating.",
                        [first.key, second.key],
                        {
                            **{key: round(value, 6) for key, value in overlap.items()},
                            "bounds_global": {
                                first.filename: first.bounds_global,
                                second.filename: second.bounds_global,
                            },
                        },
                    )
                )
    if bbox_failed:
        # Fail fast: once global bounding boxes do not overlap, drift comparisons
        # would only add noise to an already critical spatial failure.
        return checks, True

    for crs, group in crs_groups.items():
        comparable = [
            model
            for model in group
            if model.georeferenced
            and model.map_conversion is not None
            and not model.map_conversion_missing
            and model.scale is not None
            and model.scale > 0
        ]
        if len(comparable) < 2:
            continue
        reference = comparable[0]
        assert reference.map_conversion is not None and reference.scale is not None
        for other in comparable[1:]:
            assert other.map_conversion is not None and other.scale is not None
            deltas = {
                name: float(other.map_conversion[name] or 0.0) - float(reference.map_conversion[name] or 0.0)
                for name in ("Eastings", "Northings", "OrthogonalHeight")
            }
            horizontal = math.hypot(deltas["Eastings"], deltas["Northings"])
            vertical = abs(deltas["OrthogonalHeight"])
            if horizontal > tolerances.origin_m or vertical > tolerances.origin_m:
                checks.append(
                    _check(
                        "origin_drift",
                        "fail",
                        4,
                        f"Georeferencing: map origin drift — {reference.filename} ↔ {other.filename}",
                        f"{other.label()} map conversion origin differs from {reference.label()} by "
                        f"{horizontal:.3f} m horizontally and {vertical:.3f} m vertically "
                        f"(tolerance {tolerances.origin_m} m).",
                        [reference.key, other.key],
                        {
                            "crs": crs,
                            "delta_eastings_m": round(deltas["Eastings"], 4),
                            "delta_northings_m": round(deltas["Northings"], 4),
                            "delta_height_m": round(deltas["OrthogonalHeight"], 4),
                            "horizontal_m": round(horizontal, 4),
                            "vertical_m": round(vertical, 4),
                            "tolerance_m": tolerances.origin_m,
                        },
                    )
                )

            reference_scale = float(reference.scale)
            other_scale = float(other.scale)
            relative = abs(other_scale - reference_scale) / max(abs(reference_scale), 1e-12)
            if relative > tolerances.scale:
                checks.append(
                    _check(
                        "scale_drift",
                        "fail",
                        4,
                        f"Georeferencing: map scale drift — {reference.filename} ↔ {other.filename}",
                        f"{other.label()} map conversion Scale ({other_scale}) differs from "
                        f"{reference.label()} ({reference_scale}) by {relative:.6f} relative "
                        f"(tolerance {tolerances.scale}).",
                        [reference.key, other.key],
                        {
                            "crs": crs,
                            "reference_scale": reference_scale,
                            "model_scale": other_scale,
                            "relative_delta": round(relative, 8),
                            "tolerance": tolerances.scale,
                        },
                    )
                )

            north_delta = abs(((other.grid_north_deg - reference.grid_north_deg + 180.0) % 360.0) - 180.0)
            if north_delta > tolerances.grid_north_deg:
                checks.append(
                    _check(
                        "grid_north_drift",
                        "fail",
                        4,
                        f"Georeferencing: grid north drift — {reference.filename} ↔ {other.filename}",
                        f"{other.label()} grid north ({other.grid_north_deg:.4f}°) differs from "
                        f"{reference.label()} ({reference.grid_north_deg:.4f}°) by "
                        f"{north_delta:.4f}° (tolerance {tolerances.grid_north_deg}°).",
                        [reference.key, other.key],
                        {
                            "crs": crs,
                            "reference_grid_north_deg": reference.grid_north_deg,
                            "model_grid_north_deg": other.grid_north_deg,
                            "delta_deg": round(north_delta, 6),
                            "tolerance_deg": tolerances.grid_north_deg,
                        },
                    )
                )

    return checks, False


def _pairwise_alignments(
    models: Sequence[ModelGeoref], checks: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Summarize pairwise CRS, extent and map-conversion alignment for the report."""

    pairwise: list[dict[str, Any]] = []
    for index, first in enumerate(models):
        for second in models[index + 1 :]:
            key_pair = {first.key, second.key}
            crs_match = (
                first.normalized_crs == second.normalized_crs
                if first.crs_valid and second.crs_valid
                else None
            )
            schema_match = first.ifc_schema == second.ifc_schema
            known_units = {"", "UNKNOWN"}
            if first.length_unit in known_units or second.length_unit in known_units:
                length_unit_match: bool | None = None
            else:
                length_unit_match = first.length_unit == second.length_unit

            pair_checks: list[str] = []
            if not schema_match:
                pair_checks.append("schema_mismatch")
            if length_unit_match is False:
                pair_checks.append("length_unit_mismatch")
            if crs_match is False:
                pair_checks.append("crs_mismatch")
            for check in checks:
                code = check["code"]
                if (
                    code
                    in {
                        "zero_bbox_overlap",
                        "origin_drift",
                        "scale_drift",
                        "grid_north_drift",
                        "crs_unreferenced_member",
                        "unreferenced_member",
                    }
                    and set(check["model_ids"]) == key_pair
                    and code not in pair_checks
                ):
                    pair_checks.append(code)

            bounds_overlap: bool | None = None
            xy_overlap: float | None = None
            overlap_volume: float | None = None
            if first.bounds_global is not None and second.bounds_global is not None:
                overlap = _bbox_overlap(first.bounds_global, second.bounds_global)
                xy_overlap = round(overlap["xy_overlap_area_m2"], 6)
                overlap_volume = round(overlap["overlap_volume_m3"], 6)
                bounds_overlap = overlap["xy_overlap_area_m2"] > 1e-9

            horizontal_delta: float | None = None
            vertical_delta: float | None = None
            scale_delta: float | None = None
            north_delta: float | None = None
            if (
                first.map_conversion is not None
                and second.map_conversion is not None
                and not first.map_conversion_missing
                and not second.map_conversion_missing
            ):
                delta_e = float(second.map_conversion.get("Eastings") or 0.0) - float(
                    first.map_conversion.get("Eastings") or 0.0
                )
                delta_n = float(second.map_conversion.get("Northings") or 0.0) - float(
                    first.map_conversion.get("Northings") or 0.0
                )
                delta_h = float(second.map_conversion.get("OrthogonalHeight") or 0.0) - float(
                    first.map_conversion.get("OrthogonalHeight") or 0.0
                )
                horizontal_delta = round(math.hypot(delta_e, delta_n), 4)
                vertical_delta = round(abs(delta_h), 4)
            if first.scale is not None and second.scale is not None and first.scale > 0 and second.scale > 0:
                scale_delta = round(abs(float(second.scale) - float(first.scale)) / float(first.scale), 8)
            north_delta = round(
                abs(((second.grid_north_deg - first.grid_north_deg + 180.0) % 360.0) - 180.0), 6
            )

            pairwise.append(
                {
                    "model_a_id": first.key,
                    "model_b_id": second.key,
                    "model_a_filename": first.filename,
                    "model_b_filename": second.filename,
                    "model_a_discipline": first.discipline.value,
                    "model_b_discipline": second.discipline.value,
                    "crs_match": crs_match,
                    "schema_match": schema_match,
                    "length_unit_match": length_unit_match,
                    "both_georeferenced": first.georeferenced and second.georeferenced,
                    "bounds_overlap": bounds_overlap,
                    "xy_overlap_area_m2": xy_overlap,
                    "overlap_volume_m3": overlap_volume,
                    "origin_horizontal_delta_m": horizontal_delta,
                    "origin_vertical_delta_m": vertical_delta,
                    "scale_relative_delta": scale_delta,
                    "grid_north_delta_deg": north_delta,
                    "checks": pair_checks,
                    "aligned": (
                        not pair_checks
                        and bounds_overlap is not False
                        and first.georeferenced
                        and second.georeferenced
                    ),
                }
            )
    return pairwise


def _issue_from_check(check: dict[str, Any], models_by_key: dict[str, ModelGeoref]) -> dict[str, Any]:
    model_ids = list(check["model_ids"])
    model_a = models_by_key.get(model_ids[0]) if model_ids else None
    model_b = models_by_key.get(model_ids[1]) if len(model_ids) > 1 else None
    involved = [models_by_key[key] for key in model_ids if key in models_by_key]
    details = {
        "code": check["code"],
        "level": check["level"],
        "model_ids": model_ids,
        "models": [
            {"id": model.key, "filename": model.filename, "discipline": model.discipline.value}
            for model in involved
        ],
        **dict(check.get("details") or {}),
    }
    return {
        "source_type": IssueSource.GEOREF,
        "fingerprint": fingerprint("georef", check["code"], *sorted(model_ids)),
        "title": check["title"],
        "description": check["message"],
        "severity": int(check["severity"]),
        "status": IssueStatus.UNREVIEWED,
        "ifc_global_id": None,
        "ifc_class": None,
        "element_name": None,
        "related_global_id": None,
        "related_ifc_class": None,
        "related_element_name": None,
        "model_a_id": model_a.key if model_a is not None else None,
        "model_a_discipline": model_a.discipline if model_a is not None else None,
        "model_a_name": model_a.filename if model_a is not None else None,
        "model_b_id": model_b.key if model_b is not None else None,
        "model_b_discipline": model_b.discipline if model_b is not None else None,
        "model_b_name": model_b.filename if model_b is not None else None,
        "specification": "Georeferencing",
        "requirement": check["code"][:255],
        "location": None,
        "location_2": None,
        "distance": None,
        "clash_mode": None,
        "details": details,
    }


def run_georef_checks(
    models: Sequence[ModelGeoref],
    *,
    expected_epsg: str | None = None,
    tolerances: GeorefTolerances | None = None,
) -> GeorefCheckResult:
    """Evaluate per-model and cross-model georeferencing rules."""

    tolerance = tolerances or GeorefTolerances()
    normalized_expected = normalize_epsg(expected_epsg) if expected_epsg else None
    if expected_epsg and normalized_expected is None:
        raise ValueError(f"expected_epsg must look like 'EPSG:<code>', got {expected_epsg!r}")

    model_list = list(models)
    models_by_key = {model.key: model for model in model_list}
    checks: list[dict[str, Any]] = []
    per_model_checks: dict[str, list[dict[str, Any]]] = {}

    for model in model_list:
        model_findings = _model_checks(model, normalized_expected)
        per_model_checks[model.key] = model_findings
        checks.extend(model_findings)

    federation_findings, _ = _federation_checks(model_list, tolerance)
    checks.extend(federation_findings)
    pairwise = _pairwise_alignments(model_list, checks)

    levels = {check["level"] for check in checks}
    if "fail" in levels:
        status = GeorefStatus.FAIL
    elif "warn" in levels:
        status = GeorefStatus.WARN
    else:
        status = GeorefStatus.PASS

    issues = [
        _issue_from_check(check, models_by_key) for check in checks if check["level"] in ("warn", "fail")
    ]
    report = {
        "status": status.value,
        "expected_epsg": normalized_expected,
        "tolerances": {
            "origin_m": tolerance.origin_m,
            "scale": tolerance.scale,
            "grid_north_deg": tolerance.grid_north_deg,
        },
        "counts": {
            "warn": sum(1 for check in checks if check["level"] == "warn"),
            "fail": sum(1 for check in checks if check["level"] == "fail"),
            "total": len(checks),
        },
        "models": [model.to_report_dict(per_model_checks.get(model.key)) for model in model_list],
        "checks": [
            {
                "code": check["code"],
                "level": check["level"],
                "severity": check["severity"],
                "title": check["title"],
                "message": check["message"],
                "model_ids": check["model_ids"],
                "details": check["details"],
            }
            for check in checks
        ],
        "pairwise": pairwise,
    }
    return GeorefCheckResult(
        status=status,
        report=report,
        issues=issues,
        models=models_by_key,
    )


def check_georeferencing(
    inputs: Sequence[GeorefModelInput],
    *,
    expected_epsg: str | None = None,
    tolerances: GeorefTolerances | None = None,
) -> GeorefCheckResult:
    """Extract georeferencing for every input model and run all checks."""

    extracted = [
        extract_model_georef(
            item.ifc_path,
            key=item.key,
            filename=item.filename,
            discipline=item.discipline,
            bounds_local=item.bounds_local,
        )
        for item in inputs
    ]
    return run_georef_checks(extracted, expected_epsg=expected_epsg, tolerances=tolerances)


__all__ = [
    "DEFAULT_GRID_NORTH_TOLERANCE_DEG",
    "DEFAULT_ORIGIN_TOLERANCE_M",
    "DEFAULT_SCALE_TOLERANCE",
    "GeorefCheckResult",
    "GeorefModelInput",
    "GeorefTolerances",
    "ModelGeoref",
    "check_georeferencing",
    "extract_model_georef",
    "normalize_epsg",
    "run_georef_checks",
]
