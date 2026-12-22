#!/usr/bin/env python3
"""Generate deterministic IFC fixtures for GeoBIM QA Validator.

The fixtures are tiny, hand-authored IFC4 models built through the official
``ifcopenshell`` Python API.  Every element carries a stable GlobalId derived
from its tag (e.g. ``W-001``), so IDS findings, clash results and BCF exports
are reproducible between runs.

Generated models
----------------
``geobim_demo_building.ifc``
    A single-storey utility building with deliberate QA defects:

    * Walls  – ``W-003`` is missing ``Pset_WallCommon.FireRating``.
    * Beams  – ``B-002`` has no material assigned.
    * Pipes  – ``P-002`` is missing ``NominalDiameter``.
    * Ducts  – ``D-002`` has neither ``Pset_DuctSegmentCommon`` nor a material.
    * Clashes
        - ``P-001`` (supply pipe) passes straight through ``B-001`` (roof beam)
          -> hard clash (collision mode).
        - ``P-003`` (stormwater pipe, underground) passes through ``F-001``
          (strip footing) -> hard clash below ground.
        - ``D-001`` (supply duct) passes 30 mm underneath ``B-001``
          -> clearance violation for a 100 mm clearance rule.

``geobim_compliant_building.ifc``
    The same geometry with every defect fixed.  IDS accuracy is 100 % and no
    clash or clearance rules are triggered (used by tests and CI).

Usage
-----
    python samples/generate_fixtures.py [--out-dir samples] [--check]
"""

from __future__ import annotations

import argparse
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.geometry
import ifcopenshell.api.georeference
import ifcopenshell.api.material
import ifcopenshell.api.profile
import ifcopenshell.api.project
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.unit
import ifcopenshell.guid
import ifcopenshell.util.unit
import numpy as np

FIXED_TIMESTAMP = "2026-01-15T12:00:00"
GUID_NAMESPACE = uuid.UUID("6f1c7a52-3c8f-5d0e-9a4b-2f7c1d8e5b60")

# Storey geometry (metres, Z up)
STOREY_HEIGHT = 3.0
WALL_HEIGHT = 3.0
BEAM_TOP = 3.0

# ---------------------------------------------------------------------------
# Element catalogue
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Spec:
    """Declarative description of one fixture element."""

    tag: str
    ifc_class: str
    name: str
    kind: str  # wall | beam | pipe | duct | footing
    placement: tuple[float, float, float]
    # Orientation: "x" extrudes along +X, "y" along +Y, "wall" uses rot_z_deg.
    axis: str = "z"
    rot_z_deg: float = 0.0
    length: float = 1.0
    width: float = 0.2
    height: float = 0.2
    thickness: float = 0.2
    radius: float = 0.0
    pset: str = ""
    pset_props: tuple[tuple[str, object], ...] = ()
    material: str | None = None
    material_category: str | None = None


def build_catalogue(compliant: bool = False) -> list[Spec]:
    """Return the element catalogue for the demo (defective) model.

    When ``compliant`` is True every deliberate defect is repaired.
    """

    wall_props_complete = (("IsExternal", True), ("LoadBearing", True), ("FireRating", "EI 90"))
    wall_props_partition = (("IsExternal", False), ("LoadBearing", False), ("FireRating", "EI 60"))
    wall_props_partition_defect = (("IsExternal", False), ("LoadBearing", False))  # FireRating missing

    beam_props = lambda ref: (("LoadBearing", True), ("Reference", ref))
    pipe_pset = lambda system, diameter: (
        (("SystemType", system),)
        if diameter is None
        else (("SystemType", system), ("NominalDiameter", float(diameter)))
    )
    duct_props = (("Shape", "Rectangular"),)

    specs: list[Spec] = [
        # --- Walls ---------------------------------------------------------
        Spec(
            tag="W-001",
            ifc_class="IfcWall",
            name="W-001 South External Wall",
            kind="wall",
            placement=(0.0, 0.0, 0.0),
            rot_z_deg=0.0,
            length=6.0,
            thickness=0.20,
            pset="Pset_WallCommon",
            pset_props=wall_props_complete,
            material="Concrete C30/37",
            material_category="concrete",
        ),
        Spec(
            tag="W-002",
            ifc_class="IfcWall",
            name="W-002 North External Wall",
            kind="wall",
            placement=(0.0, 5.0, 0.0),
            rot_z_deg=0.0,
            length=6.0,
            thickness=0.20,
            pset="Pset_WallCommon",
            pset_props=wall_props_complete,
            material="Concrete C30/37",
            material_category="concrete",
        ),
        Spec(
            tag="W-003",
            ifc_class="IfcWall",
            name="W-003 East Partition",
            kind="wall",
            placement=(6.0, 0.0, 0.0),
            rot_z_deg=90.0,
            length=5.0,
            thickness=0.12,
            pset="Pset_WallCommon",
            pset_props=wall_props_partition if compliant else wall_props_partition_defect,
            material="Gypsum Board",
            material_category="gypsum",
        ),
        Spec(
            tag="W-004",
            ifc_class="IfcWall",
            name="W-004 West External Wall",
            kind="wall",
            placement=(0.0, 0.0, 0.0),
            rot_z_deg=90.0,
            length=5.0,
            thickness=0.20,
            pset="Pset_WallCommon",
            pset_props=wall_props_complete,
            material="Concrete C30/37",
            material_category="concrete",
        ),
        # --- Roof beams ----------------------------------------------------
        Spec(
            tag="B-001",
            ifc_class="IfcBeam",
            name="B-001 Roof Main Beam",
            kind="beam",
            placement=(0.0, 2.5, BEAM_TOP - 0.40),
            axis="x",
            length=6.0,
            width=0.30,
            height=0.40,
            pset="Pset_BeamCommon",
            pset_props=beam_props("HEA 300"),
            material="Steel S355",
            material_category="steel",
        ),
        Spec(
            tag="B-002",
            ifc_class="IfcBeam",
            name="B-002 Secondary Beam West",
            kind="beam",
            placement=(1.5, 0.2, BEAM_TOP - 0.35),
            axis="y",
            length=4.6,
            width=0.25,
            height=0.35,
            pset="Pset_BeamCommon",
            pset_props=beam_props("HEA 240"),
            material="Steel S355" if compliant else None,
            material_category="steel",
        ),
        Spec(
            tag="B-003",
            ifc_class="IfcBeam",
            name="B-003 Secondary Beam East",
            kind="beam",
            placement=(4.2, 0.2, BEAM_TOP - 0.35),
            axis="y",
            length=4.6,
            width=0.25,
            height=0.35,
            pset="Pset_BeamCommon",
            pset_props=beam_props("HEA 240"),
            material="Steel S355",
            material_category="steel",
        ),
        # --- Pipes ---------------------------------------------------------
        Spec(
            tag="P-001",
            ifc_class="IfcPipeSegment",
            name="P-001 Domestic Cold Water Supply",
            kind="pipe",
            placement=(4.9, 1.2, 2.80),
            axis="y",
            length=2.4,
            radius=0.08,
            pset="Pset_PipeSegmentCommon",
            pset_props=pipe_pset("Domestic Cold Water", 160),
            material="Copper",
            material_category="metal",
        ),
        Spec(
            tag="P-002",
            ifc_class="IfcPipeSegment",
            name="P-002 Drainage Pipe",
            kind="pipe",
            placement=(1.8, 1.2, 2.30),
            axis="x",
            length=2.0,
            radius=0.06,
            pset="Pset_PipeSegmentCommon",
            pset_props=pipe_pset("Drainage", 160 if compliant else None),
            material="Copper",
            material_category="metal",
        ),
        Spec(
            tag="P-003",
            ifc_class="IfcPipeSegment",
            name="P-003 Stormwater Pipe Underground",
            kind="pipe",
            placement=(1.0, 4.0, -1.10),
            axis="x",
            length=4.0,
            radius=0.12,
            pset="Pset_PipeSegmentCommon",
            pset_props=pipe_pset("Stormwater", 240),
            material="PVC-U",
            material_category="plastic",
        ),
        # --- Ducts ---------------------------------------------------------
        Spec(
            tag="D-001",
            ifc_class="IfcDuctSegment",
            name="D-001 Supply Air Duct",
            kind="duct",
            placement=(3.3, 1.0, 2.27),
            axis="y",
            length=3.0,
            width=0.40,
            height=0.30,
            pset="Pset_DuctSegmentCommon",
            pset_props=duct_props,
            material="Galvanized Steel",
            material_category="metal",
        ),
        Spec(
            tag="D-002",
            ifc_class="IfcDuctSegment",
            name="D-002 Return Air Duct",
            kind="duct",
            placement=(1.0, 1.0, 2.10),
            axis="y",
            length=2.6,
            width=0.35,
            height=0.25,
            pset="Pset_DuctSegmentCommon",
            pset_props=duct_props if compliant else (),
            material="Galvanized Steel" if compliant else None,
            material_category="metal",
        ),
        # --- Substructure --------------------------------------------------
        Spec(
            tag="F-001",
            ifc_class="IfcFooting",
            name="F-001 Strip Footing",
            kind="footing",
            placement=(3.3, 4.0, -1.70),
            axis="z",
            length=0.80,  # extrusion depth (z)
            width=1.0,
            height=1.0,
            pset="Pset_FootingCommon",
            pset_props=(("LoadBearing", True),),
            material="Concrete C30/37",
            material_category="concrete",
        ),
    ]
    return specs


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def stable_guid(tag: str) -> str:
    """Return a deterministic 22-character IFC GlobalId for ``tag``."""

    return ifcopenshell.guid.compress(uuid.uuid5(GUID_NAMESPACE, f"geobim-qa:{tag}").hex)


def rotation_z(deg: float) -> np.ndarray:
    rad = np.radians(deg)
    c, s = np.cos(rad), np.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def placement_matrix(spec: Spec) -> np.ndarray:
    """Return a 4x4 placement matrix for ``spec``.

    * ``axis="z"`` / walls: local Z is up; optional rotation about Z.
    * ``axis="x"``: local Z (extrusion) -> +X, local Y -> +Z, local X -> +Y.
    * ``axis="y"``: local Z (extrusion) -> +Y, local Y -> +Z, local X -> -X.
    """

    m = np.eye(4)
    tx, ty, tz = spec.placement
    if spec.axis == "x":
        # columns: local X -> +Y, local Y -> +Z, local Z (extrusion) -> +X
        rot = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    elif spec.axis == "y":
        # columns: local X -> -X, local Y -> +Z, local Z (extrusion) -> +Y
        rot = np.array([[-1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]])
    else:
        rot = rotation_z(spec.rot_z_deg)
    m[:3, :3] = rot
    m[:3, 3] = [tx, ty, tz]
    return m


def add_geometry(f: ifcopenshell.file, body_context, element, spec: Spec) -> None:
    if spec.kind == "wall":
        representation = ifcopenshell.api.geometry.add_wall_representation(
            f,
            context=body_context,
            length=spec.length,
            height=WALL_HEIGHT,
            thickness=spec.thickness,
        )
    elif spec.kind in ("beam", "duct", "footing"):
        profile = ifcopenshell.api.profile.add_parameterized_profile(
            f, ifc_class="IfcRectangleProfileDef"
        )
        profile.XDim = float(spec.width)
        profile.YDim = float(spec.height)
        representation = ifcopenshell.api.geometry.add_profile_representation(
            f,
            context=body_context,
            profile=profile,
            depth=spec.length,
            cardinal_point=2,  # bottom centre: local x centred, local y starts at 0
        )
    elif spec.kind == "pipe":
        profile = ifcopenshell.api.profile.add_parameterized_profile(f, ifc_class="IfcCircleProfileDef")
        profile.Radius = float(spec.radius)
        representation = ifcopenshell.api.geometry.add_profile_representation(
            f,
            context=body_context,
            profile=profile,
            depth=spec.length,
            cardinal_point=5,  # mid-depth centre: circle stays centred on placement
        )
    else:
        raise ValueError(f"Unsupported element kind: {spec.kind}")

    # ``add_*_representation`` returns the IfcShapeRepresentation since 0.9.
    ifcopenshell.api.geometry.assign_representation(f, product=element, representation=representation)


# ---------------------------------------------------------------------------
# Model builder
# ---------------------------------------------------------------------------


def build_model(compliant: bool = False) -> ifcopenshell.file:
    """Build and return the fixture IFC model."""

    f = ifcopenshell.api.project.create_file(version="IFC4")
    f.header.file_name.name = "geobim_qa_fixture.ifc"
    f.header.file_name.time_stamp = FIXED_TIMESTAMP
    f.header.file_name.authorization = "GeoBIM QA Validator fixture generator"
    f.header.file_description.description = ("ViewDefinition [DesignTransferView]",)

    project = ifcopenshell.api.root.create_entity(f, ifc_class="IfcProject", name="GeoBIM QA Demo Building")
    project.Description = "Deterministic fixture for GeoBIM QA Validator"
    ifcopenshell.api.unit.assign_unit(f, length={"is_metric": True, "raw": "METERS"})

    model_context = ifcopenshell.api.context.add_context(f, context_type="Model")
    body_context = ifcopenshell.api.context.add_context(
        f,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=model_context,
    )

    site = ifcopenshell.api.root.create_entity(f, ifc_class="IfcSite", name="GeoBIM QA Demo Site")
    building = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuilding", name="Utility Building")
    storey = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuildingStorey", name="Level 0")
    storey.Elevation = 0.0

    ifcopenshell.api.aggregate.assign_object(f, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(f, products=[storey], relating_object=building)

    # Stable GUIDs for spatial structure as well.
    project.GlobalId = stable_guid("PROJECT")
    site.GlobalId = stable_guid("SITE")
    building.GlobalId = stable_guid("BUILDING")
    storey.GlobalId = stable_guid("STOREY-0")

    created: dict[str, ifcopenshell.entity_instance] = {}
    for spec in build_catalogue(compliant=compliant):
        element = ifcopenshell.api.root.create_entity(f, ifc_class=spec.ifc_class, name=spec.name)
        element.GlobalId = stable_guid(spec.tag)
        element.Tag = spec.tag
        element.Description = f"{spec.kind}:{spec.tag}"

        ifcopenshell.api.geometry.edit_object_placement(f, product=element, matrix=placement_matrix(spec))
        add_geometry(f, body_context, element, spec)
        ifcopenshell.api.spatial.assign_container(f, products=[element], relating_structure=storey)

        if spec.pset:
            pset = ifcopenshell.api.pset.add_pset(f, product=element, name=spec.pset)
            ifcopenshell.api.pset.edit_pset(f, pset=pset, properties=dict(spec.pset_props))

        if spec.material:
            mat = ifcopenshell.api.material.add_material(
                f, name=spec.material, category=spec.material_category
            )
            ifcopenshell.api.material.assign_material(
                f, products=[element], type="IfcMaterial", material=mat
            )
        created[spec.tag] = element

    return f


# ---------------------------------------------------------------------------
# Federated fixtures (Phase 2A: multi-file coordination + georeferencing)
# ---------------------------------------------------------------------------

FEDERATED_CRS = "EPSG:26918"  # NAD83 / UTM zone 18N, metres
FEDERATED_EASTINGS = 585000.0
FEDERATED_NORTHINGS = 4510000.0
FEDERATED_HEIGHT = 10.0
FEDERATED_SCALE = 0.9996
FEDERATED_SITE_LATITUDE = (40, 42, 46)
FEDERATED_SITE_LONGITUDE = (-74, 0, 22)
FEDERATED_SITE_ELEVATION = 10.0


def build_federated_arch_catalogue() -> list[Spec]:
    """ARCH shell: four compliant walls around the shared 6 x 5 m footprint."""

    external = (("IsExternal", True), ("LoadBearing", True), ("FireRating", "EI 90"))
    partition = (("IsExternal", False), ("LoadBearing", False), ("FireRating", "EI 60"))
    return [
        Spec(
            tag="A-W-001",
            ifc_class="IfcWall",
            name="A-W-001 South External Wall",
            kind="wall",
            placement=(0.0, 0.0, 0.0),
            rot_z_deg=0.0,
            length=6.0,
            thickness=0.20,
            pset="Pset_WallCommon",
            pset_props=external,
            material="Concrete C30/37",
            material_category="concrete",
        ),
        Spec(
            tag="A-W-002",
            ifc_class="IfcWall",
            name="A-W-002 North External Wall",
            kind="wall",
            placement=(0.0, 5.0, 0.0),
            rot_z_deg=0.0,
            length=6.0,
            thickness=0.20,
            pset="Pset_WallCommon",
            pset_props=external,
            material="Concrete C30/37",
            material_category="concrete",
        ),
        Spec(
            tag="A-W-003",
            ifc_class="IfcWall",
            name="A-W-003 East Partition",
            kind="wall",
            placement=(6.0, 0.0, 0.0),
            rot_z_deg=90.0,
            length=5.0,
            thickness=0.12,
            pset="Pset_WallCommon",
            pset_props=partition,
            material="Gypsum Board",
            material_category="gypsum",
        ),
        Spec(
            tag="A-W-004",
            ifc_class="IfcWall",
            name="A-W-004 West External Wall",
            kind="wall",
            placement=(0.0, 0.0, 0.0),
            rot_z_deg=90.0,
            length=5.0,
            thickness=0.20,
            pset="Pset_WallCommon",
            pset_props=external,
            material="Concrete C30/37",
            material_category="concrete",
        ),
    ]


def build_federated_str_catalogue() -> list[Spec]:
    """STR frame: three compliant beams plus a strip footing."""

    beam_props = lambda ref: (("LoadBearing", True), ("Reference", ref))
    return [
        Spec(
            tag="S-B-001",
            ifc_class="IfcBeam",
            name="S-B-001 Roof Main Beam",
            kind="beam",
            placement=(0.0, 2.5, BEAM_TOP - 0.40),
            axis="x",
            length=6.0,
            width=0.30,
            height=0.40,
            pset="Pset_BeamCommon",
            pset_props=beam_props("HEA 300"),
            material="Steel S355",
            material_category="steel",
        ),
        Spec(
            tag="S-B-002",
            ifc_class="IfcBeam",
            name="S-B-002 Secondary Beam West",
            kind="beam",
            placement=(1.5, 0.2, BEAM_TOP - 0.35),
            axis="y",
            length=4.6,
            width=0.25,
            height=0.35,
            pset="Pset_BeamCommon",
            pset_props=beam_props("HEA 240"),
            material="Steel S355",
            material_category="steel",
        ),
        Spec(
            tag="S-B-003",
            ifc_class="IfcBeam",
            name="S-B-003 Secondary Beam East",
            kind="beam",
            placement=(4.2, 0.2, BEAM_TOP - 0.35),
            axis="y",
            length=4.6,
            width=0.25,
            height=0.35,
            pset="Pset_BeamCommon",
            pset_props=beam_props("HEA 240"),
            material="Steel S355",
            material_category="steel",
        ),
        Spec(
            tag="S-F-001",
            ifc_class="IfcFooting",
            name="S-F-001 Strip Footing",
            kind="footing",
            placement=(3.3, 4.0, -1.70),
            axis="z",
            length=0.80,
            width=1.0,
            height=1.0,
            pset="Pset_FootingCommon",
            pset_props=(("LoadBearing", True),),
            material="Concrete C30/37",
            material_category="concrete",
        ),
    ]


def build_federated_mep_catalogue() -> list[Spec]:
    """MEP services with deliberate cross-file clashes and IDS metadata gaps."""

    def pipe_pset(system: str, diameter: float | None) -> tuple[tuple[str, object], ...]:
        if diameter is None:
            return (("SystemType", system),)
        return (("SystemType", system), ("NominalDiameter", float(diameter)))

    duct_props = (("Shape", "Rectangular"),)
    return [
        Spec(
            tag="M-P-001",
            ifc_class="IfcPipeSegment",
            name="M-P-001 Domestic Cold Water Supply",
            kind="pipe",
            placement=(4.9, 1.2, 2.80),
            axis="y",
            length=2.4,
            radius=0.08,
            pset="Pset_PipeSegmentCommon",
            pset_props=pipe_pset("Domestic Cold Water", 160),
            material="Copper",
            material_category="metal",
        ),
        Spec(
            tag="M-P-002",
            ifc_class="IfcPipeSegment",
            name="M-P-002 Drainage Pipe",
            kind="pipe",
            placement=(1.8, 1.2, 2.30),
            axis="x",
            length=2.0,
            radius=0.06,
            pset="Pset_PipeSegmentCommon",
            pset_props=pipe_pset("Drainage", None),  # deliberate: NominalDiameter missing
            material="Copper",
            material_category="metal",
        ),
        Spec(
            tag="M-P-003",
            ifc_class="IfcPipeSegment",
            name="M-P-003 Stormwater Pipe Underground",
            kind="pipe",
            placement=(1.0, 4.0, -1.10),
            axis="x",
            length=4.0,
            radius=0.12,
            pset="Pset_PipeSegmentCommon",
            pset_props=pipe_pset("Stormwater", 240),
            material="PVC-U",
            material_category="plastic",
        ),
        Spec(
            tag="M-D-001",
            ifc_class="IfcDuctSegment",
            name="M-D-001 Supply Air Duct",
            kind="duct",
            placement=(3.3, 1.0, 2.27),
            axis="y",
            length=3.0,
            width=0.40,
            height=0.30,
            pset="Pset_DuctSegmentCommon",
            pset_props=duct_props,
            material="Galvanized Steel",
            material_category="metal",
        ),
        Spec(
            tag="M-D-002",
            ifc_class="IfcDuctSegment",
            name="M-D-002 Return Air Duct",
            kind="duct",
            placement=(1.0, 1.0, 2.10),
            axis="y",
            length=2.6,
            width=0.35,
            height=0.25,
            pset="Pset_DuctSegmentCommon",
            pset_props=(),  # deliberate: Shape property missing
            material=None,  # deliberate: material missing
            material_category="metal",
        ),
    ]


def build_federated_misaligned_catalogue() -> list[Spec]:
    """Small compliant MEP model used to demonstrate CRS / bbox misalignment."""

    return [
        Spec(
            tag="X-D-001",
            ifc_class="IfcDuctSegment",
            name="X-D-001 Supply Air Duct",
            kind="duct",
            placement=(3.3, 1.0, 2.27),
            axis="y",
            length=3.0,
            width=0.40,
            height=0.30,
            pset="Pset_DuctSegmentCommon",
            pset_props=(("Shape", "Rectangular"),),
            material="Galvanized Steel",
            material_category="metal",
        ),
        Spec(
            tag="X-P-001",
            ifc_class="IfcPipeSegment",
            name="X-P-001 Stormwater Pipe Underground",
            kind="pipe",
            placement=(1.0, 4.0, -1.10),
            axis="x",
            length=4.0,
            radius=0.12,
            pset="Pset_PipeSegmentCommon",
            pset_props=(("SystemType", "Stormwater"), ("NominalDiameter", 240.0)),
            material="PVC-U",
            material_category="plastic",
        ),
    ]


def build_federated_model(
    *,
    header_name: str,
    project_name: str,
    site_name: str,
    guid_prefix: str,
    catalogue: list[Spec],
    crs_name: str = FEDERATED_CRS,
    geodetic_datum: str = "NAD83",
    map_projection: str = "UTM",
    map_zone: str | None = "18N",
    eastings: float = FEDERATED_EASTINGS,
    northings: float = FEDERATED_NORTHINGS,
    orthogonal_height: float = FEDERATED_HEIGHT,
    scale: float = FEDERATED_SCALE,
) -> ifcopenshell.file:
    """Build one georeferenced IFC4 federated fixture."""

    f = ifcopenshell.api.project.create_file(version="IFC4")
    f.header.file_name.name = header_name
    f.header.file_name.time_stamp = FIXED_TIMESTAMP
    f.header.file_name.authorization = "GeoBIM QA Validator fixture generator"
    f.header.file_description.description = ("ViewDefinition [DesignTransferView]",)

    project = ifcopenshell.api.root.create_entity(f, ifc_class="IfcProject", name=project_name)
    project.Description = "Deterministic federated fixture for GeoBIM QA Validator"
    ifcopenshell.api.unit.assign_unit(f, length={"is_metric": True, "raw": "METERS"})

    model_context = ifcopenshell.api.context.add_context(f, context_type="Model")
    body_context = ifcopenshell.api.context.add_context(
        f,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=model_context,
    )

    site = ifcopenshell.api.root.create_entity(f, ifc_class="IfcSite", name=site_name)
    building = ifcopenshell.api.root.create_entity(
        f, ifc_class="IfcBuilding", name="Federated Coordination Building"
    )
    storey = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuildingStorey", name="Level 0")
    storey.Elevation = 0.0

    ifcopenshell.api.aggregate.assign_object(f, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(f, products=[storey], relating_object=building)

    project.GlobalId = stable_guid(f"{guid_prefix}-PROJECT")
    site.GlobalId = stable_guid(f"{guid_prefix}-SITE")
    building.GlobalId = stable_guid(f"{guid_prefix}-BUILDING")
    storey.GlobalId = stable_guid(f"{guid_prefix}-STOREY-0")
    explicit_guids = {project.GlobalId, site.GlobalId, building.GlobalId, storey.GlobalId}
    site.RefLatitude = list(FEDERATED_SITE_LATITUDE)
    site.RefLongitude = list(FEDERATED_SITE_LONGITUDE)
    site.RefElevation = FEDERATED_SITE_ELEVATION

    ifcopenshell.api.georeference.add_georeferencing(f, name=crs_name)
    length_unit = ifcopenshell.util.unit.get_project_unit(f, "LENGTHUNIT")
    projected_crs: dict[str, object] = {
        "Name": crs_name,
        "GeodeticDatum": geodetic_datum,
        "MapProjection": map_projection,
        "MapUnit": length_unit,
    }
    if map_zone:
        projected_crs["MapZone"] = map_zone
    ifcopenshell.api.georeference.edit_georeferencing(
        f,
        projected_crs=projected_crs,
        coordinate_operation={
            "Eastings": eastings,
            "Northings": northings,
            "OrthogonalHeight": orthogonal_height,
            "XAxisAbscissa": 1.0,
            "XAxisOrdinate": 0.0,
            "Scale": scale,
        },
    )

    for spec in catalogue:
        element = ifcopenshell.api.root.create_entity(f, ifc_class=spec.ifc_class, name=spec.name)
        element.GlobalId = stable_guid(spec.tag)
        explicit_guids.add(element.GlobalId)
        element.Tag = spec.tag
        element.Description = f"{spec.kind}:{spec.tag}"

        ifcopenshell.api.geometry.edit_object_placement(f, product=element, matrix=placement_matrix(spec))
        add_geometry(f, body_context, element, spec)
        ifcopenshell.api.spatial.assign_container(f, products=[element], relating_structure=storey)

        if spec.pset:
            pset = ifcopenshell.api.pset.add_pset(f, product=element, name=spec.pset)
            ifcopenshell.api.pset.edit_pset(f, pset=pset, properties=dict(spec.pset_props))

        if spec.material:
            mat = ifcopenshell.api.material.add_material(
                f, name=spec.material, category=spec.material_category
            )
            ifcopenshell.api.material.assign_material(
                f, products=[element], type="IfcMaterial", material=mat
            )

    # The ifcopenshell API generates random GlobalIds for relationships and
    # property sets; assign deterministic ones so fixtures are reproducible.
    aux_index = 0
    for root in f.by_type("IfcRoot"):
        if root.GlobalId in explicit_guids:
            continue
        aux_index += 1
        root.GlobalId = stable_guid(f"{guid_prefix}-AUX-{aux_index:03d}")

    return f


def build_federated_arch_model() -> ifcopenshell.file:
    return build_federated_model(
        header_name="federated_arch.ifc",
        project_name="Federated Coordination — ARCH",
        site_name="Federated Coordination Site",
        guid_prefix="FED-ARCH",
        catalogue=build_federated_arch_catalogue(),
    )


def build_federated_str_model() -> ifcopenshell.file:
    return build_federated_model(
        header_name="federated_str.ifc",
        project_name="Federated Coordination — STR",
        site_name="Federated Coordination Site",
        guid_prefix="FED-STR",
        catalogue=build_federated_str_catalogue(),
    )


def build_federated_mep_model() -> ifcopenshell.file:
    return build_federated_model(
        header_name="federated_mep.ifc",
        project_name="Federated Coordination — MEP",
        site_name="Federated Coordination Site",
        guid_prefix="FED-MEP",
        catalogue=build_federated_mep_catalogue(),
    )


def build_federated_mep_misaligned_model() -> ifcopenshell.file:
    return build_federated_model(
        header_name="federated_mep_misaligned.ifc",
        project_name="Federated Coordination — MEP (misaligned)",
        site_name="Federated Coordination Site (misaligned)",
        guid_prefix="FED-MIS",
        catalogue=build_federated_misaligned_catalogue(),
        crs_name="EPSG:3857",
        geodetic_datum="WGS 84",
        map_projection="Popular Visualisation Pseudo Mercator",
        map_zone=None,
        eastings=FEDERATED_EASTINGS + 100000.0,
        northings=FEDERATED_NORTHINGS + 100000.0,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def describe_model(path: Path) -> str:
    """Return a short textual summary used by ``--check`` and the README."""

    f = ifcopenshell.open(str(path))
    elements = f.by_type("IfcElement")
    return (
        f"{path.name}: {len(elements)} IfcElement(s) "
        f"[schema {f.schema}]: "
        + ", ".join(f"{e.is_a()}:{e.Name}" for e in elements[:6])
        + (" ..." if len(elements) > 6 else "")
    )


LEGACY_FIXTURES = frozenset({"geobim_demo_building.ifc", "geobim_compliant_building.ifc"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Only regenerate federated fixtures into a temp dir and compare with the committed files.",
    )
    parser.add_argument(
        "--force-legacy",
        action="store_true",
        help="Also regenerate the legacy demo/compliant fixtures (changes their bytes).",
    )
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    targets = {
        "geobim_demo_building.ifc": build_model(compliant=False),
        "geobim_compliant_building.ifc": build_model(compliant=True),
        "federated_arch.ifc": build_federated_arch_model(),
        "federated_str.ifc": build_federated_str_model(),
        "federated_mep.ifc": build_federated_mep_model(),
        "federated_mep_misaligned.ifc": build_federated_mep_misaligned_model(),
    }

    for filename, model in targets.items():
        path = out_dir / filename
        if filename in LEGACY_FIXTURES:
            if args.check:
                print(f"KEEP {filename} (legacy fixture left untouched)")
                continue
            if path.exists() and not args.force_legacy:
                print(f"KEEP {filename} (legacy fixture left untouched; use --force-legacy to regenerate)")
                continue
        if args.check:
            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp) / filename
                model.write(str(tmp_path))
                same = path.exists() and path.read_bytes() == tmp_path.read_bytes()
                print(f"{'OK' if same else 'DIFF'} {filename}")
                if not same:
                    return 1
            continue
        model.write(str(path))
        print(describe_model(path))

    ids_path = out_dir / "default_rules.ids"
    if ids_path.exists():
        print(f"IDS rules: {ids_path.name} ({ids_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
