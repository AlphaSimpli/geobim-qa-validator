"""Georeferencing extraction and federated CRS consistency tests."""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

import ifcopenshell
import ifcopenshell.api.georeference
import ifcopenshell.api.owner
import ifcopenshell.api.owner.settings
import ifcopenshell.api.project
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.unit
import pytest

from app.models.enums import Discipline, GeorefStatus, IssueSource
from app.schemas import Bounds
from app.services.georef_checker import (
    GeorefModelInput,
    GeorefTolerances,
    check_georeferencing,
    extract_model_georef,
    normalize_epsg,
    run_georef_checks,
)
from app.services.ifc_model import compute_geometry_scan

_BOUNDS_CACHE: dict[Path, Bounds] = {}


def _bounds(path: Path) -> Bounds:
    if path not in _BOUNDS_CACHE:
        bounds = compute_geometry_scan(path).model_bounds
        assert bounds is not None
        _BOUNDS_CACHE[path] = bounds
    return _BOUNDS_CACHE[path]


def _fixture_input(samples_dir: Path, filename: str, discipline: str) -> GeorefModelInput:
    path = samples_dir / filename
    return GeorefModelInput(
        key=Path(filename).stem,
        filename=filename,
        discipline=discipline,
        ifc_path=path,
        bounds_local=_bounds(path),
    )


def _federated_inputs(samples_dir: Path) -> list[GeorefModelInput]:
    return [
        _fixture_input(samples_dir, "federated_arch.ifc", "ARCH"),
        _fixture_input(samples_dir, "federated_str.ifc", "STR"),
        _fixture_input(samples_dir, "federated_mep.ifc", "MEP"),
    ]


def _mutate(
    samples_dir: Path,
    tmp_path: Path,
    source: str,
    name: str,
    mutate: Callable[[ifcopenshell.file], None],
) -> Path:
    ifc = ifcopenshell.open(str(samples_dir / source))
    mutate(ifc)
    path = tmp_path / name
    ifc.write(str(path))
    return path


def _codes(result_issues: list[dict]) -> list[str]:
    return [str(issue["requirement"]) for issue in result_issues]


def _write_ifc2x3_georeferenced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a minimal IFC2X3 model using the ePSet georeferencing fallback."""

    ifc = ifcopenshell.api.project.create_file(version="IFC2X3")
    person = ifcopenshell.api.owner.add_person(
        ifc, identification="tester", family_name="Tester", given_name="QA"
    )
    org = ifcopenshell.api.owner.add_organisation(ifc, identification="GEOBIM", name="GeoBIM QA")
    application = ifcopenshell.api.owner.add_application(
        ifc,
        application_developer=org,
        version="1.0",
        application_full_name="Georef checker test",
        application_identifier="georef-test",
    )
    monkeypatch.setattr(ifcopenshell.api.owner.settings, "get_user", lambda file: person)
    monkeypatch.setattr(ifcopenshell.api.owner.settings, "get_application", lambda file: application)

    ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject", name="Legacy Coordination Project")
    ifcopenshell.api.unit.assign_unit(ifc, length={"is_metric": True, "raw": "METERS"})
    ifcopenshell.api.georeference.add_georeferencing(ifc, name="EPSG:26918")
    for pset in ifc.by_type("IfcPropertySet"):
        if pset.Name == "ePSet_ProjectedCRS":
            ifcopenshell.api.pset.edit_pset(
                ifc,
                pset=pset,
                properties={
                    "Name": "EPSG:26918",
                    "GeodeticDatum": "NAD83",
                    "MapProjection": "UTM",
                    "MapZone": "18N",
                },
            )
        elif pset.Name == "ePSet_MapConversion":
            ifcopenshell.api.pset.edit_pset(
                ifc,
                pset=pset,
                properties={
                    "Eastings": 585000.0,
                    "Northings": 4510000.0,
                    "OrthogonalHeight": 10.0,
                    "XAxisAbscissa": 1.0,
                    "XAxisOrdinate": 0.0,
                    "Scale": 0.9996,
                },
            )
    path = tmp_path / "legacy_2x3.ifc"
    ifc.write(str(path))
    return path


# ---------------------------------------------------------------------------
# Normalisation and extraction
# ---------------------------------------------------------------------------


def test_normalize_epsg() -> None:
    assert normalize_epsg("epsg:26918") == "EPSG:26918"
    assert normalize_epsg(" 26918 ") == "EPSG:26918"
    assert normalize_epsg("EPSG:26918") == "EPSG:26918"
    assert normalize_epsg("EPSG:abc") is None
    assert normalize_epsg("UTM 18N") is None
    assert normalize_epsg("") is None
    assert normalize_epsg(None) is None


def test_valid_federated_fixtures_pass_georef_checks(samples_dir: Path) -> None:
    result = check_georeferencing(_federated_inputs(samples_dir), expected_epsg="epsg:26918")

    assert result.status == GeorefStatus.PASS
    assert result.issues == []
    assert result.report["status"] == "pass"
    assert result.report["expected_epsg"] == "EPSG:26918"
    assert result.report["counts"] == {"warn": 0, "fail": 0, "total": 0}
    assert len(result.report["models"]) == 3

    for filename, discipline in (
        ("federated_arch.ifc", Discipline.ARCH),
        ("federated_str.ifc", Discipline.STR),
        ("federated_mep.ifc", Discipline.MEP),
    ):
        model = result.models[Path(filename).stem]
        assert model.filename == filename
        assert model.discipline == discipline
        assert model.ifc_schema == "IFC4"
        assert model.length_unit == "METRE"
        assert model.length_unit_scale == pytest.approx(1.0)
        assert model.crs_valid is True
        assert model.normalized_crs == "EPSG:26918"
        assert model.map_conversion is not None
        assert model.map_conversion["Eastings"] == pytest.approx(585000.0)
        assert model.map_conversion["Northings"] == pytest.approx(4510000.0)
        assert model.map_conversion["OrthogonalHeight"] == pytest.approx(10.0)
        assert model.scale == pytest.approx(0.9996)
        assert model.map_conversion_missing == []
        assert model.grid_north_deg == pytest.approx(0.0, abs=1e-6)
        assert model.georeferenced is True
        assert model.site is not None
        assert model.site["latitude"] == pytest.approx(40.71277778, abs=1e-6)
        assert model.site["longitude"] == pytest.approx(-74.00611111, abs=1e-6)
        assert model.site["elevation"] == pytest.approx(10.0)
        assert model.bounds_local is not None and model.bounds_global is not None
        # Global bounds stay within a few metres of the shared UTM origin.
        assert model.bounds_global["min"][0] == pytest.approx(585000.0, abs=10.0)
        assert model.bounds_global["min"][1] == pytest.approx(4510000.0, abs=10.0)
        assert model.bounds_global["max"][2] > model.bounds_global["min"][2]


def test_lowercase_epsg_crs_name_is_accepted(samples_dir: Path, tmp_path: Path) -> None:
    def lower_name(ifc: ifcopenshell.file) -> None:
        ifc.by_type("IfcProjectedCRS")[0].Name = "epsg:26918"

    variant = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "lowercase_crs.ifc", lower_name)
    model = extract_model_georef(
        variant,
        key="arch",
        filename="lowercase_crs.ifc",
        discipline="ARCH",
        bounds_local=_bounds(samples_dir / "federated_arch.ifc"),
    )
    assert model.crs_valid is True
    assert model.normalized_crs == "EPSG:26918"
    assert model.georeferenced is True

    result = run_georef_checks([model], expected_epsg="EPSG:26918")
    assert result.status == GeorefStatus.PASS
    assert result.issues == []


def test_ifc2x3_epset_georeferencing_fallback(
    samples_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_ifc2x3_georeferenced(tmp_path, monkeypatch)
    model = extract_model_georef(
        path,
        key="legacy",
        filename="legacy_2x3.ifc",
        discipline="STR",
        bounds_local=_bounds(samples_dir / "federated_str.ifc"),
    )
    assert model.ifc_schema == "IFC2X3"
    assert model.crs is not None
    assert model.crs["Name"] == "EPSG:26918"
    assert model.crs_valid is True
    assert model.map_conversion is not None
    assert model.map_conversion["Eastings"] == pytest.approx(585000.0)
    assert model.map_conversion["Northings"] == pytest.approx(4510000.0)
    assert model.map_conversion["Scale"] == pytest.approx(0.9996)
    assert model.map_conversion_missing == []
    assert model.georeferenced is True
    assert model.bounds_global is not None


# ---------------------------------------------------------------------------
# Per-model checks
# ---------------------------------------------------------------------------


def test_missing_crs_and_missing_map_conversion_fail(samples_dir: Path, tmp_path: Path) -> None:
    def strip_all(ifc: ifcopenshell.file) -> None:
        for entity in list(ifc.by_type("IfcMapConversion")):
            ifc.remove(entity)
        for entity in list(ifc.by_type("IfcProjectedCRS")):
            ifc.remove(entity)

    no_crs = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "no_crs.ifc", strip_all)
    result = check_georeferencing(
        [GeorefModelInput("arch", "no_crs.ifc", "ARCH", no_crs, _bounds(no_crs))],
        expected_epsg="EPSG:26918",
    )
    assert result.status == GeorefStatus.FAIL
    assert set(_codes(result.issues)) == {"crs_missing", "map_conversion_missing"}
    assert all(issue["severity"] == 4 for issue in result.issues)
    assert all(issue["source_type"] == IssueSource.GEOREF for issue in result.issues)
    assert all(issue["model_a_name"] == "no_crs.ifc" for issue in result.issues)
    assert all(issue["model_b_name"] is None for issue in result.issues)
    model = result.models["arch"]
    assert model.georeferenced is False
    assert model.bounds_global is None

    def drop_map_conversion(ifc: ifcopenshell.file) -> None:
        for entity in list(ifc.by_type("IfcMapConversion")):
            ifc.remove(entity)

    no_conversion = _mutate(
        samples_dir, tmp_path, "federated_arch.ifc", "no_map_conversion.ifc", drop_map_conversion
    )
    result = check_georeferencing(
        [GeorefModelInput("arch", "no_map_conversion.ifc", "ARCH", no_conversion, _bounds(no_conversion))]
    )
    assert result.status == GeorefStatus.FAIL
    assert _codes(result.issues) == ["map_conversion_missing"]
    assert result.models["arch"].crs_valid is True
    assert result.models["arch"].georeferenced is False


def test_invalid_crs_name_fails(samples_dir: Path, tmp_path: Path) -> None:
    def invalid_name(ifc: ifcopenshell.file) -> None:
        ifc.by_type("IfcProjectedCRS")[0].Name = "UTM Zone 18N"

    variant = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "invalid_crs.ifc", invalid_name)
    result = check_georeferencing(
        [GeorefModelInput("arch", "invalid_crs.ifc", "ARCH", variant, _bounds(variant))]
    )
    assert result.status == GeorefStatus.FAIL
    assert _codes(result.issues) == ["crs_invalid"]
    issue = result.issues[0]
    assert issue["severity"] == 4
    assert issue["details"]["crs_name"] == "UTM Zone 18N"
    assert "EPSG:<digits>" in issue["description"]
    assert result.models["arch"].crs_valid is False
    assert result.models["arch"].georeferenced is False


def test_expected_epsg_mismatch_and_invalid_expected_value(samples_dir: Path) -> None:
    result = check_georeferencing(_federated_inputs(samples_dir), expected_epsg="EPSG:4326")
    assert result.status == GeorefStatus.FAIL
    assert _codes(result.issues) == ["expected_epsg_mismatch"] * 3
    assert {issue["model_a_name"] for issue in result.issues} == {
        "federated_arch.ifc",
        "federated_str.ifc",
        "federated_mep.ifc",
    }
    assert all(issue["severity"] == 4 for issue in result.issues)
    assert all(issue["details"]["expected_epsg"] == "EPSG:4326" for issue in result.issues)
    assert all(issue["details"]["crs"] == "EPSG:26918" for issue in result.issues)
    assert result.report["counts"]["fail"] == 3

    with pytest.raises(ValueError, match="EPSG:<code>"):
        run_georef_checks([], expected_epsg="not-an-epsg")


def test_incomplete_map_conversion_and_scale_checks(samples_dir: Path, tmp_path: Path) -> None:
    arch_bounds = _bounds(samples_dir / "federated_arch.ifc")

    def clear_scale(ifc: ifcopenshell.file) -> None:
        ifc.by_type("IfcMapConversion")[0].Scale = None

    incomplete = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "incomplete.ifc", clear_scale)
    result = check_georeferencing(
        [GeorefModelInput("arch", "incomplete.ifc", "ARCH", incomplete, arch_bounds)]
    )
    assert result.status == GeorefStatus.FAIL
    assert _codes(result.issues) == ["map_conversion_incomplete"]
    issue = result.issues[0]
    assert issue["severity"] == 4
    assert issue["details"]["missing"] == ["Scale"]
    assert result.models["arch"].map_conversion_missing == ["Scale"]
    assert result.models["arch"].georeferenced is False

    def set_scale(value: float) -> Callable[[ifcopenshell.file], None]:
        def mutate(ifc: ifcopenshell.file) -> None:
            ifc.by_type("IfcMapConversion")[0].Scale = value

        return mutate

    zero_scale = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "zero_scale.ifc", set_scale(0.0))
    result = check_georeferencing(
        [GeorefModelInput("arch", "zero_scale.ifc", "ARCH", zero_scale, arch_bounds)]
    )
    assert result.status == GeorefStatus.FAIL
    assert _codes(result.issues) == ["map_conversion_scale_invalid"]
    assert result.issues[0]["severity"] == 4
    assert result.issues[0]["details"]["scale"] == 0.0
    assert result.models["arch"].georeferenced is False

    unusual_scale = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "unusual_scale.ifc", set_scale(2.0))
    result = check_georeferencing(
        [GeorefModelInput("arch", "unusual_scale.ifc", "ARCH", unusual_scale, arch_bounds)]
    )
    assert result.status == GeorefStatus.WARN
    assert _codes(result.issues) == ["map_conversion_scale_unusual"]
    assert result.issues[0]["severity"] == 3
    assert result.report["counts"] == {"warn": 1, "fail": 0, "total": 1}
    assert result.models["arch"].georeferenced is True


def test_map_unit_vs_project_unit_mismatch_warns(samples_dir: Path, tmp_path: Path) -> None:
    def switch_map_unit(ifc: ifcopenshell.file) -> None:
        crs = ifc.by_type("IfcProjectedCRS")[0]
        crs.MapUnit = ifc.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE")

    variant = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "map_unit_mm.ifc", switch_map_unit)
    result = check_georeferencing(
        [
            GeorefModelInput(
                "arch",
                "map_unit_mm.ifc",
                "ARCH",
                variant,
                _bounds(samples_dir / "federated_arch.ifc"),
            )
        ]
    )
    assert result.status == GeorefStatus.WARN
    assert _codes(result.issues) == ["map_unit_mismatch"]
    issue = result.issues[0]
    assert issue["severity"] == 3
    assert issue["details"]["map_unit"] == "MILLIMETRE"
    assert issue["details"]["project_unit"] == "METRE"
    model = result.models["arch"]
    assert model.length_unit == "METRE"
    assert model.map_unit == "MILLIMETRE"


# ---------------------------------------------------------------------------
# Federation checks
# ---------------------------------------------------------------------------


def test_crs_mismatch_and_zero_overlap_with_misaligned_fixture(samples_dir: Path) -> None:
    inputs = [
        *_federated_inputs(samples_dir),
        _fixture_input(samples_dir, "federated_mep_misaligned.ifc", "MEP"),
    ]
    result = check_georeferencing(inputs, expected_epsg="EPSG:26918")

    assert result.status == GeorefStatus.FAIL
    codes = _codes(result.issues)
    assert codes.count("zero_bbox_overlap") == 3
    assert codes.count("crs_mismatch") == 1
    assert codes.count("expected_epsg_mismatch") == 1
    # Fail fast: drift comparisons are skipped once global boxes do not overlap.
    assert not ({"origin_drift", "scale_drift", "grid_north_drift"} & set(codes))

    overlap_issues = [issue for issue in result.issues if issue["requirement"] == "zero_bbox_overlap"]
    assert all(issue["severity"] == 5 for issue in overlap_issues)
    assert all(issue["source_type"] == IssueSource.GEOREF for issue in overlap_issues)
    assert all(issue["details"]["xy_overlap_area_m2"] == 0.0 for issue in overlap_issues)
    assert all(issue["details"]["overlap_volume_m3"] == 0.0 for issue in overlap_issues)
    pairs = {frozenset((issue["model_a_name"], issue["model_b_name"])) for issue in overlap_issues}
    assert pairs == {
        frozenset(("federated_arch.ifc", "federated_mep_misaligned.ifc")),
        frozenset(("federated_str.ifc", "federated_mep_misaligned.ifc")),
        frozenset(("federated_mep.ifc", "federated_mep_misaligned.ifc")),
    }
    assert all(issue["model_a_id"] and issue["model_b_id"] for issue in overlap_issues)

    crs_issue = next(issue for issue in result.issues if issue["requirement"] == "crs_mismatch")
    assert crs_issue["severity"] == 4
    assert crs_issue["details"]["crs"]["federated_mep_misaligned.ifc"] == "EPSG:3857"
    assert crs_issue["details"]["crs"]["federated_arch.ifc"] == "EPSG:26918"

    misaligned = result.models["federated_mep_misaligned"]
    assert misaligned.normalized_crs == "EPSG:3857"
    assert misaligned.map_conversion is not None
    assert misaligned.map_conversion["Eastings"] == pytest.approx(685000.0)
    assert misaligned.map_conversion["Northings"] == pytest.approx(4610000.0)
    assert misaligned.bounds_global is not None
    assert misaligned.bounds_global["min"][0] > 684000.0

    # Even without expected_epsg the CRS mismatch and zero-overlap fail-fast remain.
    without_expected = check_georeferencing(inputs)
    assert without_expected.status == GeorefStatus.FAIL
    codes_without = _codes(without_expected.issues)
    assert "expected_epsg_mismatch" not in codes_without
    assert codes_without.count("zero_bbox_overlap") == 3
    assert codes_without.count("crs_mismatch") == 1


def test_schema_mismatch_across_federated_models(
    samples_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_path = _write_ifc2x3_georeferenced(tmp_path, monkeypatch)
    inputs = [
        _fixture_input(samples_dir, "federated_arch.ifc", "ARCH"),
        GeorefModelInput(
            key="legacy",
            filename="legacy_2x3.ifc",
            discipline="STR",
            ifc_path=legacy_path,
            bounds_local=_bounds(samples_dir / "federated_str.ifc"),
        ),
    ]
    result = check_georeferencing(inputs, expected_epsg="EPSG:26918")
    assert result.status == GeorefStatus.WARN
    assert _codes(result.issues) == ["schema_mismatch"]
    issue = result.issues[0]
    assert issue["severity"] == 3
    assert issue["details"]["schemas"] == {
        "federated_arch.ifc": "IFC4",
        "legacy_2x3.ifc": "IFC2X3",
    }
    assert result.models["legacy"].ifc_schema == "IFC2X3"


def test_length_unit_mismatch_across_federated_models(samples_dir: Path, tmp_path: Path) -> None:
    def to_millimetres(ifc: ifcopenshell.file) -> None:
        ifcopenshell.api.unit.assign_unit(ifc, length={"is_metric": True, "raw": "MILLIMETERS"})

    mm_path = _mutate(samples_dir, tmp_path, "federated_str.ifc", "str_mm.ifc", to_millimetres)
    inputs = [
        _fixture_input(samples_dir, "federated_arch.ifc", "ARCH"),
        GeorefModelInput(
            key="str_mm",
            filename="str_mm.ifc",
            discipline="STR",
            ifc_path=mm_path,
            bounds_local=_bounds(samples_dir / "federated_str.ifc"),
        ),
    ]
    result = check_georeferencing(inputs, expected_epsg="EPSG:26918")
    assert result.status == GeorefStatus.WARN
    codes = set(_codes(result.issues))
    assert "length_unit_mismatch" in codes
    # Project unit changed to millimetres while the CRS MapUnit stays metres.
    assert "map_unit_mismatch" in codes
    assert not ({"origin_drift", "scale_drift", "grid_north_drift", "zero_bbox_overlap"} & codes)

    unit_issue = next(issue for issue in result.issues if issue["requirement"] == "length_unit_mismatch")
    assert unit_issue["severity"] == 3
    assert unit_issue["details"]["units"] == {
        "federated_arch.ifc": "METRE",
        "str_mm.ifc": "MILLIMETRE",
    }
    model = result.models["str_mm"]
    assert model.length_unit == "MILLIMETRE"
    assert model.length_unit_scale == pytest.approx(0.001)
    assert model.georeferenced is True


def test_origin_scale_and_grid_north_drift(samples_dir: Path, tmp_path: Path) -> None:
    arch_path = samples_dir / "federated_arch.ifc"
    arch_bounds = _bounds(arch_path)

    def shift_origin(ifc: ifcopenshell.file) -> None:
        conversion = ifc.by_type("IfcMapConversion")[0]
        conversion.Eastings = float(conversion.Eastings) + 0.5

    def change_scale(ifc: ifcopenshell.file) -> None:
        ifc.by_type("IfcMapConversion")[0].Scale = 0.998

    def rotate_grid_north(ifc: ifcopenshell.file) -> None:
        conversion = ifc.by_type("IfcMapConversion")[0]
        angle = math.radians(2.0)
        conversion.XAxisAbscissa = math.cos(angle)
        conversion.XAxisOrdinate = math.sin(angle)

    shifted = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "origin_shift.ifc", shift_origin)
    rescaled = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "scale_shift.ifc", change_scale)
    rotated = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "grid_north.ifc", rotate_grid_north)

    inputs = [
        GeorefModelInput("arch", "federated_arch.ifc", "ARCH", arch_path, arch_bounds),
        GeorefModelInput("origin", "origin_shift.ifc", "ARCH", shifted, arch_bounds),
        GeorefModelInput("scale", "scale_shift.ifc", "ARCH", rescaled, arch_bounds),
        GeorefModelInput("north", "grid_north.ifc", "ARCH", rotated, arch_bounds),
    ]
    result = check_georeferencing(inputs, expected_epsg="EPSG:26918")
    assert result.status == GeorefStatus.FAIL
    codes = _codes(result.issues)
    assert set(codes) == {"origin_drift", "scale_drift", "grid_north_drift"}
    assert "zero_bbox_overlap" not in codes

    origin_issue = next(issue for issue in result.issues if issue["requirement"] == "origin_drift")
    assert origin_issue["severity"] == 4
    assert origin_issue["details"]["horizontal_m"] == pytest.approx(0.5)
    assert origin_issue["details"]["delta_eastings_m"] == pytest.approx(0.5)
    assert origin_issue["details"]["tolerance_m"] == pytest.approx(0.05)
    assert origin_issue["model_a_name"] == "federated_arch.ifc"
    assert origin_issue["model_b_name"] == "origin_shift.ifc"

    scale_issue = next(issue for issue in result.issues if issue["requirement"] == "scale_drift")
    assert scale_issue["severity"] == 4
    assert scale_issue["details"]["reference_scale"] == pytest.approx(0.9996)
    assert scale_issue["details"]["model_scale"] == pytest.approx(0.998)
    assert scale_issue["details"]["relative_delta"] > 0.001

    north_issue = next(issue for issue in result.issues if issue["requirement"] == "grid_north_drift")
    assert north_issue["severity"] == 4
    assert north_issue["details"]["delta_deg"] == pytest.approx(2.0)
    assert north_issue["details"]["tolerance_deg"] == pytest.approx(0.05)

    # Drift tolerances are configurable; widening them clears every finding.
    relaxed = check_georeferencing(
        inputs,
        expected_epsg="EPSG:26918",
        tolerances=GeorefTolerances(origin_m=1.0, scale=0.01, grid_north_deg=5.0),
    )
    assert relaxed.status == GeorefStatus.PASS
    assert relaxed.issues == []
    assert relaxed.report["tolerances"] == {
        "origin_m": 1.0,
        "scale": 0.01,
        "grid_north_deg": 5.0,
    }


def test_vertical_origin_drift_is_detected(samples_dir: Path, tmp_path: Path) -> None:
    def raise_height(ifc: ifcopenshell.file) -> None:
        conversion = ifc.by_type("IfcMapConversion")[0]
        conversion.OrthogonalHeight = float(conversion.OrthogonalHeight) + 0.25

    raised = _mutate(samples_dir, tmp_path, "federated_arch.ifc", "height_shift.ifc", raise_height)
    arch_path = samples_dir / "federated_arch.ifc"
    arch_bounds = _bounds(arch_path)
    result = check_georeferencing(
        [
            GeorefModelInput("arch", "federated_arch.ifc", "ARCH", arch_path, arch_bounds),
            GeorefModelInput("raised", "height_shift.ifc", "ARCH", raised, arch_bounds),
        ]
    )
    assert result.status == GeorefStatus.FAIL
    assert _codes(result.issues) == ["origin_drift"]
    issue = result.issues[0]
    assert issue["details"]["horizontal_m"] == pytest.approx(0.0)
    assert issue["details"]["vertical_m"] == pytest.approx(0.25)
    assert issue["details"]["delta_height_m"] == pytest.approx(0.25)


def test_federated_model_without_crs_is_flagged(samples_dir: Path, tmp_path: Path) -> None:
    def strip_all(ifc: ifcopenshell.file) -> None:
        for entity in list(ifc.by_type("IfcMapConversion")):
            ifc.remove(entity)
        for entity in list(ifc.by_type("IfcProjectedCRS")):
            ifc.remove(entity)

    stripped = _mutate(samples_dir, tmp_path, "federated_str.ifc", "str_no_crs.ifc", strip_all)
    inputs = [
        _fixture_input(samples_dir, "federated_arch.ifc", "ARCH"),
        GeorefModelInput(
            "str",
            "str_no_crs.ifc",
            "STR",
            stripped,
            _bounds(samples_dir / "federated_str.ifc"),
        ),
    ]
    result = check_georeferencing(inputs, expected_epsg="EPSG:26918")
    assert result.status == GeorefStatus.FAIL
    codes = _codes(result.issues)
    assert "crs_missing" in codes
    assert "crs_unreferenced_member" in codes
    assert "map_conversion_missing" in codes
    member_issue = next(issue for issue in result.issues if issue["requirement"] == "crs_unreferenced_member")
    assert member_issue["severity"] == 4
    assert member_issue["model_a_name"] == "str_no_crs.ifc"
    # A model without global bounds is excluded from pairwise overlap checks.
    assert "zero_bbox_overlap" not in codes
    assert "origin_drift" not in codes
