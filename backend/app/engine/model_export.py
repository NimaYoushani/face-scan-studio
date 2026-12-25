"""GLB (glTF 2.0 binary) and PLY writers for the APPROXIMATE landmark mesh (spec §6.5, §30).

Conventions (documented in docs/DATA_DICTIONARY.md):
  * Axes = face_local_3d: +X subject's left (viewer's right), +Y up, +Z forward; right-handed - identical to glTF's
    own convention (a model "looks" toward +Z), so no axis conversion is needed.
  * Triangles are counter-clockwise seen from the front (glTF front-face winding).
  * GLB must be in METRES. Uncalibrated scans have no metric scale: the model then uses `relative_unit`
    (face width = 1) and says so in asset.extras (`metric: false`) - it is NOT a 1 m wide real face.
    Metric-calibrated scans are scaled mm -> m (`metric: true`, `calibration_profile_id`).
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..version import APP_NAME, APP_VERSION
from . import landmark_map as lm
from .fusion import vertex_normals

GLB_MAGIC, GLB_VERSION = 0x46546C67, 2
CHUNK_JSON, CHUNK_BIN = 0x4E4F534A, 0x004E4942
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
FLOAT, UNSIGNED_BYTE, UNSIGNED_SHORT = 5126, 5121, 5123


@dataclass
class MeshArrays:
    vertices: np.ndarray        # (468,3) float32
    normals: np.ndarray         # (468,3) float32
    colors: np.ndarray          # (468,4) uint8 RGBA
    indices: np.ndarray         # (F,3) uint32
    all_points: np.ndarray      # (N,3) float32 - includes the iris points (PLY)
    confidence: np.ndarray      # (N,) float32, -1 = unknown


def confidence_colors(conf: np.ndarray) -> np.ndarray:
    """RGB per landmark: light neutral for high confidence -> orange/red for low; mid-grey when unknown."""
    c = np.asarray(conf, dtype=np.float64)
    rgb = np.empty((len(c), 3), np.uint8)
    hi, lo, unk = np.array([205, 210, 220]), np.array([226, 92, 52]), np.array([160, 160, 160])
    for i, v in enumerate(c):
        rgb[i] = unk if not np.isfinite(v) else (lo + (hi - lo) * float(np.clip(v, 0.0, 1.0))).round()
    return rgb


def build_mesh_arrays(points: np.ndarray, confidence: np.ndarray, *, scale: float = 1.0) -> MeshArrays:
    pts = np.asarray(points, dtype=np.float64) * scale
    verts = pts[:lm.MESH_VERTEX_COUNT]
    normals = vertex_normals(verts)
    rgb = confidence_colors(confidence[:lm.MESH_VERTEX_COUNT])
    colors = np.concatenate([rgb, np.full((len(rgb), 1), 255, np.uint8)], axis=1)
    conf = np.where(np.isfinite(confidence), confidence, -1.0)
    return MeshArrays(verts.astype("<f4"), normals.astype("<f4"), colors, lm.TRIANGLES.astype("<u4"),
                      pts.astype("<f4"), conf.astype("<f4"))


def _pad4(b: bytes, fill: bytes) -> bytes:
    return b + fill * ((-len(b)) % 4)


def glb_bytes(mesh: MeshArrays, *, extras: dict, name: str = "face_model") -> bytes:
    pos, nrm, col = mesh.vertices.tobytes(), mesh.normals.tobytes(), mesh.colors.tobytes()
    idx = mesh.indices.astype("<u2").reshape(-1).tobytes() if len(mesh.vertices) < 65535 else mesh.indices.reshape(-1).tobytes()
    idx_type = UNSIGNED_SHORT if len(mesh.vertices) < 65535 else 5125
    blobs, views = [], []
    offset = 0
    for data, target in ((pos, ARRAY_BUFFER), (nrm, ARRAY_BUFFER), (col, ARRAY_BUFFER), (idx, ELEMENT_ARRAY_BUFFER)):
        padded = _pad4(data, b"\x00")
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        blobs.append(padded)
        offset += len(padded)
    binary = b"".join(blobs)
    n = len(mesh.vertices)
    doc = {
        "asset": {"version": "2.0", "generator": f"{APP_NAME} {APP_VERSION}", "extras": extras},
        "scene": 0, "scenes": [{"name": "scene", "nodes": [0]}],
        "nodes": [{"name": name, "mesh": 0}],
        "meshes": [{"name": name, "primitives": [{
            "attributes": {"POSITION": 0, "NORMAL": 1, "COLOR_0": 2}, "indices": 3, "material": 0, "mode": 4}]}],
        "materials": [{"name": "approximate_face", "doubleSided": True, "pbrMetallicRoughness": {
            "baseColorFactor": [1.0, 1.0, 1.0, 1.0], "metallicFactor": 0.0, "roughnessFactor": 0.9}}],
        "accessors": [
            {"bufferView": 0, "componentType": FLOAT, "count": n, "type": "VEC3",
             "min": mesh.vertices.min(axis=0).astype(float).tolist(), "max": mesh.vertices.max(axis=0).astype(float).tolist()},
            {"bufferView": 1, "componentType": FLOAT, "count": n, "type": "VEC3"},
            {"bufferView": 2, "componentType": UNSIGNED_BYTE, "normalized": True, "count": n, "type": "VEC4"},
            {"bufferView": 3, "componentType": idx_type, "count": int(mesh.indices.size), "type": "SCALAR"}],
        "bufferViews": views, "buffers": [{"byteLength": len(binary)}],
    }
    js = _pad4(json.dumps(doc, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii"), b" ")
    total = 12 + 8 + len(js) + 8 + len(binary)
    return (struct.pack("<III", GLB_MAGIC, GLB_VERSION, total)
            + struct.pack("<II", len(js), CHUNK_JSON) + js
            + struct.pack("<II", len(binary), CHUNK_BIN) + binary)


def glb_extras(*, scan_id: str, metric: bool, calibration_profile_id: Optional[str], synthetic: bool,
               calibration_status: str) -> dict:
    return {
        "scan_id": scan_id, "approximate": True, "synthetic": synthetic,
        "coordinate_space": "face_local_3d", "axes": "X=subject_left(viewer_right) Y=up Z=forward, right-handed",
        "unit": "m" if metric else "relative_unit", "metric": metric,
        "unit_note": ("metres, estimated from an experimental calibration; see calibration.json" if metric else
                      "NOT metric: 1.0 = face width of this model; the size is arbitrary and not a real distance"),
        "calibration_status": calibration_status, "calibration_profile_id": calibration_profile_id,
        "triangle_winding": "counter-clockwise from the front", "vertex_order": "MediaPipe landmark index 0..467",
        "vertex_colors": "COLOR_0 = landmark confidence (light = high, orange/red = low, grey = unknown)",
        "disclaimer": "Approximate landmark-based surface; not a photogrammetric or medical-grade scan.",
    }


def ply_bytes(mesh: MeshArrays, *, scan_id: str, unit: str, metric: bool, synthetic: bool) -> bytes:
    n, f = len(mesh.all_points), len(mesh.indices)
    header = "\n".join([
        "ply", "format binary_little_endian 1.0",
        f"comment {APP_NAME} geometry export (approximate landmark model)",
        f"comment scan_id {scan_id}",
        "comment coordinate_space face_local_3d",
        "comment axes X=subject_left(viewer_right) Y=up Z=forward right-handed",
        f"comment unit {unit}", f"comment metric {str(metric).lower()}", "comment approximate true",
        f"comment synthetic {str(synthetic).lower()}",
        "comment vertex_order landmark index: 0..467 mesh vertices, 468..477 iris landmarks (no faces)",
        "comment confidence 0..1 (-1 = unknown); red/green/blue encode the same confidence",
        "comment face_winding counter-clockwise from the front",
        f"element vertex {n}", "property float x", "property float y", "property float z",
        "property float nx", "property float ny", "property float nz",
        "property uchar red", "property uchar green", "property uchar blue", "property float confidence",
        f"element face {f}", "property list uchar int vertex_indices", "end_header", ""]).encode("ascii")
    vdt = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("nx", "<f4"), ("ny", "<f4"), ("nz", "<f4"),
                    ("r", "u1"), ("g", "u1"), ("b", "u1"), ("c", "<f4")])
    v = np.zeros(n, vdt)
    v["x"], v["y"], v["z"] = mesh.all_points[:, 0], mesh.all_points[:, 1], mesh.all_points[:, 2]
    m = len(mesh.normals)
    v["nx"][:m], v["ny"][:m], v["nz"][:m] = mesh.normals[:, 0], mesh.normals[:, 1], mesh.normals[:, 2]
    rgb = confidence_colors(np.where(mesh.confidence >= 0, mesh.confidence, np.nan))
    v["r"], v["g"], v["b"], v["c"] = rgb[:, 0], rgb[:, 1], rgb[:, 2], mesh.confidence
    fdt = np.dtype([("n", "u1"), ("a", "<i4"), ("b", "<i4"), ("c", "<i4")])
    fa = np.zeros(f, fdt)
    fa["n"] = 3
    fa["a"], fa["b"], fa["c"] = mesh.indices[:, 0], mesh.indices[:, 1], mesh.indices[:, 2]
    return header + v.tobytes() + fa.tobytes()
