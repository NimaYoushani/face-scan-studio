"""Head pose (yaw/pitch/roll) from landmarks only.

Why not MediaPipe's facial transformation matrix? Its axis conventions cannot be verified offline and a
silent sign flip would make the guided scan ask users to turn the wrong way. The landmark-based frame is
deterministic, template-free and verified against synthetic geometry with known rotations
(tests/test_pose_estimator.py). The matrix, when the model provides it, is stored only as provenance.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .coordinate_transform import face_frame, normalized_to_camera_3d, rotation_to_euler


@dataclass(frozen=True)
class PoseEstimate:
    yaw: float
    pitch: float
    roll: float
    asymmetry_residual: float
    method: str = "landmark_face_frame_v1"

    def as_dict(self, ndigits: int = 2) -> dict:
        return {"yaw": round(self.yaw, ndigits), "pitch": round(self.pitch, ndigits),
                "roll": round(self.roll, ndigits), "unit": "degree"}


def estimate_pose(points_rel: np.ndarray, width: int, height: int) -> PoseEstimate:
    cam = normalized_to_camera_3d(points_rel, width, height)
    frame = face_frame(cam)
    yaw, pitch, roll = rotation_to_euler(frame.rotation)
    return PoseEstimate(yaw=yaw, pitch=pitch, roll=roll, asymmetry_residual=frame.asymmetry_residual)
