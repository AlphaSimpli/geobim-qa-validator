"""IFC -> GLB conversion for the ArcGIS SceneView.

Primary path: the official ``IfcConvert`` binary with ``--use-element-guids``
so every glTF node/mesh is named after its IFC ``GlobalId``.  That naming is
what makes selection and highlighting bidirectional between the 3D scene and
the issue table.

Fallback path: a pure-Python GLB writer built on ``ifcopenshell.geom``.  It is
used in tests / environments without the binary and produces the same contract
(one mesh + node per IFC element, node name == GlobalId, world-space metres,
glTF Y-up right-handed coordinates).
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.geom
import numpy as np

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.ifc_model import list_model_elements

logger = get_logger(__name__)

GLB_MAGIC = b"glTF"
GLB_JSON_CHUNK = 0x4E4F534A
GLB_BIN_CHUNK = 0x004E4942


@dataclass
class GlbResult:
    converter: str
    node_count: int
    size_bytes: int


def parse_glb_json(path: Path) -> dict[str, Any]:
    """Read and validate the JSON chunk of a binary glTF file."""

    data = Path(path).read_bytes()
    if len(data) < 20:
        raise ValueError("GLB file is too small")
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != GLB_MAGIC:
        raise ValueError("Not a GLB file (bad magic)")
    if version != 2:
        raise ValueError(f"Unsupported glTF container version: {version}")
    if length > len(data):
        raise ValueError("Truncated GLB file")
    chunk_len, chunk_type = struct.unpack_from("<II", data, 12)
    if chunk_type != GLB_JSON_CHUNK:
        raise ValueError("First GLB chunk is not JSON")
    return json.loads(data[20 : 20 + chunk_len].decode("utf-8"))


def glb_node_names(gltf: dict[str, Any]) -> list[str]:
    """Return mesh-bearing node names (IFC GlobalIds for our converters)."""

    return [str(node.get("name")) for node in gltf.get("nodes", []) if "mesh" in node and node.get("name")]


def glb_mesh_names(gltf: dict[str, Any]) -> list[str]:
    """Return glTF mesh names (aligned to GlobalIds by our converters)."""

    return [str(mesh.get("name")) for mesh in gltf.get("meshes", []) if mesh.get("name")]


def _align_mesh_names_with_nodes(glb_path: Path) -> None:
    """Make every glTF mesh carry its node's GlobalId name.

    ``IfcConvert --use-element-guids`` names the *nodes* after GlobalIds but
    keeps numeric *mesh* names.  ArcGIS ``meshUtils.createFromGLTF`` exposes
    glTF mesh names as ``MeshComponent.name``, so aligning them gives us a
    reliable GlobalId <-> scene element mapping for highlighting.
    """

    data = glb_path.read_bytes()
    if len(data) < 20:
        return
    magic, version, total_length = struct.unpack_from("<4sII", data, 0)
    if magic != GLB_MAGIC or version != 2 or total_length > len(data):
        return
    json_len, json_type = struct.unpack_from("<II", data, 12)
    if json_type != GLB_JSON_CHUNK:
        return
    try:
        gltf = json.loads(data[20 : 20 + json_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return
    meshes = gltf.get("meshes")
    nodes = gltf.get("nodes")
    if not isinstance(meshes, list) or not isinstance(nodes, list):
        return
    changed = False
    for node in nodes:
        if not isinstance(node, dict):
            continue
        mesh_index = node.get("mesh")
        name = node.get("name")
        if isinstance(mesh_index, int) and isinstance(name, str) and 0 <= mesh_index < len(meshes):
            mesh = meshes[mesh_index]
            if isinstance(mesh, dict) and "primitives" in mesh and mesh.get("name") != name:
                mesh["name"] = name
                changed = True
    if not changed:
        return
    rest = data[20 + json_len :]
    json_chunk = _pad4(json.dumps(gltf, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), b" ")
    total = 12 + 8 + len(json_chunk) + len(rest)
    with glb_path.open("wb") as handle:
        handle.write(struct.pack("<4sII", GLB_MAGIC, 2, total))
        handle.write(struct.pack("<II", len(json_chunk), GLB_JSON_CHUNK))
        handle.write(json_chunk)
        handle.write(rest)
    logger.info("Aligned %s glTF mesh name(s) with GlobalId node names", glb_path.name)


def _resolve_binary(binary: str | None) -> str | None:
    if not binary:
        return None
    candidate = Path(binary).expanduser()
    if candidate.is_file():
        return str(candidate)
    return shutil.which(binary)


def _convert_with_ifcconvert(executable: str, ifc_path: Path, glb_path: Path) -> int:
    glb_path.unlink(missing_ok=True)
    command = [executable, "--use-element-guids", "-q", str(ifc_path), str(glb_path)]
    logger.info("Converting IFC to GLB with IfcConvert: %s", " ".join(command))
    completed = subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            f"IfcConvert exited with {completed.returncode}: "
            f"{(completed.stderr or completed.stdout).strip()[:500]}"
        )
    if not glb_path.is_file() or glb_path.stat().st_size < 20:
        raise RuntimeError("IfcConvert did not produce a GLB file")
    _align_mesh_names_with_nodes(glb_path)
    gltf = parse_glb_json(glb_path)
    return len(glb_node_names(gltf))


def _pad4(data: bytes, pad_byte: bytes = b"\x00") -> bytes:
    remainder = len(data) % 4
    return data if remainder == 0 else data + pad_byte * (4 - remainder)


def _convert_with_python(ifc_path: Path, glb_path: Path) -> int:
    """Pure-Python fallback GLB writer (world metres, Y-up)."""

    ifc = ifcopenshell.open(str(ifc_path))
    elements = list_model_elements(ifc)
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    settings.set("apply-default-materials", False)

    bin_parts: list[bytes] = []
    buffer_offset = 0

    def add_view(raw: bytes, target: int) -> int:
        nonlocal buffer_offset
        view_index = len(buffer_views)
        buffer_views.append(
            {"buffer": 0, "byteOffset": buffer_offset, "byteLength": len(raw), "target": target}
        )
        bin_parts.append(raw)
        buffer_offset += len(raw)
        return view_index

    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []

    iterator = ifcopenshell.geom.iterator(settings, ifc, 1, include=set(elements))
    if iterator.initialize():
        while True:
            shape = iterator.get()
            guid = str(getattr(shape, "guid", "") or f"element-{len(meshes)}")
            vertices = np.asarray(shape.geometry.verts, dtype=np.float32).reshape(-1, 3)
            faces = np.asarray(shape.geometry.faces, dtype=np.uint32).reshape(-1, 3)
            if len(vertices) and len(faces):
                # IFC is Z-up; glTF is Y-up right handed: (x, y, z) -> (x, z, -y).
                positions = np.empty_like(vertices)
                positions[:, 0] = vertices[:, 0]
                positions[:, 1] = vertices[:, 2]
                positions[:, 2] = -vertices[:, 1]

                normals = np.zeros_like(positions)
                triangles = positions[faces]
                face_normals = np.cross(
                    triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
                ).astype(np.float64)
                for corner in range(3):
                    np.add.at(normals, faces[:, corner], face_normals)
                lengths = np.linalg.norm(normals, axis=1, keepdims=True)
                lengths[lengths == 0.0] = 1.0
                normals = (normals / lengths).astype(np.float32)

                indices = faces.astype(np.uint32).reshape(-1)
                pos_view = add_view(positions.tobytes(), 34962)
                nrm_view = add_view(normals.tobytes(), 34962)
                idx_view = add_view(indices.tobytes(), 34963)

                pos_accessor = len(accessors)
                accessors.append(
                    {
                        "bufferView": pos_view,
                        "componentType": 5126,
                        "count": len(positions),
                        "type": "VEC3",
                        "min": [float(v) for v in positions.min(axis=0)],
                        "max": [float(v) for v in positions.max(axis=0)],
                    }
                )
                nrm_accessor = len(accessors)
                accessors.append(
                    {
                        "bufferView": nrm_view,
                        "componentType": 5126,
                        "count": len(normals),
                        "type": "VEC3",
                    }
                )
                idx_accessor = len(accessors)
                accessors.append(
                    {
                        "bufferView": idx_view,
                        "componentType": 5125,
                        "count": len(indices),
                        "type": "SCALAR",
                    }
                )

                mesh_index = len(meshes)
                meshes.append(
                    {
                        "name": guid,
                        "primitives": [
                            {
                                "attributes": {"POSITION": pos_accessor, "NORMAL": nrm_accessor},
                                "indices": idx_accessor,
                                "material": 0,
                                "mode": 4,
                            }
                        ],
                    }
                )
                nodes.append({"name": guid, "mesh": mesh_index})
            if not iterator.next():
                break

    if not nodes:
        raise RuntimeError("IFC model contains no tessellatable geometry for GLB export")

    binary_blob = _pad4(b"".join(bin_parts))
    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "GeoBIM QA Validator (ifcopenshell python fallback)"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": [
            {
                "name": "DefaultElement",
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.72, 0.75, 0.8, 1.0],
                    "metallicFactor": 0.05,
                    "roughnessFactor": 0.8,
                },
            }
        ],
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(binary_blob)}],
    }

    json_chunk = _pad4(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" ")
    total_length = 12 + 8 + len(json_chunk) + 8 + len(binary_blob)
    with glb_path.open("wb") as handle:
        handle.write(struct.pack("<4sII", GLB_MAGIC, 2, total_length))
        handle.write(struct.pack("<II", len(json_chunk), GLB_JSON_CHUNK))
        handle.write(json_chunk)
        handle.write(struct.pack("<II", len(binary_blob), GLB_BIN_CHUNK))
        handle.write(binary_blob)
    return len(nodes)


def convert_ifc_to_glb(
    ifc_path: Path,
    glb_path: Path,
    *,
    binary: str | None = None,
    allow_fallback: bool | None = None,
) -> GlbResult:
    """Convert ``ifc_path`` to a GUID-named GLB at ``glb_path``.

    Tries ``IfcConvert`` first and transparently falls back to the built-in
    Python writer when the binary is unavailable or fails.
    """

    settings = get_settings()
    glb_path = Path(glb_path)
    glb_path.parent.mkdir(parents=True, exist_ok=True)
    executable = _resolve_binary(binary if binary is not None else settings.ifcconvert_bin)
    fallback_allowed = settings.gltf_fallback_enabled if allow_fallback is None else allow_fallback

    errors: list[str] = []
    if executable:
        try:
            node_count = _convert_with_ifcconvert(executable, Path(ifc_path), glb_path)
            return GlbResult(
                converter="IfcConvert", node_count=int(node_count), size_bytes=glb_path.stat().st_size
            )
        except Exception as exc:
            errors.append(f"IfcConvert: {exc}")
            logger.warning("IfcConvert failed (%s); trying Python fallback", exc)

    if not fallback_allowed:
        detail = "; ".join(errors) if errors else "IfcConvert binary not found"
        raise RuntimeError(f"GLB conversion failed: {detail}")

    logger.info("Converting IFC to GLB with pure-Python fallback")
    try:
        node_count = _convert_with_python(Path(ifc_path), glb_path)
    except Exception as exc:
        errors.append(f"python-fallback: {exc}")
        raise RuntimeError(f"GLB conversion failed: {'; '.join(errors)}") from exc
    return GlbResult(
        converter="ifcopenshell-python", node_count=int(node_count), size_bytes=glb_path.stat().st_size
    )


__all__ = [
    "GlbResult",
    "convert_ifc_to_glb",
    "glb_mesh_names",
    "glb_node_names",
    "parse_glb_json",
]
