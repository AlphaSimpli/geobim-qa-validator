"""API integration tests (inline task mode, SQLite, local object storage)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from bcf.v3.bcfxml import BcfXml
from fastapi.testclient import TestClient

from app.core.storage import get_storage
from app.services.gltf_converter import glb_node_names, parse_glb_json
from tests.conftest import run_demo

CUSTOM_IDS = """<?xml version="1.0" encoding="UTF-8"?>
<ids:ids xmlns:ids="http://standards.buildingsmart.org/IDS"
         xmlns:xs="http://www.w3.org/2001/XMLSchema"
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://standards.buildingsmart.org/IDS http://standards.buildingsmart.org/IDS/1.0/ids.xsd">
  <ids:info>
    <ids:title>Custom Wall Acoustic Rule</ids:title>
  </ids:info>
  <ids:specifications>
    <ids:specification name="Walls must declare an acoustic rating" ifcVersion="IFC4">
      <ids:applicability minOccurs="1" maxOccurs="unbounded">
        <ids:entity>
          <ids:name><ids:simpleValue>IFCWALL</ids:simpleValue></ids:name>
        </ids:entity>
      </ids:applicability>
      <ids:requirements>
        <ids:property dataType="IFCLABEL" cardinality="required">
          <ids:propertySet><ids:simpleValue>Pset_WallCommon</ids:simpleValue></ids:propertySet>
          <ids:baseName><ids:simpleValue>AcousticRating</ids:simpleValue></ids:baseName>
        </ids:property>
      </ids:requirements>
    </ids:specification>
  </ids:specifications>
</ids:ids>
"""


def _upload(
    client: TestClient,
    samples_dir: Path,
    filename: str = "geobim_demo_building.ifc",
    *,
    data: dict | None = None,
    ids_bytes: bytes | None = None,
    ids_filename: str = "custom.ids",
    raw_ifc: bytes | None = None,
):
    ifc_bytes = raw_ifc if raw_ifc is not None else (samples_dir / filename).read_bytes()
    files: dict = {"file": (filename, ifc_bytes, "application/octet-stream")}
    if ids_bytes is not None:
        files["ids_file"] = (ids_filename, ids_bytes, "application/xml")
    return client.post("/api/v1/audits", files=files, data=data or {})


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


def test_health_and_root(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "GeoBIM QA Validator"
    assert body["environment"] == "test"
    assert body["status"] in {"ok", "degraded"}
    assert body["checks"]["database"]["status"] == "up"
    assert body["checks"]["storage"]["status"] == "up"
    assert body["checks"]["redis"]["status"] in {"up", "down"}

    live = client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"

    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["health"] == "/api/v1/health"


# ---------------------------------------------------------------------------
# Clash sets
# ---------------------------------------------------------------------------


def test_clash_sets_crud(client: TestClient) -> None:
    listed = client.get("/api/v1/clash-sets")
    assert listed.status_code == 200
    sets = listed.json()
    assert len(sets) == 3
    assert all(item["is_default"] for item in sets)
    by_name = {item["name"]: item for item in sets}
    assert set(by_name) == {
        "MEP vs Structure — Hard Clash",
        "MEP vs Structure — Clearance 100 mm",
        "Architecture vs MEP — Hard Clash",
    }
    clearance = by_name["MEP vs Structure — Clearance 100 mm"]
    assert clearance["mode"] == "clearance"
    assert clearance["clearance"] == 0.1
    assert clearance["check_all"] is True
    assert by_name["MEP vs Structure — Hard Clash"]["mode"] == "collision"
    assert by_name["MEP vs Structure — Hard Clash"]["allow_touching"] is False
    assert "IfcWall" in by_name["Architecture vs MEP — Hard Clash"]["selector_a"]
    mep_selectors = set(by_name["MEP vs Structure — Hard Clash"]["selector_b"].split(", "))
    assert {
        "IfcPipeSegment",
        "IfcDuctSegment",
        "IfcCableCarrierSegment",
        "IfcFlowSegment",
        "IfcFlowFitting",
        "IfcFlowController",
        "IfcFlowTerminal",
    } <= mep_selectors
    assert all(item["selector_b"] == by_name["MEP vs Structure — Hard Clash"]["selector_b"] for item in sets)

    payload = {
        "name": "Walls vs Pipes — 50 mm",
        "description": "Custom clearance rule",
        "mode": "clearance",
        "selector_a": "IfcWall",
        "selector_b": "IfcPipeSegment",
        "clearance": 0.05,
        "check_all": True,
    }
    created = client.post("/api/v1/clash-sets", json=payload)
    assert created.status_code == 201, created.text
    custom = created.json()
    assert custom["is_default"] is False
    assert custom["id"]
    assert custom["source_mode_a"] == "i" and custom["source_mode_b"] == "i"

    # Duplicate names are rejected.
    assert client.post("/api/v1/clash-sets", json=payload).status_code == 409

    # Mode-specific validation.
    bad_clearance = {**payload, "name": "Bad", "clearance": None}
    assert client.post("/api/v1/clash-sets", json=bad_clearance).status_code == 422
    bad_collision = {
        "name": "Bad collision",
        "mode": "collision",
        "selector_a": "IfcWall",
        "selector_b": "IfcPipeSegment",
        "clearance": 0.1,
    }
    assert client.post("/api/v1/clash-sets", json=bad_collision).status_code == 422

    fetched = client.get(f"/api/v1/clash-sets/{custom['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == payload["name"]

    # Defaults are protected; custom sets can be deleted.
    assert client.delete(f"/api/v1/clash-sets/{clearance['id']}").status_code == 409
    assert client.delete(f"/api/v1/clash-sets/{custom['id']}").status_code == 204
    assert client.get(f"/api/v1/clash-sets/{custom['id']}").status_code == 404
    assert client.delete("/api/v1/clash-sets/00000000-0000-0000-0000-000000000000").status_code == 404


def test_default_clash_set_seed_refreshes_ifc2x3_selectors(client: TestClient) -> None:
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.models.audit import ClashSetConfig
    from app.services.clash_defaults import MEP_SELECTORS, seed_default_clash_sets

    with SessionLocal() as db:
        defaults = db.scalars(select(ClashSetConfig).where(ClashSetConfig.is_default.is_(True))).all()
        assert len(defaults) == 3
        for config in defaults:
            config.selector_b = "IfcPipeSegment, IfcDuctSegment, IfcCableCarrierSegment"
        db.commit()

        assert seed_default_clash_sets(db) == 0

    listed = client.get("/api/v1/clash-sets")
    assert listed.status_code == 200
    assert all(item["selector_b"] == MEP_SELECTORS for item in listed.json() if item["is_default"])


# ---------------------------------------------------------------------------
# Demo audit end to end
# ---------------------------------------------------------------------------


def test_demo_audit_pipeline_and_kpis(client: TestClient) -> None:
    response = client.post("/api/v1/audits/demo")
    assert response.status_code == 201, response.text
    audit = response.json()

    assert audit["status"] == "succeeded"
    assert audit["stage"] == "completed"
    assert audit["progress"] == 100
    assert audit["error_message"] is None
    assert audit["name"] == "Demo — GeoBIM Building Coordination Audit"
    assert audit["original_filename"] == "geobim_demo_building.ifc"
    assert audit["ids_source"] == "default"
    assert len(audit["clash_set_ids"]) == 3 and len(audit["clash_set_names"]) == 3

    # IDS accuracy KPIs
    assert audit["total_elements"] == 13
    assert audit["total_checks"] == 12
    assert audit["passed_checks"] == 8
    assert audit["failed_checks"] == 4
    assert audit["accuracy_pct"] == 66.67
    assert audit["specs_total"] == 4 and audit["specs_passed"] == 0

    # Live issue KPIs
    stats = audit["stats"]
    assert stats["total_issues"] == 8
    assert stats["open_issues"] == 8
    assert stats["closed_issues"] == 0
    assert stats["critical_clashes"] == 3
    assert stats["ids_issues"] == 5
    assert stats["clash_issues"] == 3
    assert stats["by_severity"] == {"1": 0, "2": 0, "3": 4, "4": 2, "5": 2}
    assert stats["by_source"] == {"ids": 5, "clash": 3}

    # Summary payload for the scene
    summary = audit["summary"]
    assert summary["ifc_schema"] == "IFC4"
    assert len(summary["elements"]) == 13
    assert summary["model_bounds"]["min"] == [-0.2, 0.0, -1.7]
    assert summary["model_bounds"]["max"] == [6.0, 5.2, 3.0]
    assert summary["scene"]["origin_lon"] == 2.3522
    assert summary["scene"]["origin_lat"] == 48.8566
    assert summary["glb"]["node_count"] == 13
    assert summary["glb"]["converter"] in {"IfcConvert", "ifcopenshell-python"}
    assert summary["ids"]["accuracy_pct"] == 66.67
    assert summary["ids"]["title"].startswith("GeoBIM QA Validator")
    assert summary["clash"]["raw_clashes"] == 5
    assert summary["clash"]["unique_clashes"] == 3
    assert {s["name"]: (s["raw_clashes"], s["kept_clashes"]) for s in summary["clash"]["sets"]} == {
        "MEP vs Structure — Hard Clash": (2, 2),
        "MEP vs Structure — Clearance 100 mm": (3, 3),
        "Architecture vs MEP — Hard Clash": (0, 0),
    }
    assert all(s["error"] is None for s in summary["clash"]["sets"])

    # URL map
    urls = audit["urls"]
    assert urls["self"] == f"/api/v1/audits/{audit['id']}"
    assert urls["issues"].endswith("/issues")
    assert urls["model_glb"].endswith("/scene")
    assert urls["bcf_export"].endswith("/exports/bcf")
    assert urls["ids_report"].endswith("/exports/ids-report")

    # Detail + list endpoints agree.
    detail = client.get(f"/api/v1/audits/{audit['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == audit["id"]
    listing = client.get("/api/v1/audits")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["id"] == audit["id"]


def test_demo_scene_glb_is_guid_named(client: TestClient) -> None:
    audit = run_demo(client)
    response = client.get(f"/api/v1/audits/{audit['id']}/scene")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("model/gltf-binary")
    assert response.content[:4] == b"glTF"

    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".glb") as handle:
        handle.write(response.content)
        handle.flush()
        gltf = parse_glb_json(Path(handle.name))
    names = set(glb_node_names(gltf))
    expected = {element["global_id"] for element in audit["summary"]["elements"]}
    assert names == expected
    assert len(names) == 13


def test_issue_list_filters_search_sort_and_pagination(client: TestClient) -> None:
    audit = run_demo(client)
    base = f"/api/v1/audits/{audit['id']}/issues"

    everything = client.get(base).json()
    assert everything["total"] == 8
    assert len(everything["items"]) == 8
    assert everything["stats"]["total_issues"] == 8
    severities = [item["severity"] for item in everything["items"]]
    assert severities == sorted(severities, reverse=True)
    assert severities == [5, 5, 4, 4, 3, 3, 3, 3]
    for item in everything["items"]:
        assert item["location"] is not None
        assert item["status"] == "unreviewed"
        assert item["review_history"] == []
        assert item["audit_run_id"] == audit["id"]
    clash_items = [item for item in everything["items"] if item["source_type"] == "clash"]
    ids_items = [item for item in everything["items"] if item["source_type"] == "ids"]
    assert len(clash_items) == 3 and len(ids_items) == 5
    assert all(item["related_global_id"] and item["location_2"] for item in clash_items)
    assert all(item["related_global_id"] is None for item in ids_items)
    assert all(item["details"] for item in everything["items"])

    # Dedupe evidence in the details of the B-001 ↔ P-001 clash.
    beam_pipe = next(item for item in clash_items if "P-001" in item["title"] and "B-001" in item["title"])
    assert len(beam_pipe["details"]["clash_sets"]) == 2
    assert beam_pipe["details"]["primary_mode"] == "collision"

    def titles(query: str) -> list[str]:
        response = client.get(f"{base}?{query}")
        assert response.status_code == 200, response.text
        return [item["title"] for item in response.json()["items"]]

    assert len(titles("source_type=clash")) == 3
    assert len(titles("source_type=ids")) == 5
    assert len(titles("severity=5")) == 2
    assert len(titles("severity=4,5")) == 4
    assert len(titles("severity=5&severity=3")) == 6
    assert len(titles("source_type=clash&severity=4")) == 1
    assert len(titles("status=unreviewed")) == 8
    assert titles("status=resolved") == []
    assert titles("search=D-001") == [
        "Clearance violation: B-001 Roof Main Beam ↔ D-001 Supply Air Duct (30 mm < 100 mm)"
    ]
    assert len(titles("search=duct")) == 3
    assert len(titles("search=W-003")) == 1
    assert len(titles("search=Pset_WallCommon")) == 1
    assert titles("search=%25none%25") == []
    assert len(titles("sort=severity_asc")) == 8
    assert all(
        item["severity"] == 3 for item in client.get(f"{base}?sort=severity_asc&limit=4").json()["items"]
    )

    page = client.get(f"{base}?limit=3&offset=0").json()
    assert page["total"] == 8 and len(page["items"]) == 3 and page["limit"] == 3
    page_two = client.get(f"{base}?limit=3&offset=6").json()
    assert len(page_two["items"]) == 2
    assert {item["id"] for item in page["items"]}.isdisjoint({item["id"] for item in page_two["items"]})

    # Filtered list still reports unfiltered KPI stats.
    filtered = client.get(f"{base}?source_type=clash").json()
    assert filtered["total"] == 3
    assert filtered["stats"]["total_issues"] == 8

    assert client.post(f"{base}?status=bogus").status_code == 405
    assert client.get(f"{base}?status=bogus").status_code == 422
    assert client.get(f"{base}?severity=9").status_code == 422
    assert client.get(f"{base}?severity=abc").status_code == 422
    assert client.get(f"{base}?source_type=other").status_code == 422
    assert client.get("/api/v1/audits/00000000-0000-0000-0000-000000000000/issues").status_code == 404


# ---------------------------------------------------------------------------
# Review workflow
# ---------------------------------------------------------------------------


def test_review_workflow_updates_kpis(client: TestClient) -> None:
    audit = run_demo(client)
    audit_id = audit["id"]
    issues = client.get(f"/api/v1/audits/{audit_id}/issues").json()["items"]
    first = next(item for item in issues if item["source_type"] == "clash" and item["severity"] == 5)
    second = next(item for item in issues if item["source_type"] == "clash" and item["severity"] == 4)
    issue_id = first["id"]

    # Start review + assign + note.
    response = client.patch(
        f"/api/v1/issues/{issue_id}",
        json={"status": "in_review", "assignee": "coord@example.com", "note": "Reroute the pipe."},
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["status"] == "in_review"
    assert updated["assignee"] == "coord@example.com"
    assert updated["resolved_at"] is None
    assert len(updated["review_history"]) == 1
    entry = updated["review_history"][0]
    assert entry["action"] == "status_change+assignment+note"
    assert entry["from_status"] == "unreviewed" and entry["to_status"] == "in_review"
    assert entry["note"] == "Reroute the pipe."
    assert entry["author"] == "qa@geobim-validator.dev"

    # In-review issues still count as open.
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    assert detail["stats"]["open_issues"] == 8
    assert detail["stats"]["critical_clashes"] == 3
    assert detail["stats"]["by_status"]["in_review"] == 1
    assert detail["stats"]["by_status"]["unreviewed"] == 7

    # Severity change lowers the critical clash count.
    response = client.patch(f"/api/v1/issues/{issue_id}", json={"severity": 2, "author": "lead@example.com"})
    assert response.status_code == 200
    updated = response.json()
    assert updated["severity"] == 2
    assert updated["review_history"][-1]["action"] == "severity_change"
    assert updated["review_history"][-1]["from_severity"] == 5
    assert updated["review_history"][-1]["to_severity"] == 2
    assert updated["review_history"][-1]["author"] == "lead@example.com"
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    assert detail["stats"]["critical_clashes"] == 2
    assert detail["stats"]["by_severity"]["2"] == 1
    assert detail["stats"]["by_severity"]["5"] == 1

    # Resolve → closed, resolved_at set, critical changes if applicable.
    response = client.patch(
        f"/api/v1/issues/{issue_id}", json={"status": "resolved", "note": "Pipe rerouted in Rev C."}
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["status"] == "resolved"
    assert updated["resolved_at"] is not None
    assert updated["review_history"][-1]["action"] == "status_change+note"
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    assert detail["stats"]["open_issues"] == 7
    assert detail["stats"]["closed_issues"] == 1
    assert detail["stats"]["by_status"]["resolved"] == 1

    # Resolved issues must be reopened into review, not straight to unreviewed.
    rejected = client.patch(f"/api/v1/issues/{issue_id}", json={"status": "unreviewed"})
    assert rejected.status_code == 422
    assert "Allowed" in rejected.json()["detail"]
    reopened = client.patch(f"/api/v1/issues/{issue_id}", json={"status": "in_review"})
    assert reopened.status_code == 200
    assert reopened.json()["resolved_at"] is None
    assert reopened.json()["status"] == "in_review"
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    assert detail["stats"]["open_issues"] == 8 and detail["stats"]["closed_issues"] == 0

    # False positive closes the issue and restores critical state on severity 2? (not critical)
    response = client.patch(
        f"/api/v1/issues/{issue_id}", json={"status": "false_positive", "note": "Clash tolerance accepted."}
    )
    assert response.status_code == 200
    assert response.json()["resolved_at"] is not None
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    assert detail["stats"]["by_status"]["false_positive"] == 1
    assert detail["stats"]["closed_issues"] == 1

    # Exception is reachable from unreviewed and counts as closed.
    response = client.patch(
        f"/api/v1/issues/{second['id']}",
        json={"status": "exception", "note": "Design exception approved."},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "exception"
    detail = client.get(f"/api/v1/audits/{audit_id}").json()
    assert detail["stats"]["critical_clashes"] == 1  # the other severity-5 clash remains open
    assert detail["stats"]["closed_issues"] == 2

    # Note-only update and unassigning.
    note_only = client.patch(
        f"/api/v1/issues/{second['id']}", json={"note": "Tracking under exception EX-12."}
    )
    assert note_only.status_code == 200
    assert note_only.json()["review_history"][-1]["action"] == "note"
    assert note_only.json()["status"] == "exception"

    assigned = client.patch(f"/api/v1/issues/{second['id']}", json={"assignee": "bim@example.com"})
    assert assigned.json()["assignee"] == "bim@example.com"
    cleared = client.patch(f"/api/v1/issues/{second['id']}", json={"assignee": ""})
    assert cleared.status_code == 200 and cleared.json()["assignee"] is None

    # Validation errors.
    assert client.patch(f"/api/v1/issues/{second['id']}", json={}).status_code == 400
    assert client.patch(f"/api/v1/issues/{second['id']}", json={"severity": 6}).status_code == 422
    assert client.patch(f"/api/v1/issues/{second['id']}", json={"status": "bogus"}).status_code == 422
    missing_issue = "/api/v1/issues/00000000-0000-0000-0000-000000000000"
    assert client.patch(missing_issue, json={"note": "x"}).status_code == 404
    assert client.get(f"/api/v1/issues/{issue_id}").status_code == 200


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


def test_exports_bcf_and_ids_report(client: TestClient, samples_dir: Path) -> None:
    audit = run_demo(client)
    audit_id = audit["id"]
    issues = client.get(f"/api/v1/audits/{audit_id}/issues").json()["items"]
    first = issues[0]
    client.patch(
        f"/api/v1/issues/{first['id']}",
        json={"status": "in_review", "assignee": "coord@example.com", "note": "Check clearance in Rev B."},
    )

    # Whole-audit BCF archive.
    response = client.get(f"/api/v1/audits/{audit_id}/exports/bcf")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert ".bcfzip" in response.headers["content-disposition"]
    archive = response.content
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        names = zf.namelist()
        assert "bcf.version" in names and "project.bcfp" in names and "extensions.xml" in names
        markups = [name for name in names if name.endswith("markup.bcf")]
        viewpoints = [name for name in names if name.endswith(".bcfv")]
        assert len(markups) == 8
        assert len(viewpoints) == 8
        markup_texts = [zf.read(name).decode("utf-8") for name in markups]
        assert any("Hard clash" in text for text in markup_texts)
        edited = next(
            text
            for text in markup_texts
            if first["title"].split(":")[0] in text and "Check clearance in Rev B." in text
        )
        assert "Check clearance in Rev B." in edited
        assert "In Review" in edited
        ext = zf.read("extensions.xml").decode("utf-8")
        assert "<TopicType>Clash</TopicType>" in ext and "<TopicType>IDS Compliance</TopicType>" in ext
        assert "<Priority>Critical</Priority>" in ext

    # Re-open with bcf-client to prove standards compliance.
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".bcfzip") as handle:
        handle.write(archive)
        handle.flush()
        reloaded = BcfXml.load(Path(handle.name))
    assert reloaded is not None
    assert len(reloaded.topics) == 8
    titles = {handler.topic.title for handler in reloaded.topics.values()}
    assert first["title"] in titles
    edited_handler = next(h for h in reloaded.topics.values() if h.topic.title == first["title"])
    assert edited_handler.topic.priority == "Critical"
    assert edited_handler.topic.assigned_to == "coord@example.com"
    assert edited_handler.topic.topic_status == "In Review"
    assert len(edited_handler.topic.viewpoints.view_point) == 1
    assert "Check clearance in Rev B." in edited_handler.topic.comments.comment[0].comment

    # Single-issue BCF.
    single = client.get(f"/api/v1/issues/{first['id']}/exports/bcf")
    assert single.status_code == 200
    assert first["id"] in single.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(single.content)) as zf:
        singles = [name for name in zf.namelist() if name.endswith("markup.bcf")]
        assert len(singles) == 1
        text = zf.read(singles[0]).decode("utf-8")
        assert first["title"] in text and "Check clearance in Rev B." in text

    # IDS JSON report.
    report = client.get(f"/api/v1/audits/{audit_id}/exports/ids-report")
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("application/json")
    assert "attachment" in report.headers["content-disposition"]
    body = json.loads(report.text)
    assert body["total_checks"] == 38 and body["total_checks_pass"] == 33
    assert len(body["specifications"]) == 4
    assert body["filepath"] == "geobim_demo_building.ifc"

    missing = "00000000-0000-0000-0000-000000000000"
    assert client.get(f"/api/v1/audits/{missing}/exports/bcf").status_code == 404
    assert client.get(f"/api/v1/audits/{missing}/exports/ids-report").status_code == 404
    assert client.get(f"/api/v1/issues/{missing}/exports/bcf").status_code == 404
    assert client.get(f"/api/v1/audits/{missing}/scene").status_code == 404


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------


def test_upload_compliant_model_with_selected_clash_set(client: TestClient, samples_dir: Path) -> None:
    sets = client.get("/api/v1/clash-sets").json()
    architecture = next(item for item in sets if item["name"] == "Architecture vs MEP — Hard Clash")
    response = _upload(
        client,
        samples_dir,
        "geobim_compliant_building.ifc",
        data={"name": "Compliant Upload", "clash_set_ids": architecture["id"]},
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    assert audit["name"] == "Compliant Upload"
    assert audit["status"] == "succeeded"
    assert audit["original_filename"] == "geobim_compliant_building.ifc"
    assert audit["ids_source"] == "default"
    assert audit["accuracy_pct"] == 100.0
    assert audit["total_checks"] == 12 and audit["failed_checks"] == 0
    assert audit["specs_passed"] == 4
    assert audit["clash_set_ids"] == [architecture["id"]]
    assert audit["clash_set_names"] == ["Architecture vs MEP — Hard Clash"]
    assert audit["total_elements"] == 13
    assert audit["stats"]["total_issues"] == 0
    assert audit["stats"]["critical_clashes"] == 0
    assert audit["summary"]["clash"]["unique_clashes"] == 0
    assert audit["summary"]["clash"]["sets"][0]["raw_clashes"] == 0

    issues = client.get(f"/api/v1/audits/{audit['id']}/issues").json()
    assert issues["total"] == 0 and issues["items"] == []
    scene = client.get(f"/api/v1/audits/{audit['id']}/scene")
    assert scene.status_code == 200
    assert "geobim" in scene.headers["content-disposition"] or ".glb" in scene.headers["content-disposition"]
    empty_bcf = client.get(f"/api/v1/audits/{audit['id']}/exports/bcf")
    assert empty_bcf.status_code == 200


def test_upload_comma_separated_clash_sets_and_custom_ids(client: TestClient, samples_dir: Path) -> None:
    sets = client.get("/api/v1/clash-sets").json()
    by_name = {item["name"]: item for item in sets}
    wall_set = by_name["MEP vs Structure — Hard Clash"]["id"]
    clearance_set = by_name["MEP vs Structure — Clearance 100 mm"]["id"]

    # Demo model + comma-separated clash sets + custom IDS rule.
    response = _upload(
        client,
        samples_dir,
        "geobim_demo_building.ifc",
        data={"clash_set_ids": f"{wall_set},{clearance_set}"},
        ids_bytes=CUSTOM_IDS.encode("utf-8"),
        ids_filename="custom_walls.ids",
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    assert audit["name"] == "geobim_demo_building"
    assert audit["ids_source"] == "uploaded"
    assert audit["ids_filename"] == "custom_walls.ids"
    assert audit["clash_set_ids"] == [wall_set, clearance_set]
    assert len(audit["clash_set_names"]) == 2
    # Custom IDS: 4 walls, none have AcousticRating → 0 % accuracy, 4 issues.
    assert audit["total_checks"] == 4
    assert audit["failed_checks"] == 4
    assert audit["passed_checks"] == 0
    assert audit["accuracy_pct"] == 0.0
    assert audit["stats"]["ids_issues"] == 4
    # Clash sets selected: Hard Clash + Clearance 100 mm → 3 unique pairs:
    # B-001↔P-001 (collision+clearance), F-001↔P-003 (collision+clearance),
    # B-001↔D-001 (clearance 0.03 m), all severity ≥ 4.
    assert audit["stats"]["clash_issues"] == 3
    assert audit["stats"]["critical_clashes"] == 3
    assert audit["stats"]["total_issues"] == 7
    assert audit["summary"]["ids"]["title"] == "Custom Wall Acoustic Rule"

    ids_issues = client.get(f"/api/v1/audits/{audit['id']}/issues?source_type=ids").json()
    assert ids_issues["total"] == 4
    assert all(item["severity"] == 3 for item in ids_issues["items"])
    assert all("AcousticRating" in item["title"] for item in ids_issues["items"])
    assert all(
        item["specification"] == "Walls must declare an acoustic rating" for item in ids_issues["items"]
    )
    assert {item["element_name"] for item in ids_issues["items"]} == {
        "W-001 South External Wall",
        "W-002 North External Wall",
        "W-003 East Partition",
        "W-004 West External Wall",
    }


def test_upload_with_custom_clash_set(client: TestClient, samples_dir: Path) -> None:
    created = client.post(
        "/api/v1/clash-sets",
        json={
            "name": "Walls vs Ducts — 850 mm clearance",
            "mode": "clearance",
            "selector_a": "IfcWall",
            "selector_b": "IfcDuctSegment",
            "clearance": 0.85,
            "check_all": True,
        },
    )
    assert created.status_code == 201
    custom_id = created.json()["id"]
    response = _upload(
        client,
        samples_dir,
        "geobim_compliant_building.ifc",
        data={"clash_set_ids": custom_id},
        ids_bytes=CUSTOM_IDS.encode("utf-8"),
        ids_filename="custom_walls.ids",
    )
    assert response.status_code == 201, response.text
    audit = response.json()
    assert audit["status"] == "succeeded"
    assert audit["clash_set_ids"] == [custom_id]
    # Pairs: D-001↔W-001 (0.80 m), D-002↔W-001 (0.80 m), D-002↔W-004 (0.825 m)
    assert audit["summary"]["clash"]["unique_clashes"] == 3
    clash_issues = client.get(f"/api/v1/audits/{audit['id']}/issues?source_type=clash").json()["items"]
    assert len(clash_issues) == 3
    assert {item["ifc_class"] for item in clash_issues} == {"IfcWall"}
    assert {item["related_ifc_class"] for item in clash_issues} == {"IfcDuctSegment"}
    assert all(item["clash_mode"] == "clearance" for item in clash_issues)
    assert all(item["details"]["required_clearance"] == 0.85 for item in clash_issues)
    assert all(item["severity"] == 2 for item in clash_issues)  # ratio > 0.70
    assert {item["element_name"].split()[0] for item in clash_issues} == {"W-001", "W-004"}
    assert {
        frozenset((item["element_name"].split()[0], item["related_element_name"].split()[0]))
        for item in clash_issues
    } == {
        frozenset({"W-001", "D-001"}),
        frozenset({"W-001", "D-002"}),
        frozenset({"W-004", "D-002"}),
    }


def test_upload_validation_errors(client: TestClient, samples_dir: Path) -> None:
    ifc_bytes = (samples_dir / "geobim_demo_building.ifc").read_bytes()

    wrong_ext = client.post("/api/v1/audits", files={"file": ("model.txt", ifc_bytes, "text/plain")})
    assert wrong_ext.status_code == 400 and ".ifc" in wrong_ext.json()["detail"]

    empty = client.post("/api/v1/audits", files={"file": ("empty.ifc", b"", "application/octet-stream")})
    assert empty.status_code == 400 and "empty" in empty.json()["detail"].lower()

    not_ifc = client.post(
        "/api/v1/audits", files={"file": ("fake.ifc", b"hello world", "application/octet-stream")}
    )
    assert not_ifc.status_code == 400 and "ISO-10303-21" in not_ifc.json()["detail"]

    bad_ids = _upload(client, samples_dir, ids_bytes=b"<ids:ids>not valid</ids:ids>", ids_filename="bad.ids")
    assert bad_ids.status_code == 400 and "Invalid IDS file" in bad_ids.json()["detail"]

    ids_wrong_ext = _upload(client, samples_dir, ids_bytes=CUSTOM_IDS.encode(), ids_filename="rules.txt")
    assert ids_wrong_ext.status_code == 400 and ".ids" in ids_wrong_ext.json()["detail"]

    empty_ids = _upload(client, samples_dir, ids_bytes=b"", ids_filename="empty.ids")
    assert empty_ids.status_code == 400 and "IDS file is empty" in empty_ids.json()["detail"]

    unknown_set = _upload(client, samples_dir, data={"clash_set_ids": "00000000-0000-0000-0000-000000000000"})
    assert unknown_set.status_code == 422 and "Unknown clash set" in unknown_set.json()["detail"]

    malformed_set = _upload(client, samples_dir, data={"clash_set_ids": "not-a-uuid"})
    assert malformed_set.status_code == 422 and "Invalid clash set id" in malformed_set.json()["detail"]

    # Nothing was persisted by the rejected uploads.
    assert client.get("/api/v1/audits").json()["total"] == 0


def test_pipeline_failure_is_recorded_on_audit(client: TestClient, samples_dir: Path) -> None:
    corrupt = (
        b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('x'),'2;1');\nENDSEC;\nDATA;\n"
        b"#1=BOGUS(\nENDSEC;\nEND-ISO-10303-21;\n"
    )
    response = _upload(client, samples_dir, "corrupt.ifc", raw_ifc=corrupt)
    # The run is created and scheduled; inline execution fails fast.
    assert response.status_code == 201, response.text
    audit = response.json()
    assert audit["status"] == "failed"
    assert audit["stage"] == "failed"
    assert audit["error_message"]
    assert audit["urls"]["model_glb"] is None
    assert audit["urls"]["bcf_export"] is None
    assert audit["stats"]["total_issues"] == 0
    audit_id = audit["id"]
    assert client.get(f"/api/v1/audits/{audit_id}/scene").status_code == 409
    assert client.get(f"/api/v1/audits/{audit_id}/exports/bcf").status_code == 409
    assert client.get(f"/api/v1/audits/{audit_id}/exports/ids-report").status_code == 409


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------


def test_delete_audit_removes_row_and_artifacts(client: TestClient) -> None:
    audit = run_demo(client)
    audit_id = audit["id"]
    storage = get_storage()
    # Local storage mirror of the keys created by the pipeline.
    assert any(storage.exists(f"audits/{audit_id}/{name}") for name in ("source.ifc", "model.glb"))

    deleted = client.delete(f"/api/v1/audits/{audit_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/audits/{audit_id}").status_code == 404
    assert client.get("/api/v1/audits").json()["total"] == 0
    leftover = ("source.ifc", "model.glb", "ids_report.json")
    assert not any(storage.exists(f"audits/{audit_id}/{name}") for name in leftover)
    assert client.delete(f"/api/v1/audits/{audit_id}").status_code == 404
