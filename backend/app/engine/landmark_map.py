"""Central landmark map (spec §9 / §31.4): ONE place that knows MediaPipe indices.

* Topology (triangles, loops, mirror pairs) is generated from the installed MediaPipe package by
  scripts/gen_landmark_data.py -> data/face_topology.json (checked by tests/test_topology_data.py).
* Semantic names -> indices are hand-defined below, versioned by MAPPING_VERSION.

Naming: "left"/"right" = the SUBJECT's anatomical side (MediaPipe convention). In an un-mirrored camera
image the subject's right side appears on the image's LEFT.

The code never assumes exactly 478 points: the real count comes from the model output
(`len(points)`); helpers below take the indices they need and callers check availability.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ..version import MAPPING_VERSION  # noqa: F401  (re-exported)

_TOPO_PATH = Path(__file__).resolve().parents[1] / "data" / "face_topology.json"
_TOPO = json.loads(_TOPO_PATH.read_text(encoding="utf-8"))

MESH_VERTEX_COUNT: int = _TOPO["mesh_vertex_count"]          # 468: surface mesh vertices
EXPECTED_LANDMARK_COUNT: int = _TOPO["landmark_count"]       # 478 for the iris-enabled model (informational)
MEDIAPIPE_VERSION_AT_GENERATION: str = _TOPO["mediapipe_version"]

# Triangles are CCW when seen from the front (+Z of face_local_3d, +X = viewer's right).
TRIANGLES = np.asarray(_TOPO["triangles"], dtype=np.int32)
MIRROR_PAIRS = np.asarray(_TOPO["mirror_pairs"], dtype=np.int32)   # (subject_right, subject_left)
MIRROR_RIGHT = MIRROR_PAIRS[:, 0]
MIRROR_LEFT = MIRROR_PAIRS[:, 1]
CONNECTIONS = {k: np.asarray(v, dtype=np.int32) for k, v in _TOPO["connections"].items()}
LOOPS = {k: list(v) for k, v in _TOPO["loops"].items()}
CHAINS = {k: list(v) for k, v in _TOPO["chains"].items()}
IRIS = _TOPO["iris"]

# Points lying (approximately) on the facial midline, top -> bottom. Used for the symmetry plane / up axis.
MIDLINE = (10, 168, 6, 197, 195, 5, 4, 1, 2, 0, 13, 14, 17, 18, 200, 199, 175, 152)

SEMANTIC: dict[str, int] = {
    # eyes
    "right_eye_outer": 33, "right_eye_inner": 133, "left_eye_inner": 362, "left_eye_outer": 263,
    "right_eye_upper": 159, "right_eye_lower": 145, "left_eye_upper": 386, "left_eye_lower": 374,
    "right_iris_center": 468, "left_iris_center": 473,
    # eyebrows
    "right_brow_outer": 70, "right_brow_inner": 107, "left_brow_inner": 336, "left_brow_outer": 300,
    # nose
    "nasal_root": 168, "nose_bridge": 6, "nose_tip": 1, "subnasale": 2,
    "right_nose_alar": 129, "left_nose_alar": 358,
    # mouth
    "right_mouth_corner": 61, "left_mouth_corner": 291,
    "upper_lip_center": 0, "lower_lip_center": 17,
    "upper_lip_inner_center": 13, "lower_lip_inner_center": 14,
    # face contour
    "forehead_top": 10, "chin_bottom": 152,
    "right_face_edge": 234, "left_face_edge": 454,
    "right_cheek": 93, "left_cheek": 323,
    "right_jaw": 58, "left_jaw": 288,
}

SEMANTIC_NAMES_FA: dict[str, str] = {
    "right_eye_outer": "گوشهٔ خارجی چشم راست", "right_eye_inner": "گوشهٔ داخلی چشم راست",
    "left_eye_inner": "گوشهٔ داخلی چشم چپ", "left_eye_outer": "گوشهٔ خارجی چشم چپ",
    "right_eye_upper": "پلک بالای چشم راست", "right_eye_lower": "پلک پایین چشم راست",
    "left_eye_upper": "پلک بالای چشم چپ", "left_eye_lower": "پلک پایین چشم چپ",
    "right_iris_center": "مرکز عنبیهٔ راست", "left_iris_center": "مرکز عنبیهٔ چپ",
    "right_brow_outer": "ابروی راست - انتهای خارجی", "right_brow_inner": "ابروی راست - انتهای داخلی",
    "left_brow_inner": "ابروی چپ - انتهای داخلی", "left_brow_outer": "ابروی چپ - انتهای خارجی",
    "nasal_root": "ریشهٔ بینی", "nose_bridge": "پل بینی", "nose_tip": "نوک بینی", "subnasale": "زیر بینی",
    "right_nose_alar": "بال بینی راست", "left_nose_alar": "بال بینی چپ",
    "right_mouth_corner": "گوشهٔ دهان راست", "left_mouth_corner": "گوشهٔ دهان چپ",
    "upper_lip_center": "مرکز لب بالا", "lower_lip_center": "مرکز لب پایین",
    "upper_lip_inner_center": "مرکز داخلی لب بالا", "lower_lip_inner_center": "مرکز داخلی لب پایین",
    "forehead_top": "بالای پیشانی (مرز مش)", "chin_bottom": "پایین چانه",
    "right_face_edge": "لبهٔ صورت راست", "left_face_edge": "لبهٔ صورت چپ",
    "right_cheek": "گونهٔ راست (کانتور)", "left_cheek": "گونهٔ چپ (کانتور)",
    "right_jaw": "فک راست", "left_jaw": "فک چپ",
}

REGION_FA = {
    "face_oval": "کانتور صورت", "lips": "لب‌ها", "right_eye": "چشم راست", "left_eye": "چشم چپ",
    "right_eyebrow": "ابروی راست", "left_eyebrow": "ابروی چپ", "right_iris": "عنبیهٔ راست",
    "left_iris": "عنبیهٔ چپ", "nose": "بینی", "face_surface": "سطح صورت",
}


def semantic_index(name: str) -> int:
    return SEMANTIC[name]


def semantic_name_of(index: int) -> str | None:
    return _INDEX_TO_SEMANTIC.get(int(index))


_INDEX_TO_SEMANTIC = {v: k for k, v in SEMANTIC.items()}


def _build_regions() -> list[str]:
    n = EXPECTED_LANDMARK_COUNT
    region = ["face_surface"] * n
    nose_vertices = {int(v) for e in CONNECTIONS["nose"] for v in e}
    for v in nose_vertices:
        region[v] = "nose"
    for v in LOOPS["face_oval"]:
        region[v] = "face_oval"
    for name in ("lips_outer", "lips_inner"):
        for v in LOOPS[name]:
            region[v] = "lips"
    for side in ("right", "left"):
        for part in ("upper", "lower"):
            for v in CHAINS[f"{side}_brow_{part}"]:
                region[v] = f"{side}_eyebrow"
        for v in LOOPS[f"{side}_eye"]:
            region[v] = f"{side}_eye"
        region[IRIS[side]["center"]] = f"{side}_iris"
        for v in IRIS[side]["boundary"]:
            region[v] = f"{side}_iris"
    return region


REGIONS: list[str] = _build_regions()


def region_of(index: int) -> str:
    i = int(index)
    return REGIONS[i] if 0 <= i < len(REGIONS) else "face_surface"


def unique_edges() -> np.ndarray:
    """Undirected mesh edges (for wireframe drawing), derived from TRIANGLES."""
    e = np.concatenate([TRIANGLES[:, [0, 1]], TRIANGLES[:, [1, 2]], TRIANGLES[:, [2, 0]]])
    e = np.sort(e, axis=1)
    return np.unique(e, axis=0)


def drawing_groups() -> dict[str, list[list[int]]]:
    """Connection groups for overlays (also exported to the frontend by scripts/gen_frontend_data.py)."""
    groups = {
        "face_oval": CONNECTIONS["face_oval"].tolist(),
        "lips": CONNECTIONS["lips"].tolist(),
        "right_eye": CONNECTIONS["right_eye"].tolist(),
        "left_eye": CONNECTIONS["left_eye"].tolist(),
        "right_eyebrow": CONNECTIONS["right_eyebrow"].tolist(),
        "left_eyebrow": CONNECTIONS["left_eyebrow"].tolist(),
        "right_iris": CONNECTIONS["right_iris"].tolist(),
        "left_iris": CONNECTIONS["left_iris"].tolist(),
        "nose": CONNECTIONS["nose"].tolist(),
    }
    return groups
