"""Service-level tests against the bundled IFC sample fixtures."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import ifcopenshell
import pytest
from bcf.v3.bcfxml import BcfXml

from app.models.enums import ClashMode, Discipline, IssueSource, IssueStatus, SourceMode
from app.services.bcf_exporter import build_bcf_archive
from app.services.clash_defaults import default_clash_set_definitions
from app.services.clash_engine import (
    ClashModel,
    ClashRule,
    build_clash_set_dict,
    rule_from_config,
    run_clash_detection,
)
from app.services.gltf_converter import (
    _align_mesh_names_with_nodes,
    convert_ifc_to_glb,
    glb_mesh_names,
    glb_node_names,
    parse_glb_json,
)
from app.services.ifc_model import inspect_model, list_model_elements
from app.services.qa_ids import run_ids_ruleset, validate_ids_file
from app.services.scoring import BCF_PRIORITY_BY_SEVERITY


def _rules(ids: list[str] | None = None) -> list[ClashRule]:
    fields = ClashRule.__dataclass_fields__
    rules: list[ClashRule] = []
    for index, definition in enumerate(default_clash_set_definitions()):
        rule_id = ids[index] if ids and index < len(ids) else str(uuid.uuid4())
        rules.append(ClashRule(id=rule_id, **{k: v for k, v in definition.items() if k in fields}))
    return rules


# ---------------------------------------------------------------------------
# Fixtures & IFC introspection
# ---------------------------------------------------------------------------


def test_demo_fixture_structure(samples_dir: Path) -> None:
    ifc = ifcopenshell.open(str(samples_dir / "geobim_demo_building.ifc"))
    elements = list_model_elements(ifc)
    assert len(elements) == 13
    assert all(getattr(e, "GlobalId", None) for e in elements)
    inspection = inspect_model(ifc)
    assert inspection.ifc_schema == "IFC4"
    assert inspection.ifc_classes == {
        "IfcBeam": 3,
        "IfcDuctSegment": 2,
        "IfcFooting": 1,
        "IfcPipeSegment": 3,
        "IfcWall": 4,
    }
    tags = {info.tag for info in inspection.elements}
    assert {"W-001", "B-001", "P-003", "D-001", "F-001"} <= tags


# ---------------------------------------------------------------------------
# IDS
# ---------------------------------------------------------------------------


def test_ids_on_demo_model(samples_dir: Path) -> None:
    result = run_ids_ruleset(samples_dir / "geobim_demo_building.ifc", samples_dir / "default_rules.ids")
    summary = result.summary
    # Element-level conformance: 12 applicable element checks, 4 failing elements.
    assert summary.total_checks == 12
    assert summary.failed_checks == 4
    assert summary.passed_checks == 8
    assert summary.accuracy_pct == 66.67
    assert summary.specs_total == 4
    assert summary.specs_passed == 0

    # Requirement-level failures: 5 issues.
    assert len(result.issues) == 5
    assert len({issue["fingerprint"] for issue in result.issues}) == 5
    by_title = {issue["title"]: issue for issue in result.issues}

    fire = by_title["Property Pset_WallCommon.FireRating — W-003 East Partition"]
    assert fire["severity"] == 4
    assert fire["source_type"] == IssueSource.IDS
    assert fire["status"] == IssueStatus.UNREVIEWED
    assert fire["ifc_class"] == "IfcWall"
    assert fire["ifc_global_id"] == "3jgu0FJizIRBUmAx1NL5Ml"
    assert fire["specification"] == "Walls — Fire & Material Compliance"
    assert "FireRating" in fire["requirement"]

    materials = [issue for issue in result.issues if issue["title"].startswith("Material ")]
    assert {issue["element_name"] for issue in materials} == {
        "B-002 Secondary Beam West",
        "D-002 Return Air Duct",
    }
    assert all(issue["severity"] == 3 for issue in materials)
    # Restriction dicts are rendered readably, not as Python reprs.
    assert all("{'pattern'" not in issue["requirement"] for issue in result.issues)
    assert any("steel|concrete|timber" in issue["requirement"] for issue in materials)

    pipe = by_title["Property Pset_PipeSegmentCommon.NominalDiameter — P-002 Drainage Pipe"]
    assert pipe["severity"] == 3

    # ifctester JSON report: requirement/entity level checks = 38, 33 pass.
    assert result.report["total_checks"] == 38
    assert result.report["total_checks_pass"] == 33
    assert len(result.report["specifications"]) == 4
    assert result.report["filepath"] == "geobim_demo_building.ifc"
    assert result.report_text.startswith("{")


def test_ids_on_compliant_model_passes(samples_dir: Path) -> None:
    result = run_ids_ruleset(samples_dir / "geobim_compliant_building.ifc", samples_dir / "default_rules.ids")
    assert result.summary.total_checks == 12
    assert result.summary.failed_checks == 0
    assert result.summary.passed_checks == 12
    assert result.summary.accuracy_pct == 100.0
    assert result.summary.specs_passed == 4
    assert result.issues == []


def test_validate_ids_file_rejects_garbage(tmp_path: Path) -> None:
    bad = tmp_path / "bad.ids"
    bad.write_text("<not-ids/>", encoding="utf-8")
    with pytest.raises(ValueError):
        validate_ids_file(bad)
    good = tmp_path / "ok.ids"
    good.write_text("<ids:ids xmlns:ids='http://standards.buildingsmart.org/IDS'/>", encoding="utf-8")
    with pytest.raises(ValueError):
        validate_ids_file(good)


# ---------------------------------------------------------------------------
# Clash detection
# ---------------------------------------------------------------------------


def test_clash_detection_dedupes_and_scores(samples_dir: Path) -> None:
    ifc_path = samples_dir / "geobim_demo_building.ifc"
    rules = _rules()
    result = run_clash_detection(ifc_path, rules)
    summary = result.summary
    assert summary.raw_clashes == 5
    assert summary.unique_clashes == 3
    assert [(s.raw_clashes, s.kept_clashes) for s in summary.sets] == [(2, 2), (3, 3), (0, 0)]
    assert all(s.error is None for s in summary.sets)

    assert [issue["severity"] for issue in result.issues] == [5, 5, 4]
    assert len({issue["fingerprint"] for issue in result.issues}) == 3

    hard_pairs = {
        frozenset((issue["element_name"], issue["related_element_name"])): issue for issue in result.issues
    }
    beam_pipe = hard_pairs[frozenset({"B-001 Roof Main Beam", "P-001 Domestic Cold Water Supply"})]
    assert beam_pipe["clash_mode"] == "collision"
    assert beam_pipe["severity"] == 5
    assert beam_pipe["ifc_class"] == "IfcBeam" and beam_pipe["related_ifc_class"] == "IfcPipeSegment"
    assert len(beam_pipe["details"]["clash_sets"]) == 2
    assert {s["mode"] for s in beam_pipe["details"]["clash_sets"]} == {"collision", "clearance"}
    assert beam_pipe["location"] is not None and beam_pipe["location_2"] is not None
    assert beam_pipe["distance"] == 0.0

    duct = hard_pairs[frozenset({"B-001 Roof Main Beam", "D-001 Supply Air Duct"})]
    assert duct["clash_mode"] == "clearance"
    assert duct["severity"] == 4
    assert duct["distance"] == pytest.approx(0.03)
    assert "30 mm < 100 mm" in duct["title"]
    assert duct["details"]["required_clearance"] == 0.1
    assert duct["details"]["ratio"] == pytest.approx(0.3)


def test_clash_fingerprint_is_order_independent(samples_dir: Path) -> None:
    ifc_path = samples_dir / "geobim_demo_building.ifc"
    fields = ClashRule.__dataclass_fields__
    collision = default_clash_set_definitions()[0]
    base = {k: v for k, v in collision.items() if k in fields}
    forward = ClashRule(id="set-a", **base)
    swapped = ClashRule(
        id="set-b",
        **{**base, "selector_a": base["selector_b"], "selector_b": base["selector_a"]},
    )
    first = run_clash_detection(ifc_path, [forward])
    second = run_clash_detection(ifc_path, [swapped])
    assert {i["fingerprint"] for i in first.issues} == {i["fingerprint"] for i in second.issues}


def test_failing_clash_selector_is_isolated(samples_dir: Path) -> None:
    ifc_path = samples_dir / "geobim_demo_building.ifc"
    broken = ClashRule(
        id="broken",
        name="Broken selector",
        mode=ClashMode.COLLISION,
        selector_a="IfcWall",
        selector_b="IfcThisClassDoesNotExist",
        allow_touching=False,
    )
    healthy = ClashRule(
        id="healthy",
        name="Walls vs Pipes",
        mode=ClashMode.COLLISION,
        selector_a="IfcFooting",
        selector_b="IfcPipeSegment",
        source_mode_a=SourceMode.INCLUDE,
        source_mode_b=SourceMode.INCLUDE,
        allow_touching=False,
    )
    result = run_clash_detection(ifc_path, [broken, healthy])
    assert result.summary.unique_clashes == 1
    assert result.issues[0]["severity"] == 5
    statuses = {s.id: s for s in result.summary.sets}
    assert statuses["broken"].error is not None
    assert statuses["healthy"].error is None


def test_rule_from_config_roundtrip() -> None:
    definition = default_clash_set_definitions()[1]
    config = SimpleNamespace(id=uuid.uuid4(), **definition)
    rule = rule_from_config(config)
    assert rule.mode is ClashMode.CLEARANCE
    assert rule.clearance == 0.1
    assert rule.source_mode_a is SourceMode.INCLUDE
    assert rule.id == str(config.id)


def test_no_rules_returns_empty_result(samples_dir: Path) -> None:
    result = run_clash_detection(samples_dir / "geobim_demo_building.ifc", [])
    assert result.issues == []
    assert result.summary.unique_clashes == 0


# ---------------------------------------------------------------------------
# GLB conversion
# ---------------------------------------------------------------------------


def test_python_fallback_glb_uses_global_ids(samples_dir: Path, tmp_path: Path) -> None:
    ifc_path = samples_dir / "geobim_demo_building.ifc"
    ifc = ifcopenshell.open(str(ifc_path))
    expected = {e.GlobalId for e in list_model_elements(ifc)}
    out = tmp_path / "model.glb"
    result = convert_ifc_to_glb(ifc_path, out, binary="/nonexistent/IfcConvert", allow_fallback=True)
    assert result.converter == "ifcopenshell-python"
    assert result.node_count == 13
    assert result.size_bytes == out.stat().st_size
    gltf = parse_glb_json(out)
    assert set(glb_node_names(gltf)) == expected
    assert set(glb_mesh_names(gltf)) == expected
    assert len(gltf["meshes"]) == 13
    assert gltf["buffers"][0]["byteLength"] % 4 == 0
    # Positions are Y-up: IFC z (0..3) becomes glTF y, IFC y (0..5.2) becomes negative z.
    positions = [a for a in gltf["accessors"] if a["type"] == "VEC3" and "min" in a]
    assert positions
    assert max(a["max"][1] for a in positions) == pytest.approx(3.0, abs=1e-3)
    assert min(a["min"][2] for a in positions) == pytest.approx(-5.2, abs=1e-3)


def test_glb_conversion_requires_a_converter(samples_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="GLB conversion failed"):
        convert_ifc_to_glb(
            samples_dir / "geobim_demo_building.ifc",
            tmp_path / "x.glb",
            binary="/nonexistent/IfcConvert",
            allow_fallback=False,
        )


@pytest.mark.ifcconvert
def test_ifcconvert_binary_produces_guid_named_glb(samples_dir: Path, tmp_path: Path) -> None:
    import os
    import shutil

    binary = os.environ.get("IFCCONVERT_BIN") or shutil.which("IfcConvert")
    if not binary or not Path(binary).exists():
        pytest.skip("IfcConvert binary not available")
    ifc_path = samples_dir / "geobim_demo_building.ifc"
    out = tmp_path / "model-ifcconvert.glb"
    result = convert_ifc_to_glb(ifc_path, out, binary=binary, allow_fallback=False)
    assert result.converter == "IfcConvert"
    assert result.node_count == 13
    gltf = parse_glb_json(out)
    names = glb_node_names(gltf)
    assert len(names) == 13
    assert all(len(name) == 22 for name in names)
    # Mesh names are aligned with node GlobalIds so ArcGIS MeshComponent.name
    # identifies the element for bidirectional highlighting.
    assert set(glb_mesh_names(gltf)) == set(names)
    assert not gltf["meshes"][0]["name"].isdigit()


def test_align_mesh_names_rewrites_numeric_mesh_names(tmp_path: Path) -> None:
    import json
    import struct

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": "0aaaaaaaaaaaaaaaaaaaaa", "mesh": 0},
            {"name": "0bbbbbbbbbbbbbbbbbbbbb", "mesh": 1},
        ],
        "meshes": [
            {"name": "10", "primitives": []},
            {"name": "20", "primitives": []},
        ],
    }
    json_chunk = json.dumps(gltf).encode("utf-8")
    json_chunk += b" " * ((4 - len(json_chunk) % 4) % 4)
    binary = b"\x00\x00\x00\x00"
    total = 12 + 8 + len(json_chunk) + 8 + len(binary)
    path = tmp_path / "raw.glb"
    path.write_bytes(
        struct.pack("<4sII", b"glTF", 2, total)
        + struct.pack("<II", len(json_chunk), 0x4E4F534A)
        + json_chunk
        + struct.pack("<II", len(binary), 0x004E4942)
        + binary
    )
    _align_mesh_names_with_nodes(path)
    patched = parse_glb_json(path)
    assert glb_mesh_names(patched) == [
        "0aaaaaaaaaaaaaaaaaaaaa",
        "0bbbbbbbbbbbbbbbbbbbbb",
    ]
    # Padding and total length stay valid for strict glTF loaders.
    assert len(path.read_bytes()) % 4 == 0
    assert struct.unpack_from("<I", path.read_bytes(), 8)[0] == len(path.read_bytes())


# ---------------------------------------------------------------------------
# BCF export
# ---------------------------------------------------------------------------


def test_bcf_archive_contains_topics_comments_and_viewpoints(tmp_path: Path) -> None:
    clash_issue = SimpleNamespace(
        id=uuid.uuid4(),
        source_type=IssueSource.CLASH,
        title="Hard clash: B-001 ↔ P-001",
        description="Beam and pipe interpenetrate.",
        severity=5,
        status=IssueStatus.IN_REVIEW,
        specification="MEP vs Structure — Hard Clash",
        requirement="hard clash · 2 clash set(s)",
        assignee="coord@example.com",
        location={"x": 4.95, "y": 2.65, "z": 2.85},
        ifc_global_id="3gDVQITk9PwgAaQzlu6CWq",
        related_global_id="28k5KOwTjSYPwO9W6gh4J$",
        review_history=[
            {
                "at": "2026-01-15T10:00:00+00:00",
                "author": "qa@geobim-validator.dev",
                "action": "status_change+note",
                "from_status": "unreviewed",
                "to_status": "in_review",
                "note": "Please reroute the pipe.",
            }
        ],
    )
    ids_issue = SimpleNamespace(
        id=uuid.uuid4(),
        source_type=IssueSource.IDS,
        title="Property Pset_WallCommon.FireRating — W-003",
        description="Missing fire rating.",
        severity=4,
        status=IssueStatus.UNREVIEWED,
        specification="Walls — Fire & Material Compliance",
        requirement="Property: Pset_WallCommon.FireRating",
        assignee=None,
        location={"x": 5.94, "y": 2.5, "z": 1.5},
        ifc_global_id="3jgu0FJizIRBUmAx1NL5Ml",
        related_global_id=None,
        review_history=[],
    )
    archive = build_bcf_archive([clash_issue, ids_issue], project_name="Unit Test Audit")
    path = tmp_path / "export.bcfzip"
    path.write_bytes(archive)

    reloaded = BcfXml.load(path)
    assert reloaded is not None
    topics = {handler.topic.title: handler for handler in reloaded.topics.values()}
    assert set(topics) == {clash_issue.title, ids_issue.title}

    clash_topic = topics[clash_issue.title]
    assert clash_topic.topic.priority == BCF_PRIORITY_BY_SEVERITY[5] == "Critical"
    assert clash_topic.topic.assigned_to == "coord@example.com"
    assert clash_topic.topic.topic_status == "In Review"
    assert len(clash_topic.topic.viewpoints.view_point) == 1
    comments = clash_topic.topic.comments.comment
    assert len(comments) == 1
    assert "Please reroute the pipe." in comments[0].comment
    assert comments[0].author == "qa@geobim-validator.dev"

    ids_topic = topics[ids_issue.title]
    assert ids_topic.topic.priority == "Major"
    assert ids_topic.topic.topic_status == "Unreviewed"
    assert len(ids_topic.topic.viewpoints.view_point) == 1
    assert ids_topic.topic.comments is None


# ---------------------------------------------------------------------------
# Federated multi-model clash detection
# ---------------------------------------------------------------------------


def test_build_clash_set_dict_spans_multiple_models(samples_dir: Path) -> None:
    rule = next(item for item in _rules() if item.mode is ClashMode.COLLISION and "Architecture" in item.name)
    arch = samples_dir / "federated_arch.ifc"
    mep = samples_dir / "federated_mep.ifc"
    clash_set = build_clash_set_dict(rule, [arch, mep])

    assert clash_set["name"] == rule.name
    assert clash_set["mode"] == "collision"
    assert [source["file"] for source in clash_set["a"]] == [str(arch), str(mep)]
    assert [source["file"] for source in clash_set["b"]] == [str(arch), str(mep)]
    assert all(source["mode"] == "i" for source in clash_set["a"] + clash_set["b"])
    assert all(source["selector"] == rule.selector_a for source in clash_set["a"])
    assert all(source["selector"] == rule.selector_b for source in clash_set["b"])

    # Single-path calls remain backward compatible.
    single = build_clash_set_dict(rule, arch)
    assert [source["file"] for source in single["a"]] == [str(arch)]
    assert [source["file"] for source in single["b"]] == [str(arch)]


def test_multi_model_clash_detection_tags_model_provenance(samples_dir: Path) -> None:
    models = [
        ClashModel(
            ifc_path=samples_dir / "federated_str.ifc",
            model_id="model-str",
            filename="federated_str.ifc",
            discipline=Discipline.STR,
        ),
        ClashModel(
            ifc_path=samples_dir / "federated_mep.ifc",
            model_id="model-mep",
            filename="federated_mep.ifc",
            discipline="MEP",
        ),
    ]
    result = run_clash_detection(models, _rules())

    assert result.summary.unique_clashes == 3
    assert len(result.issues) == 3
    assert len({issue["fingerprint"] for issue in result.issues}) == 3
    assert {issue["clash_mode"] for issue in result.issues} == {"collision", "clearance"}
    assert [issue["severity"] for issue in result.issues] == sorted(
        (issue["severity"] for issue in result.issues), reverse=True
    )

    for issue in result.issues:
        assert issue["source_type"] == IssueSource.CLASH
        assert issue["model_a_id"] == "model-str"
        assert issue["model_b_id"] == "model-mep"
        assert issue["model_a_discipline"] == Discipline.STR
        assert issue["model_b_discipline"] == Discipline.MEP
        assert issue["model_a_name"] == "federated_str.ifc"
        assert issue["model_b_name"] == "federated_mep.ifc"
        assert issue["details"]["a"]["model_id"] == "model-str"
        assert issue["details"]["a"]["discipline"] == "STR"
        assert issue["details"]["b"]["model_id"] == "model-mep"
        assert issue["details"]["b"]["discipline"] == "MEP"
        assert issue["ifc_class"] in {"IfcBeam", "IfcFooting"}
        assert issue["related_ifc_class"] in {"IfcPipeSegment", "IfcDuctSegment"}

    hard = [issue for issue in result.issues if issue["clash_mode"] == "collision"]
    clearance = [issue for issue in result.issues if issue["clash_mode"] == "clearance"]
    assert len(hard) == 2 and all(issue["severity"] == 5 for issue in hard)
    assert all(issue["related_ifc_class"] == "IfcPipeSegment" for issue in hard)
    assert len(clearance) == 1 and clearance[0]["severity"] == 4
    assert clearance[0]["related_ifc_class"] == "IfcDuctSegment"
    assert clearance[0]["details"]["required_clearance"] == pytest.approx(0.1)
