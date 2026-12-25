"""Helpers to build realistic test frames (a textured grayscale 'face' region so image metrics are meaningful)."""
from __future__ import annotations

import numpy as np

from app.engine import landmark_map as lm
from app.engine.demo_frames import textured_frame  # noqa: F401  (re-exported for the tests)


def project_pose(face, camera, yaw=0.0, pitch=0.0, roll=0.0, **kw) -> np.ndarray:
    return face.project(yaw, pitch, roll, camera=camera, **kw)


def mesh_only(points_rel: np.ndarray) -> np.ndarray:
    return points_rel[:lm.MESH_VERTEX_COUNT]


def jpeg_bytes(width: int = 720, height: int = 1280, *, seed: int = 0, quality: int = 75) -> bytes:
    """A textured JPEG of the given size (content is irrelevant for the synthetic provider)."""
    import cv2
    img = textured_frame(width, height, None, seed=seed)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    assert ok
    return buf.tobytes()


def envelope(seq: int, jpeg: bytes, *, width: int, height: int, t_ms: float | None = None, **kw) -> bytes:
    from app.protocol import encode_frame
    return encode_frame(jpeg, seq=seq, t_ms=t_ms, width=width, height=height, **kw)


def decoded(seq: int, jpeg: bytes, width: int, height: int):
    from app.protocol import DecodedFrame
    return DecodedFrame(seq=seq, t_ms=None, width=width, height=height, jpeg=jpeg)
