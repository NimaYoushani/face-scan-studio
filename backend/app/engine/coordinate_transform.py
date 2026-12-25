"""Coordinate spaces, conventions and explicit transforms (spec §31).

Spaces (every stored point carries `coordinate_space` + `unit`):

* ``image_normalized``        2D, x right / y DOWN in [0,1] (x by image width, y by image height). No z.
* ``image_pixel``             2D pixels, same orientation.
* ``mediapipe_relative_3d``   raw model output: x,y as above, z "roughly the scale of x", smaller = closer
                              to the camera. unit = ``normalized``. NOT millimetres.
* ``camera_3d``               isotropic, right-handed camera-like frame derived from the raw output:
                              X = viewer's right, Y = up, Z = toward the camera. Units are fractions of the
                              image WIDTH (``relative_unit``), so distances are comparable inside one frame
                              size only. Un-mirrored image assumed (frames are NEVER mirrored before analysis).
* ``face_local_3d``           pose-normalised head frame, right-handed, +Y up, +Z forward (out of the face),
                              +X = the subject's anatomical LEFT (= viewer's right when facing the face).
                              (The v2.0 spec text says "X to the subject's right + Y up + Z forward +
                              right-handed": that combination is left-handed. We keep right-handed / Y up /
                              Z forward, as glTF does, and flip X. See docs/DATA_DICTIONARY.md §2.)
* ``world_3d``                reserved, not produced by the MVP.

Pose angles (degrees): rotation of ``face_local_3d`` relative to ``camera_3d`` as R = Ry(yaw) Rx(-pitch) Rz(roll)
  yaw   > 0  head turned toward the subject's LEFT   (nose moves to the image's right)
  pitch > 0  looking UP
  roll  > 0  counter-clockwise tilt seen in the un-mirrored image (top of head toward the image's left)
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from . import landmark_map as lm

COORDINATE_SPACES = (
    "image_normalized", "image_pixel", "mediapipe_relative_3d", "camera_3d", "face_local_3d", "world_3d",
)
UNITS = ("normalized", "pixel", "relative_unit", "mm", "cm", "m", "ratio", "degree")

CONVENTIONS = {
    "handedness": "right-handed",
    "face_local_3d": {
        "x": "subject's anatomical left (viewer's right when looking at the face)",
        "y": "up",
        "z": "forward, out of the face",
    },
    "camera_3d": {"x": "viewer's right", "y": "up", "z": "toward the camera",
                  "unit": "relative_unit = fraction of image width"},
    "mediapipe_relative_3d": {"x": "image right (normalized by width)", "y": "image down (normalized by height)",
                              "z": "smaller = closer to camera, ~scale of x", "unit": "normalized"},
    "pose_angles": {
        "unit": "degree",
        "yaw": "+ = head turned toward the subject's left",
        "pitch": "+ = looking up",
        "roll": "+ = counter-clockwise tilt in the un-mirrored image",
        "rotation": "R(camera<-face) = Ry(yaw) @ Rx(-pitch) @ Rz(roll)",
    },
    "mirroring": "frames are analysed un-mirrored; mirrored previews are a display-only choice",
}


# ----------------------------------------------------------------------------------------------
def normalized_to_camera_3d(points_rel, width: int, height: int) -> np.ndarray:
    p = np.asarray(points_rel, dtype=np.float64)
    out = np.empty_like(p[:, :3])
    out[:, 0] = p[:, 0] - 0.5
    out[:, 1] = -(p[:, 1] - 0.5) * (height / width)
    out[:, 2] = -p[:, 2] if p.shape[1] > 2 else 0.0
    return out


def camera_3d_to_normalized(points_cam, width: int, height: int) -> np.ndarray:
    p = np.asarray(points_cam, dtype=np.float64)
    out = np.empty_like(p[:, :3])
    out[:, 0] = p[:, 0] + 0.5
    out[:, 1] = 0.5 - p[:, 1] * (width / height)
    out[:, 2] = -p[:, 2]
    return out


# ----------------------------------------------------------------------------------------------
def _rx(a: float) -> np.ndarray:
    c, s = np.cos(a), np.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=np.float64)


def _ry(a: float) -> np.ndarray:
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=np.float64)


def _rz(a: float) -> np.ndarray:
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=np.float64)


def euler_to_rotation(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    """R(camera<-face) = Ry(yaw) @ Rx(-pitch) @ Rz(roll)."""
    y, p, r = np.deg2rad([yaw_deg, pitch_deg, roll_deg])
    return _ry(y) @ _rx(-p) @ _rz(r)


def rotation_to_euler(R: np.ndarray) -> tuple[float, float, float]:
    f = R[:, 2]
    yaw = np.arctan2(f[0], f[2])
    pitch = np.arcsin(np.clip(f[1], -1.0, 1.0))
    rz = (_ry(yaw) @ _rx(-pitch)).T @ R
    roll = np.arctan2(rz[1, 0], rz[0, 0])
    return float(np.rad2deg(yaw)), float(np.rad2deg(pitch)), float(np.rad2deg(roll))


# ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FaceFrame:
    """Head-fixed frame expressed in camera_3d: columns of `rotation` are the face_local axes."""
    rotation: np.ndarray          # (3,3) R(camera<-face)
    origin: np.ndarray            # (3,) midline centroid in camera_3d
    asymmetry_residual: float     # mean |L - mirror(R)| / face width (mirror plane = midsagittal plane)

    def matrix4(self) -> np.ndarray:
        m = np.eye(4)
        m[:3, :3] = self.rotation
        m[:3, 3] = self.origin
        return m


def _raw_axes(P: np.ndarray):
    """x from mirror pairs, y from the midline, z = x cross y.  Returns (R, origin, x, pairs)."""
    pairs_ok = lm.MIRROR_PAIRS[(lm.MIRROR_PAIRS < len(P)).all(axis=1)]
    x = (P[pairs_ok[:, 1]] - P[pairs_ok[:, 0]]).mean(axis=0)
    x /= np.linalg.norm(x)
    mid = P[[i for i in lm.MIDLINE if i < len(P)]]
    k = max(1, len(mid) // 3)
    up0 = mid[:k].mean(axis=0) - mid[-k:].mean(axis=0)
    y = up0 - (up0 @ x) * x
    y /= np.linalg.norm(y)
    z = np.cross(x, y)
    return np.column_stack([x, y, z]), mid.mean(axis=0), x, pairs_ok


@lru_cache(maxsize=1)
def reference_pitch_correction() -> float:
    """Radians about local X that make the reference geometry (synthetic_face_v1) read pitch = 0.

    The midline-based up axis is tilted by the nose/forehead profile (about -14 deg for the reference head);
    without this fixed correction a person looking straight at the camera would read as 'looking down'.
    Yaw/roll need no such correction (the mirror-pair X axis is symmetric by construction).
    """
    from .synthetic_face import SyntheticFace          # late import: avoids a circular import at load time

    R0 = _raw_axes(SyntheticFace().points_mm)[0]
    _, pitch0, _ = rotation_to_euler(R0)
    return float(np.deg2rad(pitch0))


def face_frame(points_cam: np.ndarray) -> FaceFrame:
    """Build the head frame from the landmarks themselves (no external template, no MediaPipe matrix).

    X axis: mean of (subject-left - subject-right) over the mirror pairs (points to the viewer's right).
    Y axis: upper midline -> lower midline, orthogonalised against X.   Z = X x Y (forward).
    A fixed rotation about X (reference_pitch_correction) defines pitch zero = the reference head.
    """
    P = np.asarray(points_cam, dtype=np.float64)
    R_raw, origin, x, pairs_ok = _raw_axes(P)
    R = R_raw @ _rx(reference_pitch_correction())

    # asymmetry residual relative to the midsagittal plane (normal = x, through origin)
    right, left = P[pairs_ok[:, 0]], P[pairs_ok[:, 1]]
    mirrored = right - 2.0 * ((right - origin) @ x)[:, None] * x[None, :]
    width = np.linalg.norm(P[lm.SEMANTIC["left_face_edge"]] - P[lm.SEMANTIC["right_face_edge"]])
    residual = float(np.linalg.norm(left - mirrored, axis=1).mean() / max(width, 1e-9))
    return FaceFrame(rotation=R, origin=origin, asymmetry_residual=residual)


def to_face_local(points_cam: np.ndarray, frame: FaceFrame) -> np.ndarray:
    return (np.asarray(points_cam, dtype=np.float64) - frame.origin) @ frame.rotation


def from_face_local(points_local: np.ndarray, frame: FaceFrame) -> np.ndarray:
    return np.asarray(points_local, dtype=np.float64) @ frame.rotation.T + frame.origin
