"""Approximate multi-view landmark fusion (spec §6.5, v2.0 "approximate model").

Each selected frame is moved into its own head frame (`face_local_3d`, see coordinate_transform), scale-normalised
with a rotation-invariant reference, rigidly aligned onto the front view with visibility weights, then averaged.

* weight(view v, landmark i) = clamp(cos(angle between the surface normal and the direction to the camera), 0, 1)^2
  * candidate score  -> landmarks facing away from the camera in a view get ~0 weight there.
* The result is a *landmark-based approximation*, not a photogrammetric reconstruction: systematic z error of the
  landmark model is NOT removed by averaging (documented in DATA_DICTIONARY.md).
* Unit of the fused geometry: `relative_unit` = distance between landmarks 234 and 454 of the fused model (face width = 1).
* `sigma` is the weighted spread of a landmark across the contributing frames/views (relative units); it is NaN when
  fewer than two effective samples exist (unknown, never invented).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import landmark_map as lm
from .coordinate_transform import face_frame, normalized_to_camera_3d, to_face_local
from .scan_controller import Candidate

SIGMA_REF = 0.05            # confidence = 1 - sigma/SIGMA_REF  (5 % of the face width ~ 7 mm -> confidence 0); starting point
MIN_VISIBLE_WEIGHT = 0.15
MAX_ALIGN_ROTATION_DEG = 25.0
FACE_WIDTH_PAIR = (lm.SEMANTIC["right_face_edge"], lm.SEMANTIC["left_face_edge"])


class FusionError(RuntimeError):
    pass


@dataclass
class FusedModel:
    points: np.ndarray                  # (N,3) face_local_3d, relative units (face width = 1)
    sigma: np.ndarray                   # (N,) relative units, NaN = unknown
    confidence: np.ndarray              # (N,) 0..1, NaN = unknown
    weight_sum: np.ndarray              # (N,)
    visible: np.ndarray                 # (N,) bool
    frame_ids: list[int]
    stages_used: list[str]
    views: list[dict] = field(default_factory=list)
    advisory_flags: list[str] = field(default_factory=list)
    scale_reference: str = "face_width(234-454)=1"

    @property
    def n_points(self) -> int:
        return len(self.points)


def vertex_normals(points: np.ndarray) -> np.ndarray:
    """Area-weighted vertex normals for the first 468 mesh vertices (outward = toward +Z for a frontal face)."""
    P = points[:lm.MESH_VERTEX_COUNT]
    T = lm.TRIANGLES
    fn = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    vn = np.zeros_like(P)
    for k in range(3):
        np.add.at(vn, T[:, k], fn)
    return vn / np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)


def _normals_all(local: np.ndarray) -> np.ndarray:
    vn = vertex_normals(local)
    if len(local) <= lm.MESH_VERTEX_COUNT:
        return vn
    out = np.zeros((len(local), 3))
    out[:lm.MESH_VERTEX_COUNT] = vn
    for side in ("right", "left"):
        eye = np.mean(vn[lm.LOOPS[f"{side}_eye"]], axis=0)
        eye /= max(np.linalg.norm(eye), 1e-12)
        idx = [lm.IRIS[side]["center"], *lm.IRIS[side]["boundary"]]
        for i in idx:
            if i < len(local):
                out[i] = eye
    return out


def kabsch(src: np.ndarray, dst: np.ndarray, w: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Weighted rigid transform (R, t) minimising sum w |R src + t - dst|^2 (row-vector use: src @ R.T + t)."""
    w = w / max(w.sum(), 1e-12)
    mu_s, mu_d = (w[:, None] * src).sum(0), (w[:, None] * dst).sum(0)
    H = ((src - mu_s) * w[:, None]).T @ (dst - mu_d)
    U, _, Vt = np.linalg.svd(H)
    d = np.sign(np.linalg.det(Vt.T @ U.T)) or 1.0
    R = Vt.T @ np.diag([1.0, 1.0, d]) @ U.T
    return R, mu_d - R @ mu_s


def _rotation_angle_deg(R: np.ndarray) -> float:
    return float(np.degrees(np.arccos(np.clip((np.trace(R) - 1.0) / 2.0, -1.0, 1.0))))


@dataclass
class _View:
    cand: Candidate
    local: np.ndarray                   # (N,3) normalised own-frame points
    weight: np.ndarray                  # (N,)


def _prepare(c: Candidate) -> _View:
    w_px, h_px = c.image_size
    cam = normalized_to_camera_3d(c.points, w_px, h_px)
    fr = face_frame(cam)
    local = to_face_local(cam, fr)
    mesh = local[:lm.MESH_VERTEX_COUNT]
    radius = float(np.sqrt(np.mean(np.sum((mesh - mesh.mean(axis=0)) ** 2, axis=1))))
    if not np.isfinite(radius) or radius <= 1e-9:
        raise FusionError("degenerate landmark set")
    local = local / radius
    d_cam = fr.rotation[2, :]                           # camera +Z (toward the camera) expressed in the head frame
    cos = _normals_all(local) @ d_cam
    cos = np.where(cos < 0.1, 0.0, np.clip(cos, 0.0, 1.0))
    return _View(c, local, (cos ** 2) * max(c.score, 0.05))


def fuse(candidates: list[Candidate]) -> FusedModel:
    if not candidates:
        raise FusionError("no candidate frames to fuse")
    views = [_prepare(c) for c in candidates]
    front = [v for v in views if v.cand.stage == "front"]
    ref_view = max(front or views, key=lambda v: v.cand.score)
    n = len(ref_view.local)
    views = [v for v in views if len(v.local) == n]

    ref_pts = ref_view.local.copy()
    aligned: dict[int, np.ndarray] = {}
    info: dict[int, dict] = {}
    for _ in range(2):                                  # pass 2 re-aligns onto the pass-1 average
        ref_w = ref_view.weight
        for k, v in enumerate(views):
            if v is ref_view and _ == 0:
                aligned[k], info[k] = v.local, {"aligned": True, "rotation_deg": 0.0}
                continue
            w = np.sqrt(v.weight * np.maximum(ref_w, 0.05)) + 1e-6
            R, t = kabsch(v.local, ref_pts, w)
            ang = _rotation_angle_deg(R)
            if ang > MAX_ALIGN_ROTATION_DEG:
                aligned.pop(k, None)
                info[k] = {"aligned": False, "rotation_deg": ang}
                continue
            aligned[k], info[k] = v.local @ R.T + t, {"aligned": True, "rotation_deg": ang}
        ok = [k for k in aligned]
        W = np.stack([views[k].weight for k in ok])                 # (V,N)
        X = np.stack([aligned[k] for k in ok])                      # (V,N,3)
        wsum = W.sum(axis=0)
        mean = (W[:, :, None] * X).sum(axis=0) / np.maximum(wsum[:, None], 1e-12)
        ref_pts = np.where((wsum >= MIN_VISIBLE_WEIGHT)[:, None], mean, ref_view.local)

    # fused statistics ------------------------------------------------------------------------
    visible = wsum >= MIN_VISIBLE_WEIGHT
    fused = np.where(visible[:, None], mean, ref_view.local)
    w2 = (W ** 2).sum(axis=0)
    n_eff = np.where(w2 > 0, wsum ** 2 / np.maximum(w2, 1e-12), 0.0)
    var = (W * ((X - fused[None]) ** 2).sum(axis=2)).sum(axis=0) / np.maximum(wsum, 1e-12)
    sigma = np.where(visible & (n_eff >= 2.0), np.sqrt(var * n_eff / np.maximum(n_eff - 1.0, 1e-12)), np.nan)

    right, left = FACE_WIDTH_PAIR
    fw = float(np.linalg.norm(fused[left] - fused[right]))
    if not np.isfinite(fw) or fw <= 1e-9:
        raise FusionError("face width reference is degenerate")
    fused, sigma = fused / fw, sigma / fw
    confidence = np.where(np.isnan(sigma), np.nan, np.clip(1.0 - sigma / SIGMA_REF, 0.0, 1.0))

    rms = {}
    for row, k in enumerate(ok):
        dev = np.linalg.norm(X[row] / fw - fused, axis=1)
        wv = W[row]
        rms[k] = float(np.sqrt((wv * dev ** 2).sum() / max(wv.sum(), 1e-12)))
    per_view = []
    for k, v in enumerate(views):
        c = v.cand
        per_view.append({"stage": c.stage, "frame_id": c.frame_id, "score": round(c.score, 4),
                         "pose": c.pose.as_dict(), "used_in_fusion": k in rms,
                         "rms_deviation_to_fused": rms.get(k), "mean_visibility_weight": float(v.weight.mean()),
                         **info.get(k, {"aligned": False, "rotation_deg": None})})
    used = [views[k].cand for k in ok]
    flags = sorted({w.code for c in used for w in c.quality.warnings if w.severity == "advisory"})
    return FusedModel(points=fused, sigma=sigma, confidence=confidence, weight_sum=wsum, visible=visible,
                      frame_ids=[c.frame_id for c in used], stages_used=sorted({c.stage for c in used}),
                      views=per_view, advisory_flags=flags)


def view_consistency(model: FusedModel, limit: float = 0.05) -> float | None:
    """multi_view_consistency = 1 - clamp(median per-view RMS deviation / 0.05 face widths); None for < 2 views."""
    rms = [v["rms_deviation_to_fused"] for v in model.views if v["used_in_fusion"] and v["rms_deviation_to_fused"] is not None]
    if len({v["stage"] for v in model.views if v["used_in_fusion"]}) < 2 or len(rms) < 2:
        return None
    return float(np.clip(1.0 - np.median(rms) / limit, 0.0, 1.0))
