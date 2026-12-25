"""SYNTHETIC head geometry + camera projection + scripted head motion.

Used for: unit tests with known ground truth, the `synthetic` landmark provider (demo mode without a
model/face) and the sample packages. It is NOT a real person and NOT MediaPipe's canonical model.
Everything produced from it is labelled `synthetic` in scan metadata and exports.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import landmark_map as lm
from .coordinate_transform import euler_to_rotation

_DATA = Path(__file__).resolve().parents[1] / "data" / "synthetic_face_v1.json"

DEFAULT_IRIS_DIAMETER_MM = 11.7


@dataclass(frozen=True)
class CameraModel:
    width: int
    height: int
    focal_px: float | None = None

    @property
    def f(self) -> float:
        return self.focal_px if self.focal_px else 0.85 * max(self.width, self.height)

    def mm_per_unit(self, distance_mm: float) -> float:
        """Ground truth: millimetres per camera_3d unit (= image width) at the face plane."""
        return distance_mm * self.width / self.f


class SyntheticFace:
    """478 landmarks (468 surface + 10 iris) in `face_local_3d`, millimetres."""

    def __init__(self, iris_diameter_mm: float = DEFAULT_IRIS_DIAMETER_MM, scale: float = 1.0):
        raw = json.loads(_DATA.read_text(encoding="utf-8"))
        base = np.asarray(raw["points_mm"], dtype=np.float64) * scale
        self.iris_diameter_mm = iris_diameter_mm * scale
        self.points_mm = self._with_iris(base, self.iris_diameter_mm)

    @staticmethod
    def _with_iris(base: np.ndarray, diameter: float) -> np.ndarray:
        pts = np.zeros((478, 3))
        pts[:468] = base
        r = diameter / 2.0
        for side in ("right", "left"):
            eye = lm.LOOPS[f"{side}_eye"]
            corners = base[[eye[0], eye[8]]]
            centre = base[eye].mean(axis=0)
            centre[:2] = corners.mean(axis=0)[:2]
            centre[2] = base[eye][:, 2].mean() + 1.0
            info = lm.IRIS[side]
            pts[info["center"]] = centre
            for k, idx in enumerate(info["boundary"]):
                ang = k * np.pi / 2.0
                pts[idx] = centre + np.array([r * np.cos(ang), r * np.sin(ang), 0.0])
        return pts

    def project(self, yaw: float = 0.0, pitch: float = 0.0, roll: float = 0.0, *,
                camera: CameraModel, distance_mm: float = 450.0,
                shift: tuple[float, float] = (0.0, 0.0),
                pivot_mm: tuple[float, float, float] = (0.0, -20.0, -60.0),
                noise_px: float = 0.0, rng: np.random.Generator | None = None) -> np.ndarray:
        """Return (478,3) `mediapipe_relative_3d` landmarks (x,y normalised; z relative, smaller = closer)."""
        R = euler_to_rotation(yaw, pitch, roll)
        pivot = np.asarray(pivot_mm, dtype=np.float64)
        p_cam = (self.points_mm - pivot) @ R.T + pivot
        # place pivot on the optical axis at `distance_mm`
        depth = distance_mm - p_cam[:, 2]                      # camera looks along -Z
        f = camera.f
        cx, cy = camera.width / 2.0 + shift[0] * camera.width, camera.height / 2.0 + shift[1] * camera.height
        x_px = cx + f * p_cam[:, 0] / depth
        y_px = cy - f * p_cam[:, 1] / depth
        # MediaPipe-like z: same scale as x, smaller = closer to the camera (only differences matter)
        z_rel = -p_cam[:, 2] * (f / distance_mm) / camera.width
        if noise_px and rng is not None:
            x_px = x_px + rng.normal(0.0, noise_px, size=x_px.shape)
            y_px = y_px + rng.normal(0.0, noise_px, size=y_px.shape)
            z_rel = z_rel + rng.normal(0.0, 1.6 * noise_px / camera.width, size=z_rel.shape)
        return np.column_stack([x_px / camera.width, y_px / camera.height, z_rel])


# ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class HeadScript:
    """Piece-wise smooth head motion: keyframes (t_s, yaw, pitch, roll); loops after the last keyframe."""
    keyframes: tuple[tuple[float, float, float, float], ...]

    @property
    def duration(self) -> float:
        return self.keyframes[-1][0]

    def pose_at(self, t: float) -> tuple[float, float, float]:
        t = t % self.duration
        kf = self.keyframes
        for (t0, *a), (t1, *b) in zip(kf[:-1], kf[1:]):
            if t0 <= t <= t1:
                u = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
                u = u * u * (3 - 2 * u)                      # smoothstep
                return tuple(float(x0 + (x1 - x0) * u) for x0, x1 in zip(a, b))  # type: ignore[return-value]
        return (0.0, 0.0, 0.0)


# One loop of the guided sequence: front, left, right, up, down (generous holds so slow cameras work).
DEFAULT_SCRIPT = HeadScript(keyframes=(
    (0.0, 0, 0, 0), (4.5, 0, 0, 0),
    (5.8, 35, 0, 0), (9.0, 35, 0, 0),
    (10.4, 0, 0, 0), (11.4, 0, 0, 0),
    (12.8, -35, 0, 0), (16.0, -35, 0, 0),
    (17.4, 0, 0, 0), (18.4, 0, 0, 0),
    (19.6, 0, 17, 0), (22.6, 0, 17, 0),
    (24.0, 0, 0, 0), (25.0, 0, 0, 0),
    (26.2, 0, -17, 0), (29.2, 0, -17, 0),
    (30.6, 0, 0, 0), (32.0, 0, 0, 0),
))
