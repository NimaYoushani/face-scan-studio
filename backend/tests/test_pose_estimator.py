from __future__ import annotations

import itertools

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.pose_estimator import estimate_pose


def _pose(face, camera, y, p, r, **kw):
    rel = face.project(y, p, r, camera=camera, **kw)
    return estimate_pose(rel, camera.width, camera.height)


def test_neutral_bias_is_small(face, camera):
    est = _pose(face, camera, 0, 0, 0)
    # pitch zero is defined by the reference geometry (reference_pitch_correction) -> ~0 by construction
    assert abs(est.yaw) < 0.5 and abs(est.roll) < 0.5 and abs(est.pitch) < 1.0


def test_projection_sign_semantics_match_documentation(face, camera):
    """The documented meaning of the angles must hold in the *image*, not only in the matrices."""
    s = lm.SEMANTIC

    def pts(y, p, r):
        return face.project(y, p, r, camera=camera)

    # yaw > 0 (turn to subject's left): nose tip moves toward image RIGHT relative to the face edges
    for yaw in (20, 35):
        P = pts(yaw, 0, 0)
        mid_x = (P[s["right_face_edge"], 0] + P[s["left_face_edge"], 0]) / 2
        assert P[s["nose_tip"], 0] > mid_x
    P = pts(-30, 0, 0)
    assert P[s["nose_tip"], 0] < (P[s["right_face_edge"], 0] + P[s["left_face_edge"], 0]) / 2

    # pitch > 0 (looking up): nose tip comes closer (in image y) to the eye line than when level
    def tip_eye_gap(p):
        P = pts(0, p, 0)
        eyes_y = (P[s["right_eye_outer"], 1] + P[s["left_eye_outer"], 1]) / 2
        return P[s["nose_tip"], 1] - eyes_y
    assert tip_eye_gap(+18) < tip_eye_gap(0) < tip_eye_gap(-18)

    # roll > 0: counter-clockwise in the un-mirrored image -> subject's LEFT eye (image right) goes UP (smaller y)
    P = pts(0, 0, 12)
    assert P[s["left_eye_outer"], 1] < P[s["right_eye_outer"], 1]


@pytest.mark.parametrize("yaw,pitch,roll", list(itertools.product((-45, -30, 0, 30, 45), (-18, 0, 18), (-8, 0, 8))))
def test_pose_accuracy_without_noise(face, camera, yaw, pitch, roll):
    # Guidance-grade accuracy: the error grows smoothly with |angle| (perspective + z-scale), e.g. about
    # +2.2 deg at yaw 35 and +3.6 deg at yaw 45 for a face 450 mm away. Not a metrology claim.
    base = _pose(face, camera, 0, 0, 0)
    est = _pose(face, camera, yaw, pitch, roll)
    assert est.yaw - base.yaw == pytest.approx(yaw, abs=1.0 + 0.085 * abs(yaw))
    assert est.pitch - base.pitch == pytest.approx(pitch, abs=1.5 + 0.10 * abs(pitch))
    assert est.roll - base.roll == pytest.approx(roll, abs=2.0)


def test_pose_with_landmark_noise(face, camera):
    rng = np.random.default_rng(7)
    base = _pose(face, camera, 0, 0, 0)
    errs = []
    for yaw, pitch in ((35, 0), (-35, 0), (0, 15), (0, -15), (0, 0)):
        for _ in range(20):
            est = _pose(face, camera, yaw, pitch, 0, noise_px=0.6, rng=rng)
            errs.append((est.yaw - base.yaw - yaw, est.pitch - base.pitch - pitch))
    errs = np.abs(np.array(errs))
    assert errs.mean() < 2.0
    assert errs.max() < 6.0


def test_pose_as_dict_has_unit(face, camera):
    d = _pose(face, camera, 10, 0, 0).as_dict()
    assert d["unit"] == "degree" and set(d) == {"yaw", "pitch", "roll", "unit"}
