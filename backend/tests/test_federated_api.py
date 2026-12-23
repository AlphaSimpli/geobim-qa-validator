"""Federated multi-file audit tests (API + pipeline + storage + persistence)."""

from __future__ import annotations

import io
import json
import tempfile
import uuid
import zipfile
from pathlib import Path

import ifcopenshell
import pytest
from bcf.v3.bcfxml import BcfXml
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.storage import get_storage
from app.models.audit import AuditModel, AuditRun, Issue
from app.models.enums import AuditStatus, GeorefStatus
from app.services.gltf_converter import glb_node_names, parse_glb_json
from app.services.ifc_model import list_model_elements
from tests.conftest import run_demo
from tests.test_api import CUSTOM_IDS


def _federated_upload(
    client: TestClient,
    samples_dir: Path,
    filenames: list[str],
    *,
    disciplines: str | None = None,
    discipline: str | None = None,
    expected_epsg: str | None = None,
    shared_ids: tuple[str, bytes] | None = None,
    per_model_ids: list[tuple[str, bytes]] | None = None,
    extra_data: dict[str, str] | None = None,
    extra_files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
):
    files: list[tuple[str, tuple[str, bytes, str]]] = [
        (
            "file",
            (filenames[0], (samples_dir / filenames[0]).read_bytes(), "application/octet-stream"),
        )
    ]
    for filename in filenames[1:]:
        files.append(
            (
                "files",
                (filename, (samples_dir / filename).read_bytes(), "application/octet-stream"),
            )
        )
    if shared_ids is not None:
        files.append(("ids_file", (shared_ids[0], shared_ids[1], "application/xml")))
    if per_model_ids is not None:
        for ids_filename, ids_bytes in per_model_ids:
            files.append(("ids_files", (ids_filename, ids_bytes, "application/xml")))
    if extra_files:
        files.extend(extra_files)

    data: dict[str, str] = {}
    if disciplines is not None:
        data["disciplines"] = disciplines
    if discipline is not None:
        data["discipline"] = discipline
    if expected_epsg is not None:
        data["expected_epsg"] = expected_epsg
    if extra_data:
        data.update(extra_data)
    return client.post("/api/v1/audits", files=files, data=data)


def _glb_node_names(glb_bytes: bytes) -> set[str]:
    with tempfile.NamedTemporaryFile(suffix=".glb") as handle:
        handle.write(glb_bytes)
        handle.flush()
        return set(glb_node_names(parse_glb_json(Path(handle.name))))


def _element_global_ids(samples_dir: Path, filename: str) -> set[str]:
    ifc = ifcopenshell.open(str(samples_dir / filename))
    return {element.GlobalId for element in list_model_elements(ifc)}


def _guid_by_tag(samples_dir: Path, filename: str, tag: str) -> str:
    ifc = ifcopenshell.open(str(samples_dir / filename))
    for element in list_model_elements(ifc):
        if getattr(element, "Tag", None) == tag:
            return str(element.GlobalId)
    raise AssertionError(f"Tag {tag} not found in {filename}")


def _bcf_topic_titles(archive: bytes) -> set[str]:
    with tempfile.NamedTemporaryFile(suffix=".bcfzip") as handle:
        handle.write(archive)
        handle.flush()
        reloaded = BcfXml.load(Path(handle.name))
    assert reloaded is not None
    return {handler.topic.title for handler in reloaded.topics.values()}


def _bcf_topics(archive: bytes) -> list:
    with tempfile.NamedTemporaryFile(suffix=".bcfzip") as handle:
        handle.write(archive)
        handle.flush()
        reloaded = BcfXml.load(Path(handle.name))
    assert reloaded is not None
    return [handler.topic for handler in reloaded.topics.values()]


def test_federated_audit_cross_discipline_clashes_and_georef(client: TestClient, samples_dir: Path) -> None:
    response = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc", "federated_mep.ifc"],
        disciplines="ARCH,STR,MEP",
        expected_epsg="epsg:26918",
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    assert audit["status"] == "succeeded" and audit["error_message"] is None
    assert audit["name"] == "Federated Audit — 3 models"
    assert audit["original_filename"] == "federated_arch.ifc"
    assert audit["ids_source"] == "default"
    assert audit["ids_filename"] is None
    assert audit["total_elements"] == 13
    assert audit["total_checks"] == 12
    assert audit["passed_checks"] == 10
    assert audit["failed_checks"] == 2
    assert audit["accuracy_pct"] == 83.33
    assert audit["specs_total"] == 12
    assert audit["specs_passed"] == 2
    assert audit["georef_status"] == "pass"
    assert audit["expected_epsg"] == "EPSG:26918"

    # --- per-model rows + rollups -----------------------------------------
    models = {model["filename"]: model for model in audit["models"]}
    assert set(models) == {"federated_arch.ifc", "federated_str.ifc", "federated_mep.ifc"}

    arch = models["federated_arch.ifc"]
    assert arch["discipline"] == "ARCH"
    assert arch["ifc_schema"] == "IFC4"
    assert arch["length_unit"] == "METRE"
    assert arch["element_count"] == 4
    assert arch["accuracy_pct"] == 100.0
    assert arch["ids_summary"] == {
        "title": "GeoBIM QA Validator — Core Model Rules",
        "specs_total": 4,
        "specs_passed": 1,
        "total_checks": 4,
        "passed_checks": 4,
        "failed_checks": 0,
        "accuracy_pct": 100.0,
    }
    assert arch["glb_node_count"] == 4 and arch["glb_size_bytes"] > 0
    assert arch["bounds_local"] is not None and arch["bounds_global"] is not None
    assert arch["geolocation"]["normalized_crs"] == "EPSG:26918"
    assert arch["geolocation"]["georeferenced"] is True
    assert arch["geolocation"]["site"]["latitude"] == pytest.approx(40.71277778, abs=1e-6)
    assert arch["ids_filename"] is None

    structural = models["federated_str.ifc"]
    assert structural["discipline"] == "STR"
    assert structural["element_count"] == 4
    assert structural["accuracy_pct"] == 100.0
    assert structural["ids_summary"]["total_checks"] == 3
    assert structural["ids_summary"]["passed_checks"] == 3
    assert structural["ids_summary"]["specs_passed"] == 1
    assert structural["glb_node_count"] == 4

    mep = models["federated_mep.ifc"]
    assert mep["discipline"] == "MEP"
    assert mep["element_count"] == 5
    assert mep["accuracy_pct"] == 60.0
    assert mep["ids_summary"]["total_checks"] == 5
    assert mep["ids_summary"]["passed_checks"] == 3
    assert mep["ids_summary"]["failed_checks"] == 2
    assert mep["ids_summary"]["specs_passed"] == 0
    assert mep["glb_node_count"] == 5

    summary = audit["summary"]
    assert summary["ifc_schema"] == "IFC4"
    assert summary["ifc_classes"] == {
        "IfcBeam": 3,
        "IfcDuctSegment": 2,
        "IfcFooting": 1,
        "IfcPipeSegment": 3,
        "IfcWall": 4,
    }
    assert len(summary["elements"]) == 13
    assert summary["ids"]["title"] == "Federated IDS — 3 models"
    assert summary["ids"]["total_checks"] == 12
    assert summary["ids"]["accuracy_pct"] == 83.33
    assert summary["clash"]["unique_clashes"] == 3
    assert len(summary["clash"]["sets"]) == 3
    assert len(summary["models"]) == 3
    assert {m["filename"] for m in summary["models"]} == set(models)

    # --- georef report -----------------------------------------------------
    report = audit["georef_report"]
    assert report["status"] == "pass"
    assert report["expected_epsg"] == "EPSG:26918"
    assert report["counts"] == {"warn": 0, "fail": 0, "total": 0}
    assert len(report["models"]) == 3
    assert all(model["georeferenced"] is True for model in report["models"])

    # --- stats -------------------------------------------------------------
    stats = audit["stats"]
    assert stats["total_issues"] == 6
    assert stats["ids_issues"] == 3
    assert stats["clash_issues"] == 3
    assert stats["georef_issues"] == 0
    assert stats["critical_clashes"] == 3
    assert stats["by_source"] == {"ids": 3, "clash": 3}
    assert stats["by_severity"] == {"1": 0, "2": 0, "3": 3, "4": 1, "5": 2}

    # --- clash provenance + cross-discipline pairs -------------------------
    clash_issues = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=clash").json()["items"]
    assert len(clash_issues) == 3
    assert all(item["model_a_name"] != item["model_b_name"] for item in clash_issues)
    assert all(item["location"] is not None for item in clash_issues)
    mep_filtered = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=clash&discipline=MEP").json()
    assert mep_filtered["total"] == 3
    assert all(
        item["model_a_discipline"] == "MEP" or item["model_b_discipline"] == "MEP"
        for item in mep_filtered["items"]
    )
    assert client.get(f"/api/v1/audits/{audit_id}/issues?discipline=INVALID").status_code == 422

    beam_guid = _guid_by_tag(samples_dir, "federated_str.ifc", "S-B-001")
    water_guid = _guid_by_tag(samples_dir, "federated_mep.ifc", "M-P-001")
    footing_guid = _guid_by_tag(samples_dir, "federated_str.ifc", "S-F-001")
    storm_guid = _guid_by_tag(samples_dir, "federated_mep.ifc", "M-P-003")
    duct_guid = _guid_by_tag(samples_dir, "federated_mep.ifc", "M-D-001")

    hard_clashes = [item for item in clash_issues if item["clash_mode"] == "collision"]
    assert len(hard_clashes) == 2
    assert all(item["severity"] == 5 for item in hard_clashes)
    hard_pairs = {frozenset((item["ifc_global_id"], item["related_global_id"])) for item in hard_clashes}
    assert hard_pairs == {
        frozenset((beam_guid, water_guid)),
        frozenset((footing_guid, storm_guid)),
    }
    for item in hard_clashes:
        assert item["model_a_name"] == "federated_str.ifc"
        assert item["model_b_name"] == "federated_mep.ifc"
        assert item["model_a_discipline"] == "STR"
        assert item["model_b_discipline"] == "MEP"
        assert item["model_a_id"] == structural["id"]
        assert item["model_b_id"] == mep["id"]
        assert item["ifc_class"] in {"IfcBeam", "IfcFooting"}
        assert item["related_ifc_class"] in {"IfcPipeSegment"}
        assert item["element_name"].startswith(("S-B-001", "S-F-001"))
        assert item["related_element_name"].startswith(("M-P-001", "M-P-003"))

    clearance = next(item for item in clash_issues if item["clash_mode"] == "clearance")
    assert clearance["severity"] == 4
    assert clearance["ifc_global_id"] == beam_guid
    assert clearance["related_global_id"] == duct_guid
    assert clearance["distance"] == pytest.approx(0.03, abs=0.005)
    assert clearance["details"]["required_clearance"] == pytest.approx(0.1)
    assert clearance["model_a_name"] == "federated_str.ifc"
    assert clearance["model_b_name"] == "federated_mep.ifc"

    # --- IDS provenance ----------------------------------------------------
    ids_issues = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=ids").json()["items"]
    assert len(ids_issues) == 3
    assert {item["model_a_name"] for item in ids_issues} == {"federated_mep.ifc"}
    assert {item["model_a_discipline"] for item in ids_issues} == {"MEP"}
    assert all(item["model_a_id"] == mep["id"] for item in ids_issues)
    assert all(item["model_b_id"] is None and item["model_b_name"] is None for item in ids_issues)
    assert all(item["location"] is not None for item in ids_issues)
    titles = [item["title"] for item in ids_issues]
    assert sum("M-D-002 Return Air Duct" in title for title in titles) == 2
    assert sum("M-P-002 Drainage Pipe" in title for title in titles) == 1

    georef_issues = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=georef").json()
    assert georef_issues["total"] == 0 and georef_issues["items"] == []

    # --- per-model storage artifacts + GLB scene ---------------------------
    storage = get_storage()
    for model in audit["models"]:
        model_id = model["id"]
        assert storage.exists(f"audits/{audit_id}/models/{model_id}/source.ifc")
        assert storage.exists(f"audits/{audit_id}/models/{model_id}/model.glb")
        assert storage.exists(f"audits/{audit_id}/models/{model_id}/ids_report.json")
        per_model_report = json.loads(
            storage.get_bytes(f"audits/{audit_id}/models/{model_id}/ids_report.json")
        )
        assert per_model_report["filepath"] == model["filename"]
        assert per_model_report["filename"] == model["filename"]
    assert storage.exists(f"audits/{audit_id}/ids_report.json")
    assert not storage.exists(f"audits/{audit_id}/source.ifc")
    assert not storage.exists(f"audits/{audit_id}/model.glb")

    scene = client.get(f"/api/v1/audits/{audit_id}/scene")
    assert scene.status_code == 200
    assert scene.content[:4] == b"glTF"
    scene_names = _glb_node_names(scene.content)
    # The legacy scene endpoint streams the first model's GLB; every model's
    # own GLB is stored separately with GUID-named nodes.
    assert scene_names == _element_global_ids(samples_dir, "federated_arch.ifc")
    for model in audit["models"]:
        glb_bytes = storage.get_bytes(f"audits/{audit_id}/models/{model['id']}/model.glb")
        node_names = _glb_node_names(glb_bytes)
        assert node_names == _element_global_ids(samples_dir, model["filename"])
        assert len(node_names) == model["glb_node_count"] == model["element_count"]
    assert {element["global_id"] for element in audit["summary"]["elements"]} == set().union(
        *(_element_global_ids(samples_dir, name) for name in models)
    )

    # --- combined IDS report export ---------------------------------------
    ids_report = client.get(f"/api/v1/audits/{audit_id}/exports/ids-report")
    assert ids_report.status_code == 200
    body = ids_report.json()
    assert body["audit_id"] == audit_id
    assert body["summary"]["total_checks"] == 12
    assert body["summary"]["accuracy_pct"] == 83.33
    assert len(body["models"]) == 3
    by_filename = {entry["filename"]: entry for entry in body["models"]}
    assert by_filename["federated_arch.ifc"]["discipline"] == "ARCH"
    assert by_filename["federated_arch.ifc"]["report"]["filepath"] == "federated_arch.ifc"
    assert by_filename["federated_arch.ifc"]["report"]["total_checks"] == 16
    assert by_filename["federated_mep.ifc"]["report"]["total_checks"] == 13
    assert by_filename["federated_str.ifc"]["report"]["total_checks"] == 9

    # --- BCF export (including provenance-driven topics) -------------------
    bcf = client.get(f"/api/v1/audits/{audit_id}/exports/bcf")
    assert bcf.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bcf.content)) as archive:
        markups = [name for name in archive.namelist() if name.endswith("markup.bcf")]
        assert len(markups) == 6
    assert _bcf_topic_titles(bcf.content) == {item["title"] for item in clash_issues + ids_issues}

    # --- database persistence ---------------------------------------------
    audit_uuid = uuid.UUID(audit_id)
    with SessionLocal() as db:
        rows = db.scalars(
            select(AuditModel).where(AuditModel.audit_id == audit_uuid).order_by(AuditModel.filename)
        ).all()
        assert [row.filename for row in rows] == [
            "federated_arch.ifc",
            "federated_mep.ifc",
            "federated_str.ifc",
        ]
        assert [row.discipline.value for row in rows] == ["ARCH", "MEP", "STR"]
        for row in rows:
            assert row.ifc_schema == "IFC4"
            assert row.length_unit == "METRE"
            assert row.s3_key_ifc == f"audits/{audit_id}/models/{row.id}/source.ifc"
            assert row.s3_key_glb == f"audits/{audit_id}/models/{row.id}/model.glb"
            assert row.ids_summary is not None
            assert row.accuracy_pct is not None
            assert row.glb_node_count == row.element_count
            assert row.glb_size_bytes > 0
            assert row.bounds_local is not None and row.bounds_global is not None
            assert row.geolocation is not None
            assert row.geolocation["normalized_crs"] == "EPSG:26918"
        db_audit = db.get(AuditRun, audit_uuid)
        assert db_audit is not None
        assert db_audit.georef_status == GeorefStatus.PASS
        assert db_audit.expected_epsg == "EPSG:26918"
        assert db_audit.georef_report is not None
        assert len(db_audit.models) == 3
        issue_rows = db.scalars(select(Issue).where(Issue.audit_run_id == audit_uuid)).all()
        assert len(issue_rows) == 6
        assert all(row.model_a_id is not None for row in issue_rows)
        clash_rows = [row for row in issue_rows if row.source_type.value == "clash"]
        assert all(row.model_b_id is not None for row in clash_rows)


def test_federated_misaligned_georef_fails_without_aborting_glb(
    client: TestClient, samples_dir: Path
) -> None:
    response = _federated_upload(
        client,
        samples_dir,
        [
            "federated_arch.ifc",
            "federated_str.ifc",
            "federated_mep.ifc",
            "federated_mep_misaligned.ifc",
        ],
        disciplines="ARCH,STR,MEP,MEP",
        expected_epsg="EPSG:26918",
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    # Georef failure must never abort the audit or GLB conversion.
    assert audit["status"] == "succeeded" and audit["error_message"] is None
    assert audit["georef_status"] == "fail"
    assert audit["expected_epsg"] == "EPSG:26918"
    assert audit["total_elements"] == 15
    assert len(audit["models"]) == 4

    models = {model["filename"]: model for model in audit["models"]}
    misaligned = models["federated_mep_misaligned.ifc"]
    assert misaligned["discipline"] == "MEP"
    assert misaligned["element_count"] == 2
    assert misaligned["accuracy_pct"] == 100.0
    assert misaligned["glb_node_count"] == 2 and misaligned["glb_size_bytes"] > 0
    assert misaligned["geolocation"]["normalized_crs"] == "EPSG:3857"
    assert misaligned["geolocation"]["georeferenced"] is True
    assert misaligned["bounds_global"]["min"][0] > 684000.0
    assert misaligned["bounds_global"]["min"][1] > 4609000.0
    assert models["federated_arch.ifc"]["geolocation"]["normalized_crs"] == "EPSG:26918"

    report = audit["georef_report"]
    assert report["status"] == "fail"
    assert report["expected_epsg"] == "EPSG:26918"
    assert report["counts"]["fail"] == 5
    assert report["counts"]["warn"] == 0
    assert len(report["models"]) == 4

    stats = audit["stats"]
    assert stats["georef_issues"] == 5
    assert stats["by_source"] == {"ids": 3, "clash": 5, "georef": 5}
    assert stats["total_issues"] == 13
    assert stats["by_severity"]["5"] == 6  # 3 zero-overlap + 3 hard clashes

    model_ids = {model["id"] for model in audit["models"]}
    georef = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=georef").json()
    assert georef["total"] == 5
    items = georef["items"]
    assert all(item["source_type"] == "georef" for item in items)
    codes = [item["requirement"] for item in items]
    assert codes.count("zero_bbox_overlap") == 3
    assert codes.count("crs_mismatch") == 1
    assert codes.count("expected_epsg_mismatch") == 1

    overlap_issues = [item for item in items if item["requirement"] == "zero_bbox_overlap"]
    assert all(item["severity"] == 5 for item in overlap_issues)
    assert all(item["details"]["xy_overlap_area_m2"] == 0.0 for item in overlap_issues)
    assert all(item["model_a_id"] in model_ids and item["model_b_id"] in model_ids for item in overlap_issues)
    assert all(item["model_a_name"] and item["model_b_name"] for item in overlap_issues)
    assert any(item["model_a_name"] == "federated_mep_misaligned.ifc" for item in overlap_issues)
    assert {item["model_a_discipline"] for item in overlap_issues} <= {"ARCH", "STR", "MEP"}

    crs_issue = next(item for item in items if item["requirement"] == "crs_mismatch")
    assert crs_issue["severity"] == 4
    assert crs_issue["details"]["crs"]["federated_mep_misaligned.ifc"] == "EPSG:3857"

    epsg_issue = next(item for item in items if item["requirement"] == "expected_epsg_mismatch")
    assert epsg_issue["severity"] == 4
    assert epsg_issue["model_a_name"] == "federated_mep_misaligned.ifc"
    assert epsg_issue["model_b_id"] is None
    assert epsg_issue["details"]["expected_epsg"] == "EPSG:26918"

    # Every model still produced a valid GLB artifact.
    storage = get_storage()
    for model in audit["models"]:
        glb_bytes = storage.get_bytes(f"audits/{audit_id}/models/{model['id']}/model.glb")
        assert _glb_node_names(glb_bytes) == _element_global_ids(samples_dir, model["filename"])
    misaligned_glb = storage.get_bytes(f"audits/{audit_id}/models/{misaligned['id']}/model.glb")
    assert _glb_node_names(misaligned_glb) == _element_global_ids(samples_dir, "federated_mep_misaligned.ifc")
    scene = client.get(f"/api/v1/audits/{audit_id}/scene")
    assert scene.status_code == 200
    assert _glb_node_names(scene.content) == _element_global_ids(samples_dir, "federated_arch.ifc")

    # BCF export includes the georef findings with a dedicated topic type.
    bcf = client.get(f"/api/v1/audits/{audit_id}/exports/bcf")
    assert bcf.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bcf.content)) as archive:
        markups = [name for name in archive.namelist() if name.endswith("markup.bcf")]
        assert len(markups) == 13
        extensions = archive.read("extensions.xml").decode("utf-8")
        assert "<TopicType>Georeferencing</TopicType>" in extensions
        georef_markups = [
            archive.read(name).decode("utf-8")
            for name in markups
            if "zero bounding-box overlap" in archive.read(name).decode("utf-8")
        ]
        assert len(georef_markups) == 3
        assert any("Model A: federated_arch.ifc · discipline ARCH" in text for text in georef_markups)
        assert any(
            "Model A: federated_mep_misaligned.ifc · discipline MEP" in text
            and "Model B: federated_str.ifc · discipline STR" in text
            for text in georef_markups
        )
        assert all("Model B:" in text for text in georef_markups)

    # GLB conversion of the misaligned model did not stop the IDS report either.
    ids_report = client.get(f"/api/v1/audits/{audit_id}/exports/ids-report")
    assert ids_report.status_code == 200
    assert len(ids_report.json()["models"]) == 4


def test_federated_per_model_ids_rollup(client: TestClient, samples_dir: Path) -> None:
    default_ids = (samples_dir / "default_rules.ids").read_bytes()
    response = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_mep.ifc"],
        disciplines="ARCH,MEP",
        expected_epsg="EPSG:26918",
        per_model_ids=[
            ("arch_acoustic.ids", CUSTOM_IDS.encode("utf-8")),
            ("default_rules.ids", default_ids),
        ],
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    assert audit["status"] == "succeeded"
    assert audit["ids_source"] == "uploaded"
    assert audit["ids_filename"] == "arch_acoustic.ids, default_rules.ids"
    assert audit["georef_status"] == "pass"
    assert audit["total_elements"] == 9
    assert audit["total_checks"] == 9
    assert audit["passed_checks"] == 3
    assert audit["failed_checks"] == 6
    assert audit["accuracy_pct"] == 33.33
    assert audit["specs_total"] == 5
    assert audit["specs_passed"] == 0

    models = {model["filename"]: model for model in audit["models"]}
    arch = models["federated_arch.ifc"]
    assert arch["ids_filename"] == "arch_acoustic.ids"
    assert arch["accuracy_pct"] == 0.0
    assert arch["ids_summary"] == {
        "title": "Custom Wall Acoustic Rule",
        "specs_total": 1,
        "specs_passed": 0,
        "total_checks": 4,
        "passed_checks": 0,
        "failed_checks": 4,
        "accuracy_pct": 0.0,
    }
    mep = models["federated_mep.ifc"]
    assert mep["ids_filename"] == "default_rules.ids"
    assert mep["accuracy_pct"] == 60.0
    assert mep["ids_summary"]["total_checks"] == 5
    assert mep["ids_summary"]["failed_checks"] == 2
    assert mep["ids_summary"]["title"] == "GeoBIM QA Validator — Core Model Rules"

    summary = audit["summary"]
    assert summary["ids"]["title"] == "Federated IDS — 2 models"
    assert summary["ids"]["total_checks"] == 9
    assert summary["ids"]["passed_checks"] == 3
    assert summary["ids"]["failed_checks"] == 6
    assert summary["ids"]["accuracy_pct"] == 33.33

    ids_issues = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=ids").json()
    assert ids_issues["total"] == 7
    assert len({item["fingerprint"] for item in ids_issues["items"]}) == 7
    arch_issues = [item for item in ids_issues["items"] if item["model_a_name"] == "federated_arch.ifc"]
    mep_issues = [item for item in ids_issues["items"] if item["model_a_name"] == "federated_mep.ifc"]
    assert len(arch_issues) == 4 and len(mep_issues) == 3
    assert all(item["model_a_discipline"] == "ARCH" for item in arch_issues)
    assert all("AcousticRating" in item["title"] for item in arch_issues)
    assert all(item["model_a_id"] == arch["id"] for item in arch_issues)
    assert all(item["model_a_discipline"] == "MEP" for item in mep_issues)
    assert all(item["model_a_id"] == mep["id"] for item in mep_issues)

    storage = get_storage()
    assert storage.get_bytes(f"audits/{audit_id}/models/{arch['id']}/rules.ids") == CUSTOM_IDS.encode("utf-8")
    assert storage.get_bytes(f"audits/{audit_id}/models/{mep['id']}/rules.ids") == default_ids
    assert not storage.exists(f"audits/{audit_id}/rules.ids")
    arch_report = json.loads(storage.get_bytes(f"audits/{audit_id}/models/{arch['id']}/ids_report.json"))
    assert arch_report["filepath"] == "federated_arch.ifc"
    assert arch_report["title"] == "Custom Wall Acoustic Rule"
    mep_report = json.loads(storage.get_bytes(f"audits/{audit_id}/models/{mep['id']}/ids_report.json"))
    assert mep_report["filepath"] == "federated_mep.ifc"
    assert mep_report["total_checks"] == 13

    combined = client.get(f"/api/v1/audits/{audit_id}/exports/ids-report").json()
    assert combined["audit_id"] == audit_id
    assert combined["summary"]["total_checks"] == 9
    combined_models = {entry["filename"]: entry for entry in combined["models"]}
    assert combined_models["federated_arch.ifc"]["ids_filename"] == "arch_acoustic.ids"
    assert combined_models["federated_arch.ifc"]["report"]["title"] == "Custom Wall Acoustic Rule"
    assert combined_models["federated_mep.ifc"]["ids_filename"] == "default_rules.ids"


def test_federated_shared_ids_and_singular_discipline(client: TestClient, samples_dir: Path) -> None:
    response = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_mep.ifc"],
        discipline="MEP",
        shared_ids=("shared_walls.ids", CUSTOM_IDS.encode("utf-8")),
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    assert audit["status"] == "succeeded"
    assert audit["ids_source"] == "uploaded"
    assert audit["ids_filename"] == "shared_walls.ids"
    assert audit["georef_status"] == "pass"
    assert audit["total_checks"] == 4
    assert audit["passed_checks"] == 0
    assert audit["failed_checks"] == 4
    assert audit["accuracy_pct"] == 0.0

    models = {model["filename"]: model for model in audit["models"]}
    assert {model["discipline"] for model in audit["models"]} == {"MEP"}
    assert models["federated_arch.ifc"]["ids_filename"] == "shared_walls.ids"
    assert models["federated_arch.ifc"]["ids_summary"]["failed_checks"] == 4
    assert models["federated_mep.ifc"]["ids_filename"] == "shared_walls.ids"
    assert models["federated_mep.ifc"]["ids_summary"]["total_checks"] == 0
    assert models["federated_mep.ifc"]["accuracy_pct"] is None
    assert models["federated_mep.ifc"]["ids_summary"]["accuracy_pct"] is None

    storage = get_storage()
    assert storage.get_bytes(f"audits/{audit_id}/rules.ids") == CUSTOM_IDS.encode("utf-8")
    assert not storage.exists(f"audits/{audit_id}/models/{models['federated_arch.ifc']['id']}/rules.ids")
    assert audit["stats"]["by_source"] == {"ids": 4, "clash": 0}


def test_federated_upload_validation_errors(client: TestClient, samples_dir: Path) -> None:
    def post_count() -> int:
        return client.get("/api/v1/audits").json()["total"]

    # Discipline count must align with the number of IFC files.
    count_mismatch = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc", "federated_mep.ifc"],
        disciplines="ARCH,STR",
    )
    assert count_mismatch.status_code == 422
    assert "Expected 3 discipline value(s)" in count_mismatch.json()["detail"]

    invalid_discipline = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc"],
        disciplines="ARCH,FOO",
    )
    assert invalid_discipline.status_code == 422
    assert "Invalid discipline 'FOO'" in invalid_discipline.json()["detail"]

    bad_epsg = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc"],
        disciplines="ARCH,STR",
        expected_epsg="UTM 18N",
    )
    assert bad_epsg.status_code == 422
    assert "expected_epsg must look like" in bad_epsg.json()["detail"]

    ids_mismatch = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc"],
        disciplines="ARCH,STR",
        per_model_ids=[("only_one.ids", CUSTOM_IDS.encode("utf-8"))],
    )
    assert ids_mismatch.status_code == 422
    assert "Expected 2 per-model IDS file(s)" in ids_mismatch.json()["detail"]

    bad_extra = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc"],
        extra_files=[("files", ("notes.txt", b"not an ifc", "text/plain"))],
    )
    assert bad_extra.status_code == 400
    assert "Only .ifc files are accepted" in bad_extra.json()["detail"]

    bad_extra_ids = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc"],
        disciplines="ARCH,STR",
        per_model_ids=[("ok.ids", CUSTOM_IDS.encode("utf-8")), ("bad.ids", b"<bad")],
    )
    assert bad_extra_ids.status_code == 400
    assert "Invalid IDS file" in bad_extra_ids.json()["detail"]

    assert post_count() == 0


def test_federated_delete_removes_all_artifacts(client: TestClient, samples_dir: Path) -> None:
    default_ids = (samples_dir / "default_rules.ids").read_bytes()
    response = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_mep.ifc"],
        disciplines="ARCH,MEP",
        expected_epsg="EPSG:26918",
        per_model_ids=[
            ("arch_acoustic.ids", CUSTOM_IDS.encode("utf-8")),
            ("default_rules.ids", default_ids),
        ],
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]
    storage = get_storage()

    keys = [f"audits/{audit_id}/ids_report.json"]
    for model in audit["models"]:
        model_id = model["id"]
        keys.extend(
            [
                f"audits/{audit_id}/models/{model_id}/source.ifc",
                f"audits/{audit_id}/models/{model_id}/model.glb",
                f"audits/{audit_id}/models/{model_id}/rules.ids",
                f"audits/{audit_id}/models/{model_id}/ids_report.json",
            ]
        )
    assert all(storage.exists(key) for key in keys)

    deleted = client.delete(f"/api/v1/audits/{audit_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/audits/{audit_id}").status_code == 404
    assert client.get("/api/v1/audits").json()["total"] == 0
    assert not any(storage.exists(key) for key in keys)
    assert client.delete(f"/api/v1/audits/{audit_id}").status_code == 404

    audit_uuid = uuid.UUID(audit_id)
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AuditModel)) == 0
        assert db.scalar(select(func.count()).select_from(Issue)) == 0
        assert db.get(AuditRun, audit_uuid) is None


def test_single_model_georeferenced_upload_keeps_legacy_behaviour(
    client: TestClient, samples_dir: Path
) -> None:
    ifc_bytes = (samples_dir / "federated_arch.ifc").read_bytes()
    response = client.post(
        "/api/v1/audits",
        files={"file": ("federated_arch.ifc", ifc_bytes, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    assert audit["status"] == "succeeded"
    assert audit["georef_status"] is None
    assert audit["georef_report"] is None
    assert audit["expected_epsg"] is None
    assert audit["ids_source"] == "default"
    assert audit["accuracy_pct"] == 100.0
    assert audit["total_checks"] == 4
    assert audit["specs_passed"] == 1
    assert audit["stats"]["by_source"] == {"ids": 0, "clash": 0}
    assert "georef" not in audit["stats"]["by_source"]

    assert len(audit["models"]) == 1
    model = audit["models"][0]
    assert model["filename"] == "federated_arch.ifc"
    assert model["discipline"] == "OTHER"
    assert model["element_count"] == 4
    assert model["geolocation"]["normalized_crs"] == "EPSG:26918"
    assert model["geolocation"]["georeferenced"] is True
    assert model["bounds_global"] is not None
    assert model["glb_node_count"] == 4

    storage = get_storage()
    assert storage.exists(f"audits/{audit_id}/source.ifc")
    assert storage.exists(f"audits/{audit_id}/model.glb")
    assert storage.exists(f"audits/{audit_id}/ids_report.json")
    assert not storage.exists(f"audits/{audit_id}/models/{model['id']}/source.ifc")

    scene = client.get(f"/api/v1/audits/{audit_id}/scene")
    assert scene.status_code == 200
    assert _glb_node_names(scene.content) == _element_global_ids(samples_dir, "federated_arch.ifc")

    report = client.get(f"/api/v1/audits/{audit_id}/exports/ids-report")
    assert report.status_code == 200
    body = report.json()
    assert body["filepath"] == "federated_arch.ifc"
    assert body["total_checks"] == 16
    assert "audit_id" not in body  # raw ifctester report, not the federated wrapper

    # A single-model upload never runs federation georef checks (legacy contract).
    with_expected = client.post(
        "/api/v1/audits",
        files={"file": ("federated_arch.ifc", ifc_bytes, "application/octet-stream")},
        data={"expected_epsg": "EPSG:26918"},
    )
    assert with_expected.status_code == 201, with_expected.text
    single = with_expected.json()
    assert single["status"] == "succeeded"
    assert single["georef_status"] is None
    assert single["georef_report"] is None
    assert single["expected_epsg"] == "EPSG:26918"
    assert single["stats"]["georef_issues"] == 0

    # Demo run keeps the legacy issue mix and still records one AuditModel row.
    demo = run_demo(client)
    assert demo["georef_status"] is None
    assert demo["georef_summary"] is None
    assert len(demo["models"]) == 1
    demo_model = demo["models"][0]
    assert demo_model["filename"] == "geobim_demo_building.ifc"
    assert demo_model["element_count"] == 13
    assert demo_model["geolocation"]["georeferenced"] is False
    assert demo["stats"]["by_source"] == {"ids": 5, "clash": 3}


# ---------------------------------------------------------------------------
# Phase 2B — JSON model metadata, demo-federated, per-model scene, georef API
# ---------------------------------------------------------------------------


def test_models_json_metadata_aligns_disciplines_and_per_model_ids(
    client: TestClient, samples_dir: Path
) -> None:
    default_ids = (samples_dir / "default_rules.ids").read_bytes()
    metadata = [
        {"filename": "federated_mep.ifc", "discipline": "MEP", "ids_filename": "mep_rules.ids"},
        {"filename": "federated_arch.ifc", "discipline": "ARCH", "ids_filename": "arch_rules.ids"},
    ]
    response = client.post(
        "/api/v1/audits",
        files=[
            (
                "files",
                (
                    "federated_arch.ifc",
                    (samples_dir / "federated_arch.ifc").read_bytes(),
                    "application/octet-stream",
                ),
            ),
            (
                "files",
                (
                    "federated_mep.ifc",
                    (samples_dir / "federated_mep.ifc").read_bytes(),
                    "application/octet-stream",
                ),
            ),
            ("ids_files", ("arch_rules.ids", CUSTOM_IDS.encode("utf-8"), "application/xml")),
            ("ids_files", ("mep_rules.ids", default_ids, "application/xml")),
        ],
        data={"models": json.dumps(metadata), "expected_epsg": "EPSG:26918"},
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    assert audit["status"] == "succeeded" and audit["error_message"] is None
    assert audit["ids_source"] == "uploaded"
    assert audit["ids_filename"] == "arch_rules.ids, mep_rules.ids"
    assert audit["total_checks"] == 9
    assert audit["passed_checks"] == 3
    assert audit["failed_checks"] == 6
    assert audit["accuracy_pct"] == 33.33
    assert audit["specs_total"] == 5 and audit["specs_passed"] == 0
    assert audit["georef_status"] == "pass"
    assert audit["georef_summary"]["status"] == "pass"
    assert audit["georef_summary"]["expected_epsg"] == "EPSG:26918"

    models = {model["filename"]: model for model in audit["models"]}
    arch = models["federated_arch.ifc"]
    assert arch["discipline"] == "ARCH"
    assert arch["ids_filename"] == "arch_rules.ids"
    assert arch["accuracy_pct"] == 0.0
    assert arch["ids_summary"]["title"] == "Custom Wall Acoustic Rule"
    assert arch["ids_summary"]["total_checks"] == 4
    assert arch["ids_summary"]["failed_checks"] == 4
    mep = models["federated_mep.ifc"]
    assert mep["discipline"] == "MEP"
    assert mep["ids_filename"] == "mep_rules.ids"
    assert mep["accuracy_pct"] == 60.0
    assert mep["ids_summary"]["total_checks"] == 5
    assert mep["ids_summary"]["passed_checks"] == 3
    assert mep["ids_summary"]["title"] == "GeoBIM QA Validator — Core Model Rules"

    ids_issues = client.get(f"/api/v1/audits/{audit_id}/issues?source_type=ids").json()
    assert ids_issues["total"] == 7
    arch_issues = [item for item in ids_issues["items"] if item["model_a_name"] == "federated_arch.ifc"]
    mep_issues = [item for item in ids_issues["items"] if item["model_a_name"] == "federated_mep.ifc"]
    assert len(arch_issues) == 4 and len(mep_issues) == 3
    assert all(item["model_a_discipline"] == "ARCH" for item in arch_issues)
    assert all(item["model_a_discipline"] == "MEP" for item in mep_issues)

    storage = get_storage()
    assert storage.get_bytes(f"audits/{audit_id}/models/{arch['id']}/rules.ids") == CUSTOM_IDS.encode("utf-8")
    assert storage.get_bytes(f"audits/{audit_id}/models/{mep['id']}/rules.ids") == default_ids
    assert not storage.exists(f"audits/{audit_id}/rules.ids")


def test_models_metadata_single_file_keeps_legacy_storage(client: TestClient, samples_dir: Path) -> None:
    ifc_bytes = (samples_dir / "federated_arch.ifc").read_bytes()
    metadata = [{"filename": "federated_arch.ifc", "discipline": "ARCH"}]
    response = client.post(
        "/api/v1/audits",
        files={"file": ("federated_arch.ifc", ifc_bytes, "application/octet-stream")},
        data={"models": json.dumps(metadata), "expected_epsg": "EPSG:26918"},
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    assert audit["status"] == "succeeded"
    assert len(audit["models"]) == 1
    model = audit["models"][0]
    assert model["discipline"] == "ARCH"
    assert model["filename"] == "federated_arch.ifc"
    assert audit["georef_status"] is None
    assert audit["georef_summary"] is None
    assert audit["expected_epsg"] == "EPSG:26918"

    storage = get_storage()
    assert storage.exists(f"audits/{audit['id']}/source.ifc")
    assert storage.exists(f"audits/{audit['id']}/model.glb")
    assert not storage.exists(f"audits/{audit['id']}/models/{model['id']}/source.ifc")


def test_models_metadata_validation_errors(client: TestClient, samples_dir: Path) -> None:
    arch_bytes = (samples_dir / "federated_arch.ifc").read_bytes()
    mep_bytes = (samples_dir / "federated_mep.ifc").read_bytes()
    base_files = [
        ("file", ("federated_arch.ifc", arch_bytes, "application/octet-stream")),
        ("files", ("federated_mep.ifc", mep_bytes, "application/octet-stream")),
    ]
    valid_metadata = [
        {"filename": "federated_arch.ifc", "discipline": "ARCH"},
        {"filename": "federated_mep.ifc", "discipline": "MEP"},
    ]

    def post(data: dict[str, str], files: list | None = None):
        return client.post("/api/v1/audits", files=files or base_files, data=data)

    no_files = client.post("/api/v1/audits")
    assert no_files.status_code == 422
    assert "At least one .ifc file is required" in no_files.json()["detail"]

    invalid_json = post({"models": "{not-json"})
    assert invalid_json.status_code == 422
    assert "valid JSON" in invalid_json.json()["detail"]

    for raw in ("[]", "{}", '"text"'):
        not_a_list = post({"models": raw})
        assert not_a_list.status_code == 422
        assert "non-empty JSON array" in not_a_list.json()["detail"]

    wrong_count = post({"models": json.dumps([valid_metadata[0]])})
    assert wrong_count.status_code == 422
    assert "Expected 2 models metadata" in wrong_count.json()["detail"]

    bad_discipline = post(
        {
            "models": json.dumps(
                [
                    {"filename": "federated_arch.ifc", "discipline": "FOO"},
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert bad_discipline.status_code == 422
    assert "Invalid discipline 'FOO'" in bad_discipline.json()["detail"]

    bad_extension = post(
        {
            "models": json.dumps(
                [
                    {"filename": "federated_arch.txt", "discipline": "ARCH"},
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert bad_extension.status_code == 422
    assert "must end with .ifc" in bad_extension.json()["detail"]

    traversal = post(
        {
            "models": json.dumps(
                [
                    {"filename": "../federated_arch.ifc", "discipline": "ARCH"},
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert traversal.status_code == 422
    assert "plain file name" in traversal.json()["detail"]

    bad_ids_extension = post(
        {
            "models": json.dumps(
                [
                    {
                        "filename": "federated_arch.ifc",
                        "discipline": "ARCH",
                        "ids_filename": "rules.txt",
                    },
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert bad_ids_extension.status_code == 422
    assert ".ids" in bad_ids_extension.json()["detail"]

    missing_discipline = post(
        {
            "models": json.dumps(
                [
                    {"filename": "federated_arch.ifc"},
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert missing_discipline.status_code == 422
    assert "models[0].discipline is required" in missing_discipline.json()["detail"]

    ids_traversal = post(
        {
            "models": json.dumps(
                [
                    {
                        "filename": "federated_arch.ifc",
                        "discipline": "ARCH",
                        "ids_filename": "../rules.ids",
                    },
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert ids_traversal.status_code == 422
    assert "plain file name" in ids_traversal.json()["detail"]

    duplicate = post(
        {
            "models": json.dumps(
                [
                    {"filename": "federated_arch.ifc", "discipline": "ARCH"},
                    {"filename": "federated_arch.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert duplicate.status_code == 422
    assert "Duplicate filename" in duplicate.json()["detail"]

    mismatch = post(
        {
            "models": json.dumps(
                [
                    {"filename": "other_a.ifc", "discipline": "ARCH"},
                    {"filename": "other_b.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert mismatch.status_code == 422
    assert "must match the uploaded IFC files" in mismatch.json()["detail"]

    missing_ids = post(
        {
            "models": json.dumps(
                [
                    {
                        "filename": "federated_arch.ifc",
                        "discipline": "ARCH",
                        "ids_filename": "missing.ids",
                    },
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        }
    )
    assert missing_ids.status_code == 422
    assert "was not uploaded via ids_files" in missing_ids.json()["detail"]

    unreferenced_files = [
        *base_files,
        ("ids_files", ("arch_rules.ids", CUSTOM_IDS.encode("utf-8"), "application/xml")),
        ("ids_files", ("extra.ids", CUSTOM_IDS.encode("utf-8"), "application/xml")),
    ]
    unreferenced = post(
        {
            "models": json.dumps(
                [
                    {
                        "filename": "federated_arch.ifc",
                        "discipline": "ARCH",
                        "ids_filename": "arch_rules.ids",
                    },
                    {"filename": "federated_mep.ifc", "discipline": "MEP"},
                ]
            )
        },
        files=unreferenced_files,
    )
    assert unreferenced.status_code == 422
    assert "not referenced in models metadata" in unreferenced.json()["detail"]

    conflict = post({"models": json.dumps(valid_metadata), "disciplines": "ARCH,STR"})
    assert conflict.status_code == 422
    assert "conflict with models metadata" in conflict.json()["detail"]

    # Matching form disciplines remain accepted alongside models metadata.
    consistent = post({"models": json.dumps(valid_metadata), "disciplines": "arch,mep"})
    assert consistent.status_code == 201, consistent.text
    assert consistent.json()["status"] == "succeeded"
    assert {model["discipline"] for model in consistent.json()["models"]} == {"ARCH", "MEP"}

    assert client.get("/api/v1/audits").json()["total"] == 1


def test_demo_federated_endpoint(
    client: TestClient,
    samples_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    response = client.post("/api/v1/audits/demo-federated")
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]

    assert audit["status"] == "succeeded" and audit["error_message"] is None
    assert audit["name"] == "Federated Demo — ARCH + STR + MEP Coordination Audit"
    assert audit["original_filename"] == "federated_arch.ifc"
    assert audit["ids_source"] == "default"
    assert audit["ids_filename"] == "default_rules.ids"
    assert audit["expected_epsg"] == "EPSG:26918"
    assert audit["georef_status"] == "pass"
    assert audit["total_elements"] == 13
    assert audit["total_checks"] == 12
    assert audit["passed_checks"] == 10
    assert audit["failed_checks"] == 2
    assert audit["accuracy_pct"] == 83.33
    assert audit["specs_total"] == 12 and audit["specs_passed"] == 2
    assert len(audit["clash_set_names"]) == 3
    assert audit["stats"]["by_source"] == {"ids": 3, "clash": 3}
    assert audit["stats"]["total_issues"] == 6

    models = {model["filename"]: model for model in audit["models"]}
    assert {name: model["discipline"] for name, model in models.items()} == {
        "federated_arch.ifc": "ARCH",
        "federated_str.ifc": "STR",
        "federated_mep.ifc": "MEP",
    }
    assert all(model["accuracy_pct"] is not None for model in models.values())

    georef_summary = audit["georef_summary"]
    assert georef_summary == {
        "status": "pass",
        "expected_epsg": "EPSG:26918",
        "counts": {"warn": 0, "fail": 0, "total": 0},
        "model_count": 3,
        "georeferenced_count": 3,
        "all_georeferenced": True,
        "pairwise_ok": True,
        "error": None,
    }
    report = audit["georef_report"]
    assert report["status"] == "pass"
    assert len(report["models"]) == 3
    assert len(report["pairwise"]) == 3

    # Detail and list responses expose the same Phase 2B summary fields.
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    listing = client.get("/api/v1/audits").json()
    assert listing["total"] == 1
    item = listing["items"][0]
    for payload in (detail, item):
        assert payload["models"] == audit["models"]
        assert payload["georef_status"] == "pass"
        assert payload["georef_summary"] == georef_summary
        assert payload["expected_epsg"] == "EPSG:26918"
        assert payload["georef_report"]["status"] == "pass"

    # Legacy single-file demo still works.
    demo = client.post("/api/v1/audits/demo")
    assert demo.status_code == 201
    assert demo.json()["status"] == "succeeded"
    assert demo.json()["georef_status"] is None
    assert demo.json()["georef_summary"] is None

    # Missing federated fixtures return 404 and identify the missing files.
    (tmp_path / "federated_arch.ifc").write_bytes((samples_dir / "federated_arch.ifc").read_bytes())
    monkeypatch.setattr(get_settings(), "samples_dir", tmp_path)
    missing = client.post("/api/v1/audits/demo-federated")
    assert missing.status_code == 404
    detail_text = missing.json()["detail"]
    assert "federated_str.ifc" in detail_text and "federated_mep.ifc" in detail_text


def test_per_model_scene_endpoint(client: TestClient, samples_dir: Path) -> None:
    audit = client.post("/api/v1/audits/demo-federated").json()
    audit_id = audit["id"]
    storage = get_storage()
    model_ids = {model["filename"]: model["id"] for model in audit["models"]}

    for model in audit["models"]:
        response = client.get(f"/api/v1/audits/{audit_id}/models/{model['id']}/scene")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("model/gltf-binary")
        assert response.content[:4] == b"glTF"
        disposition = response.headers["content-disposition"]
        assert "inline" in disposition and f"geobim-{audit_id}-{model['id']}.glb" in disposition
        assert response.headers["cache-control"] == "no-store"
        expected_names = _element_global_ids(samples_dir, model["filename"])
        assert _glb_node_names(response.content) == expected_names
        assert len(expected_names) == model["glb_node_count"] == model["element_count"]
        stored = storage.get_bytes(f"audits/{audit_id}/models/{model['id']}/model.glb")
        assert response.content == stored

    # Per-model scene also works for legacy single-model storage keys.
    demo = run_demo(client)
    demo_model_id = demo["models"][0]["id"]
    legacy_scene = client.get(f"/api/v1/audits/{demo['id']}/models/{demo_model_id}/scene")
    assert legacy_scene.status_code == 200
    primary_scene = client.get(f"/api/v1/audits/{demo['id']}/scene")
    assert primary_scene.status_code == 200
    assert legacy_scene.content == primary_scene.content

    first_model = audit["models"][0]
    missing = "00000000-0000-0000-0000-000000000000"
    assert client.get(f"/api/v1/audits/{missing}/models/{first_model['id']}/scene").status_code == 404
    unknown_model = client.get(f"/api/v1/audits/{audit_id}/models/{missing}/scene")
    assert unknown_model.status_code == 404
    assert "Audit model not found" in unknown_model.json()["detail"]

    # A model belonging to another audit cannot be streamed through this one.
    other = client.post("/api/v1/audits/demo-federated").json()
    other_model_id = other["models"][0]["id"]
    cross_audit = client.get(f"/api/v1/audits/{audit_id}/models/{other_model_id}/scene")
    assert cross_audit.status_code == 404
    assert "Audit model not found" in cross_audit.json()["detail"]

    # Missing object in storage returns 404.
    storage.delete(f"audits/{audit_id}/models/{first_model['id']}/model.glb")
    gone = client.get(f"/api/v1/audits/{audit_id}/models/{first_model['id']}/scene")
    assert gone.status_code == 404
    assert "Scene artifact not found" in gone.json()["detail"]

    # Non-succeeded audits return 409 before touching storage.
    with SessionLocal() as db:
        row = db.get(AuditRun, uuid.UUID(audit_id))
        assert row is not None
        row.status = AuditStatus.QUEUED
        db.commit()
    queued = client.get(f"/api/v1/audits/{audit_id}/models/{model_ids['federated_mep.ifc']}/scene")
    assert queued.status_code == 409
    assert "queued" in queued.json()["detail"]

    corrupt = (
        b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('x'),'2;1');\nENDSEC;\nDATA;\n"
        b"#1=BOGUS(\nENDSEC;\nEND-ISO-10303-21;\n"
    )
    failed_response = client.post(
        "/api/v1/audits",
        files={"file": ("corrupt.ifc", corrupt, "application/octet-stream")},
    )
    assert failed_response.status_code == 201
    failed = failed_response.json()
    assert failed["status"] == "failed"
    failed_model_id = failed["models"][0]["id"]
    failed_scene = client.get(f"/api/v1/audits/{failed['id']}/models/{failed_model_id}/scene")
    assert failed_scene.status_code == 409
    assert "failed" in failed_scene.json()["detail"]


def test_georef_endpoint_aligned_report(client: TestClient) -> None:
    audit = client.post("/api/v1/audits/demo-federated").json()
    audit_id = audit["id"]
    response = client.get(f"/api/v1/audits/{audit_id}/georef")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["status"] == "pass"
    assert body["expected_epsg"] == "EPSG:26918"
    assert body["tolerances"] == {"origin_m": 0.05, "scale": 0.001, "grid_north_deg": 0.05}
    assert body["counts"] == {"warn": 0, "fail": 0, "total": 0}
    assert body["checks"] == []
    assert "error" not in body or body["error"] is None

    models_by_filename = {model["filename"]: model for model in audit["models"]}
    assert len(body["models"]) == 3
    for entry in body["models"]:
        model = models_by_filename[entry["filename"]]
        assert entry["model_id"] == model["id"]
        assert entry["discipline"] == model["discipline"]
        assert entry["ifc_schema"] == "IFC4"
        assert entry["length_unit"] == "METRE"
        assert entry["crs_name"] == "EPSG:26918"
        assert entry["normalized_crs"] == "EPSG:26918"
        assert entry["crs_valid"] is True
        assert entry["georeferenced"] is True
        assert entry["map_conversion"]["Eastings"] == pytest.approx(585000.0)
        assert entry["map_conversion"]["Northings"] == pytest.approx(4510000.0)
        assert entry["map_conversion"]["OrthogonalHeight"] == pytest.approx(10.0)
        assert entry["map_conversion"]["Scale"] == pytest.approx(0.9996)
        assert entry["length_unit_scale"] == pytest.approx(1.0)
        assert entry["map_conversion_missing"] == []
        assert entry["bounds_local"] is not None and entry["bounds_global"] is not None
        assert entry["checks"] == []

    pairwise = body["pairwise"]
    assert len(pairwise) == 3
    assert {frozenset((pair["model_a_filename"], pair["model_b_filename"])) for pair in pairwise} == {
        frozenset(("federated_arch.ifc", "federated_str.ifc")),
        frozenset(("federated_arch.ifc", "federated_mep.ifc")),
        frozenset(("federated_str.ifc", "federated_mep.ifc")),
    }
    for pair in pairwise:
        assert pair["crs_match"] is True
        assert pair["schema_match"] is True
        assert pair["length_unit_match"] is True
        assert pair["both_georeferenced"] is True
        assert pair["bounds_overlap"] is True
        assert pair["xy_overlap_area_m2"] > 0
        assert pair["overlap_volume_m3"] > 0
        assert pair["origin_horizontal_delta_m"] == pytest.approx(0.0, abs=0.05)
        assert pair["origin_vertical_delta_m"] == pytest.approx(0.0, abs=0.05)
        assert pair["scale_relative_delta"] == pytest.approx(0.0, abs=0.001)
        assert pair["grid_north_delta_deg"] == pytest.approx(0.0, abs=0.05)
        assert pair["checks"] == []
        assert pair["aligned"] is True
        assert pair["model_a_discipline"] in {"ARCH", "STR", "MEP"}
        assert pair["model_b_discipline"] in {"ARCH", "STR", "MEP"}


def test_georef_endpoint_misaligned_pairwise_and_source_filtering(
    client: TestClient, samples_dir: Path
) -> None:
    response = _federated_upload(
        client,
        samples_dir,
        [
            "federated_arch.ifc",
            "federated_str.ifc",
            "federated_mep.ifc",
            "federated_mep_misaligned.ifc",
        ],
        disciplines="ARCH,STR,MEP,MEP",
        expected_epsg="EPSG:26918",
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    audit_id = audit["id"]
    assert audit["status"] == "succeeded"
    assert audit["georef_status"] == "fail"

    summary = audit["georef_summary"]
    assert summary["status"] == "fail"
    assert summary["expected_epsg"] == "EPSG:26918"
    assert summary["counts"] == {"warn": 0, "fail": 5, "total": 5}
    assert summary["model_count"] == 4
    assert summary["georeferenced_count"] == 4
    assert summary["all_georeferenced"] is True
    assert summary["pairwise_ok"] is False
    assert summary["error"] is None

    response = client.get(f"/api/v1/audits/{audit_id}/georef")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "fail"
    assert body["expected_epsg"] == "EPSG:26918"
    assert body["counts"] == {"warn": 0, "fail": 5, "total": 5}
    codes = [check["code"] for check in body["checks"]]
    assert codes.count("zero_bbox_overlap") == 3
    assert codes.count("crs_mismatch") == 1
    assert codes.count("expected_epsg_mismatch") == 1
    assert not ({"origin_drift", "scale_drift", "grid_north_drift"} & set(codes))
    assert all(check["level"] == "fail" for check in body["checks"])

    models_by_filename = {entry["filename"]: entry for entry in body["models"]}
    assert len(models_by_filename) == 4
    misaligned = models_by_filename["federated_mep_misaligned.ifc"]
    assert misaligned["discipline"] == "MEP"
    assert misaligned["normalized_crs"] == "EPSG:3857"
    assert misaligned["crs_valid"] is True
    assert misaligned["georeferenced"] is True
    assert misaligned["map_conversion"]["Eastings"] == pytest.approx(685000.0)
    assert misaligned["map_conversion"]["Northings"] == pytest.approx(4610000.0)
    assert misaligned["bounds_global"]["min"][0] > 684000.0
    assert [check["code"] for check in misaligned["checks"]] == ["expected_epsg_mismatch"]
    assert all(
        models_by_filename[name]["checks"] == []
        for name in ("federated_arch.ifc", "federated_str.ifc", "federated_mep.ifc")
    )

    pairwise = body["pairwise"]
    assert len(pairwise) == 6
    bad_pairs = [
        pair
        for pair in pairwise
        if "federated_mep_misaligned.ifc" in (pair["model_a_filename"], pair["model_b_filename"])
    ]
    good_pairs = [pair for pair in pairwise if pair not in bad_pairs]
    assert len(bad_pairs) == 3 and len(good_pairs) == 3
    for pair in bad_pairs:
        assert pair["crs_match"] is False
        assert pair["bounds_overlap"] is False
        assert pair["xy_overlap_area_m2"] == 0.0
        assert pair["overlap_volume_m3"] == 0.0
        assert set(pair["checks"]) == {"crs_mismatch", "zero_bbox_overlap"}
        assert pair["aligned"] is False
    for pair in good_pairs:
        assert pair["crs_match"] is True
        assert pair["bounds_overlap"] is True
        assert pair["xy_overlap_area_m2"] > 0
        assert pair["checks"] == []
        assert pair["aligned"] is True

    base = f"/api/v1/audits/{audit_id}/issues"
    georef = client.get(f"{base}?source_type=georef").json()
    assert georef["total"] == 5
    assert len(georef["items"]) == 5
    assert all(item["source_type"] == "georef" for item in georef["items"])
    assert georef["stats"]["total_issues"] == 13
    assert georef["stats"]["georef_issues"] == 5
    assert georef["stats"]["by_source"] == {"ids": 3, "clash": 5, "georef": 5}

    severe = client.get(f"{base}?source_type=georef&severity=5").json()
    assert severe["total"] == 3
    assert all(item["requirement"] == "zero_bbox_overlap" for item in severe["items"])
    assert all(item["severity"] == 5 for item in severe["items"])
    assert all(item["model_a_id"] and item["model_b_id"] for item in severe["items"])
    assert all(
        item["model_a_discipline"] in {"ARCH", "STR", "MEP"}
        and item["model_b_discipline"] in {"ARCH", "STR", "MEP"}
        and "federated_mep_misaligned.ifc" in {item["model_a_name"], item["model_b_name"]}
        for item in severe["items"]
    )

    combined = client.get(f"{base}?source_type=ids,georef").json()
    assert combined["total"] == 8
    assert {item["source_type"] for item in combined["items"]} == {"ids", "georef"}
    searched = client.get(f"{base}?source_type=georef&search=overlap").json()
    assert searched["total"] == 3
    assert all("zero bounding-box overlap" in item["title"] for item in searched["items"])
    ascending = client.get(f"{base}?source_type=georef&sort=severity_asc").json()
    assert [item["severity"] for item in ascending["items"]] == [4, 4, 5, 5, 5]
    assert client.get(f"{base}?source_type=georef,bogus").status_code == 422


def test_georef_endpoint_errors_and_single_model(client: TestClient, samples_dir: Path) -> None:
    missing = "00000000-0000-0000-0000-000000000000"
    assert client.get(f"/api/v1/audits/{missing}/georef").status_code == 404

    # Single-model audits do not compute a federation georef report.
    demo = run_demo(client)
    single = client.get(f"/api/v1/audits/{demo['id']}/georef")
    assert single.status_code == 404
    assert "not available" in single.json()["detail"]

    ifc_bytes = (samples_dir / "federated_arch.ifc").read_bytes()
    single_upload = client.post(
        "/api/v1/audits",
        files={"file": ("federated_arch.ifc", ifc_bytes, "application/octet-stream")},
    )
    assert single_upload.status_code == 201
    single_payload = single_upload.json()
    assert single_payload["georef_status"] is None
    assert single_payload["georef_summary"] is None
    assert client.get(f"/api/v1/audits/{single_payload['id']}/georef").status_code == 404

    # Failed audits return 409.
    corrupt = (
        b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('x'),'2;1');\nENDSEC;\nDATA;\n"
        b"#1=BOGUS(\nENDSEC;\nEND-ISO-10303-21;\n"
    )
    failed_response = client.post(
        "/api/v1/audits",
        files={"file": ("corrupt.ifc", corrupt, "application/octet-stream")},
    )
    assert failed_response.status_code == 201
    failed = failed_response.json()
    assert failed["status"] == "failed"
    failed_georef = client.get(f"/api/v1/audits/{failed['id']}/georef")
    assert failed_georef.status_code == 409
    assert "failed" in failed_georef.json()["detail"]

    # A queued/running audit returns 409 until it succeeds.
    federated = client.post("/api/v1/audits/demo-federated").json()
    with SessionLocal() as db:
        row = db.get(AuditRun, uuid.UUID(federated["id"]))
        assert row is not None
        row.status = AuditStatus.RUNNING
        db.commit()
    running = client.get(f"/api/v1/audits/{federated['id']}/georef")
    assert running.status_code == 409
    assert "running" in running.json()["detail"]


def test_bcf_descriptions_include_federated_model_provenance(client: TestClient, samples_dir: Path) -> None:
    response = _federated_upload(
        client,
        samples_dir,
        ["federated_arch.ifc", "federated_str.ifc", "federated_mep.ifc"],
        disciplines="ARCH,STR,MEP",
        expected_epsg="EPSG:26918",
    )
    assert response.status_code == 201, response.text
    audit_id = response.json()["id"]
    bcf = client.get(f"/api/v1/audits/{audit_id}/exports/bcf")
    assert bcf.status_code == 200
    topics = _bcf_topics(bcf.content)

    clash_topics = [topic for topic in topics if topic.topic_type == "Clash"]
    assert len(clash_topics) == 3
    for topic in clash_topics:
        description = topic.description or ""
        assert "Model A: federated_str.ifc · discipline STR" in description
        assert "Model B: federated_mep.ifc · discipline MEP" in description
        assert "GlobalId" in description
        assert "— element:" in description

    ids_topics = [topic for topic in topics if topic.topic_type == "IDS Compliance"]
    assert len(ids_topics) == 3
    for topic in ids_topics:
        description = topic.description or ""
        assert "Model A: federated_mep.ifc · discipline MEP" in description
        assert "Model B:" not in description

    georef_topics = [topic for topic in topics if topic.topic_type == "Georeferencing"]
    assert georef_topics == []
