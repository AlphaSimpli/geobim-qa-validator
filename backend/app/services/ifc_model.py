"""IFC model introspection helpers (element index + world-space bounds)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import numpy as np

from app.schemas import Bounds, ElementInfo


@dataclass
class ModelInspection:
    ifc_schema: str
    ifc_classes: dict[str, int] = field(default_factory=dict)
    elements: list[ElementInfo] = field(default_factory=list)

    @property
    def total_elements(self) -> int:
        return len(self.elements)


@dataclass
class ElementGeometry:
    global_id: str
    ifc_class: str
    name: str | None
    minimum: tuple[float, float, float]
    maximum: tuple[float, float, float]

    @property
    def center(self) -> tuple[float, float, float]:
        return (
            round((self.minimum[0] + self.maximum[0]) / 2, 4),
            round((self.minimum[1] + self.maximum[1]) / 2, 4),
            round((self.minimum[2] + self.maximum[2]) / 2, 4),
        )

    def to_bounds(self) -> Bounds:
        return Bounds(
            min=[round(v, 4) for v in self.minimum],
            max=[round(v, 4) for v in self.maximum],
        )


@dataclass
class GeometryScan:
    elements: dict[str, ElementGeometry] = field(default_factory=dict)
    model_bounds: Bounds | None = None
    shapes_found: int = 0


def list_model_elements(ifc: ifcopenshell.file) -> list[ifcopenshell.entity_instance]:
    """Return physical elements, excluding feature elements such as openings."""

    return [e for e in ifc.by_type("IfcElement") if not e.is_a("IfcFeatureElement")]


def inspect_model(ifc: ifcopenshell.file) -> ModelInspection:
    """Collect schema, class histogram and per-element metadata."""

    inspection = ModelInspection(ifc_schema=str(ifc.schema))
    classes: dict[str, int] = {}
    elements: list[ElementInfo] = []

    for element in list_model_elements(ifc):
        ifc_class = element.is_a()
        classes[ifc_class] = classes.get(ifc_class, 0) + 1
        storey_name: str | None = None
        try:
            container = ifcopenshell.util.element.get_container(element)
            if container is not None:
                storey_name = getattr(container, "Name", None)
        except Exception:  # pragma: no cover - defensive against odd IFC graphs
            storey_name = None
        elements.append(
            ElementInfo(
                global_id=str(getattr(element, "GlobalId", "")),
                ifc_class=ifc_class,
                name=getattr(element, "Name", None),
                tag=getattr(element, "Tag", None),
                storey=storey_name,
            )
        )

    inspection.ifc_classes = dict(sorted(classes.items()))
    inspection.elements = sorted(elements, key=lambda info: (info.tag or "", info.global_id))
    return inspection


def compute_geometry_scan(ifc_path: Path, target_global_ids: set[str] | None = None) -> GeometryScan:
    """Triangulate geometry once and return world-space bounds per element.

    ``target_global_ids`` optionally restricts the expensive per-element bounds
    computation to the elements that have issues (locations for fly-to and
    highlight); the overall model bounds are always computed.
    """

    ifc = ifcopenshell.open(str(ifc_path))
    elements = list_model_elements(ifc)
    scan = GeometryScan()
    model_min = np.array([np.inf, np.inf, np.inf])
    model_max = np.array([-np.inf, -np.inf, -np.inf])

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    settings.set("apply-default-materials", False)

    include = set(elements)
    iterator = ifcopenshell.geom.iterator(settings, ifc, 1, include=include)
    if iterator.initialize():
        while True:
            try:
                shape = iterator.get()
                vertices = np.asarray(shape.geometry.verts, dtype=np.float32).reshape(-1, 3)
            except Exception:  # pragma: no cover - skip non-tessellable elements
                shape = None
                vertices = None

            if vertices is not None and len(vertices):
                local_min = vertices.min(axis=0).astype(float)
                local_max = vertices.max(axis=0).astype(float)
                model_min = np.minimum(model_min, local_min)
                model_max = np.maximum(model_max, local_max)
                scan.shapes_found += 1
                guid = str(getattr(shape, "guid", ""))
                if guid and (target_global_ids is None or guid in target_global_ids):
                    element = None
                    try:
                        element = getattr(shape, "product", None)
                    except Exception:  # pragma: no cover
                        element = None
                    scan.elements[guid] = ElementGeometry(
                        global_id=guid,
                        ifc_class=element.is_a() if element is not None else "",
                        name=getattr(shape, "name", None),
                        minimum=(float(local_min[0]), float(local_min[1]), float(local_min[2])),
                        maximum=(float(local_max[0]), float(local_max[1]), float(local_max[2])),
                    )
            else:
                # Still include targeted elements that produced no vertices.
                guid = str(getattr(shape, "guid", "")) if shape is not None else ""
                if guid and target_global_ids and guid in target_global_ids:
                    scan.elements.setdefault(
                        guid,
                        ElementGeometry(
                            global_id=guid,
                            ifc_class=shape.product.is_a() if getattr(shape, "product", None) else "",
                            name=getattr(shape, "name", None),
                            minimum=(0.0, 0.0, 0.0),
                            maximum=(0.0, 0.0, 0.0),
                        ),
                    )

            if not iterator.next():
                break

    if scan.shapes_found:
        scan.model_bounds = Bounds(
            min=[round(float(v), 4) for v in model_min],
            max=[round(float(v), 4) for v in model_max],
        )
    return scan


def location_dict(point: tuple[float, float, float] | list[float]) -> dict[str, float]:
    return {"x": round(float(point[0]), 4), "y": round(float(point[1]), 4), "z": round(float(point[2]), 4)}
