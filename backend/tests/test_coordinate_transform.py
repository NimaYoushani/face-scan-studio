from __future__ import annotations

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.coordinate_transform import (
    camera_3d_to_normalized, euler_to_rotation, face_frame, from_face_local,
    normalized_to_camera_3d, rotation_to_euler, to_face_local,
)


def test_euler_roundtrip():
    rng = np.random.default_rng(1)
    for _ in range(200):
        y, p, r = rng.uniform(-70, 70), rng.uniform(-60, 60), rng.uniform(-45, 45)
        R = euler_to_rotation(y, p, r)
        assert np.linalg.det(R) == pytest.approx(1.0, abs=1e-12)
        np.testing.assert_allclose(R @ R.T, np.eye(3), atol=1e-12)
        got = rotation_to_euler(R)
        np.testing.assert_allclose(got, (y, p, r), atol=1e-9)


def test_rotation_sign_semantics():
    forward = np.array([0.0, 0.0, 1.0])            # face_local +Z in camera_3d when un-rotated
    # yaw>0: the forward vector gets +X component  -> nose moves to the viewer's right = subject's left
    assert (euler_to_rotation(30, 0, 0) @ forward)[0] > 0.4
    # pitch>0: looking up -> forward gets +Y
    assert (euler_to_rotation(0, 20, 0) @ forward)[1] > 0.3
    # roll>0: local +Y (up) rotates toward -X (counter-clockwise seen by the viewer)
    up = euler_to_rotation(0, 0, 15) @ np.array([0.0, 1.0, 0.0])
    assert up[0] < -0.2


def test_normalized_camera_roundtrip(face, camera, rng):
    rel = face.project(10, 5, 2, camera=camera, noise_px=0.3, rng=rng)
    cam = normalized_to_camera_3d(rel, camera.width, camera.height)
    back = camera_3d_to_normalized(cam, camera.width, camera.height)
    np.testing.assert_allclose(back, rel, atol=1e-12)


def test_camera_frame_is_right_handed_and_isotropic(face, camera):
    rel = face.project(0, 0, 0, camera=camera)
    cam = normalized_to_camera_3d(rel, camera.width, camera.height)
    # subject's right eye (index 33) is on the viewer's left -> negative X
    assert cam[lm.SEMANTIC["right_eye_outer"], 0] < 0 < cam[lm.SEMANTIC["left_eye_outer"], 0]
    # forehead above chin -> +Y
    assert cam[lm.SEMANTIC["forehead_top"], 1] > cam[lm.SEMANTIC["chin_bottom"], 1]
    # nose tip closer to the camera than the face edge -> larger Z
    assert cam[lm.SEMANTIC["nose_tip"], 2] > cam[lm.SEMANTIC["right_face_edge"], 2]


def test_face_frame_axes_and_local_roundtrip(face, camera):
    rel = face.project(0, 0, 0, camera=camera)
    cam = normalized_to_camera_3d(rel, camera.width, camera.height)
    fr = face_frame(cam)
    R = fr.rotation
    assert np.linalg.det(R) == pytest.approx(1.0, abs=1e-9)
    local = to_face_local(cam, fr)
    # in face_local_3d: +X = subject's left, +Y up, +Z forward
    s = lm.SEMANTIC
    assert local[s["left_eye_outer"], 0] > 0 > local[s["right_eye_outer"], 0]
    assert local[s["forehead_top"], 1] > 0 > local[s["chin_bottom"], 1]
    assert local[s["nose_tip"], 2] > local[s["left_face_edge"], 2]
    np.testing.assert_allclose(from_face_local(local, fr), cam, atol=1e-12)
    assert fr.asymmetry_residual < 0.02
    m = fr.matrix4()
    assert m.shape == (4, 4) and m[3].tolist() == [0, 0, 0, 1]
