"""raw -> semantic -> derived landmark layers (spec §31.4 / §35.2: the three layers are kept separate).

* raw      : exact model output of the selected frames (mediapipe_relative_3d, unit normalized).
* fused    : pose-normalised multi-view average (face_local_3d, relative_unit).
* semantic : named anatomical-ish landmarks mapped through ONE versioned table (landmark_map.SEMANTIC).
* derived  : points computed from semantic ones (midpoints), with the formula and inputs recorded.
Each semantic/derived entry carries its own `coordinate_space` and `unit`; array layers declare them once for all rows.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from ..version import MAPPING_VERSION, SCHEMA_VERSIONS
from . import landmark_map as lm
from .calibration import CalibrationProfile
from .face_landmarker import ModelInfo
from .fusion import FusedModel
from .scan_controller import Candidate

REL_SPACE, REL_UNIT = "face_local_3d", "relative_unit"
MIN_CONFIDENCE = 0.5

DERIVED_DEFS: list[tuple[str, tuple[str, ...], str]] = [
    ("right_eye_center", ("right_eye_outer", "right_eye_inner"), "مرکز چشم راست (میانهٔ دو گوشه)"),
    ("left_eye_center", ("left_eye_outer", "left_eye_inner"), "مرکز چشم چپ (میانهٔ دو گوشه)"),
    ("eye_line_midpoint", ("right_eye_center", "left_eye_center"), "میانهٔ خط چشم‌ها"),
    ("brow_line_midpoint", ("right_brow_inner", "left_brow_inner"), "میانهٔ خط ابروها (انتهای داخلی)"),
    ("mouth_center", ("right_mouth_corner", "left_mouth_corner"), "مرکز دهان (میانهٔ دو گوشه)"),
]


class Resolved:
    """Position / sigma / confidence / visibility of a named landmark in the fused model."""

    def __init__(self, position, sigma, confidence, visible, status, source):
        self.position, self.sigma, self.confidence = position, sigma, confidence
        self.visible, self.status, self.source = visible, status, source


def resolve_all(model: FusedModel, min_confidence: float = MIN_CONFIDENCE) -> dict[str, Resolved]:
    out: dict[str, Resolved] = {}
    for name, idx in lm.SEMANTIC.items():
        if idx >= model.n_points:
            out[name] = Resolved(None, None, None, False, "not_available", "semantic")
            continue
        if not model.visible[idx]:
            out[name] = Resolved(None, None, None, False, "not_visible", "semantic")
            continue
        conf = None if np.isnan(model.confidence[idx]) else float(model.confidence[idx])
        sig = None if np.isnan(model.sigma[idx]) else float(model.sigma[idx])
        status = "low_confidence" if conf is not None and conf < min_confidence else "available"
        out[name] = Resolved(model.points[idx].copy(), sig, conf, True, status, "semantic")
    for name, inputs, _ in DERIVED_DEFS:
        parts = [out[i] for i in inputs]
        if not all(p.visible for p in parts):
            out[name] = Resolved(None, None, None, False, "not_visible", "derived")
            continue
        pos = np.mean([p.position for p in parts], axis=0)
        sigs = [p.sigma for p in parts]
        sig = None if any(s is None for s in sigs) else float(np.sqrt(np.sum(np.square(sigs))) / len(sigs))
        confs = [p.confidence for p in parts]
        conf = None if any(c is None for c in confs) else float(min(confs))
        status = "low_confidence" if conf is not None and conf < min_confidence else "available"
        out[name] = Resolved(pos, sig, conf, True, status, "derived")
    return out


def _metric_block(res: Resolved, cal: CalibrationProfile) -> Optional[dict]:
    if not cal.is_metric or res.position is None:
        return None
    return {"coordinate_space": REL_SPACE, "unit": "mm", "value": (res.position * cal.mm_per_relative_unit).tolist(),
            "status": "estimated" if cal.status != "validated_metric" else "available",
            "calibration_profile_id": cal.id,
            "scale_relative_uncertainty": cal.relative_uncertainty,
            "sigma_mm": None if res.sigma is None else res.sigma * cal.mm_per_relative_unit}


def semantic_entries(model: FusedModel, cal: CalibrationProfile, resolved: dict[str, Resolved]) -> list[dict]:
    out = []
    for name, idx in lm.SEMANTIC.items():
        r = resolved[name]
        out.append({
            "id": name, "name": name, "name_fa": lm.SEMANTIC_NAMES_FA.get(name), "index": idx,
            "region": lm.region_of(idx), "coordinate_space": REL_SPACE, "unit": REL_UNIT,
            "position": None if r.position is None else r.position.tolist(),
            "sigma": r.sigma, "confidence": r.confidence, "status": r.status,
            "source": "model_landmark_fused", "mapping_version": MAPPING_VERSION,
            "position_mm": _metric_block(r, cal),
        })
    return out


def derived_entries(cal: CalibrationProfile, resolved: dict[str, Resolved]) -> list[dict]:
    out = []
    for name, inputs, name_fa in DERIVED_DEFS:
        r = resolved[name]
        out.append({
            "id": name, "name": name, "name_fa": name_fa, "derivation": "midpoint",
            "formula": f"midpoint({', '.join(inputs)})", "input_landmark_ids": list(inputs),
            "coordinate_space": REL_SPACE, "unit": REL_UNIT,
            "position": None if r.position is None else r.position.tolist(),
            "sigma": r.sigma, "confidence": r.confidence, "status": r.status,
            "source": "derived", "mapping_version": MAPPING_VERSION,
            "position_mm": _metric_block(r, cal),
        })
    return out


def landmarks_document(scan_id: str, model_info: ModelInfo, candidates: list[Candidate], fused: FusedModel,
                       cal: CalibrationProfile, resolved: dict[str, Resolved]) -> dict:
    frames = []
    for c in sorted(candidates, key=lambda c: (c.stage, c.frame_id)):
        frames.append({"frame_id": c.frame_id, "stage": c.stage, "pose": c.pose.as_dict(),
                       "image_size": {"width": c.image_size[0], "height": c.image_size[1]},
                       "quality_status": c.quality.status, "received_at": c.received_at,
                       "points": c.points.tolist()})
    return {
        "schema_version": SCHEMA_VERSIONS["landmarks"], "scan_id": scan_id, "mapping_version": MAPPING_VERSION,
        "landmark_count": int(fused.n_points), "mesh_vertex_count": lm.MESH_VERTEX_COUNT,
        "naming_note": "left/right = the subject's anatomical side (MediaPipe convention)",
        "model": model_info.as_dict(),
        "layers": {
            "raw": {"coordinate_space": "mediapipe_relative_3d", "unit": "normalized", "source": "model_output",
                    "axes": "x right, y down (image fractions); z relative, smaller = closer to the camera",
                    "frames": frames},
            "fused": {"coordinate_space": REL_SPACE, "unit": REL_UNIT, "source": "fused_multi_view",
                      "scale_reference": fused.scale_reference, "frame_ids": fused.frame_ids,
                      "axes": "x = subject's left (viewer's right), y up, z forward; right-handed",
                      "points": fused.points.tolist(), "sigma": fused.sigma.tolist(),
                      "confidence": fused.confidence.tolist(), "visible": fused.visible.tolist(),
                      "views": fused.views},
            "semantic": semantic_entries(fused, cal, resolved),
            "derived": derived_entries(cal, resolved),
        },
    }
