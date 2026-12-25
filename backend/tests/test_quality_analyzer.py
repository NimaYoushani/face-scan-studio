from __future__ import annotations

import numpy as np
import pytest

from app.config import QualityThresholds
from app.engine.face_landmarker import LandmarkResult
from app.engine.quality_analyzer import FrameQualityAnalyzer
from tests.support.frames import textured_frame

W, H = 720, 1280


def analyze(face, camera, *, frame_kw=None, project_kw=None, result_kw=None, analyzer=None, pose=(0, 0, 0)):
    pts = face.project(*pose, camera=camera, **(project_kw or {}))
    frame = textured_frame(W, H, pts, **(frame_kw or {}))
    res = LandmarkResult(points=pts, num_faces=1, **(result_kw or {}))
    return (analyzer or FrameQualityAnalyzer(QualityThresholds())).analyze(frame, res), pts


def codes(q):
    return {w.code for w in q.warnings}


def test_good_frame_is_acceptable_with_known_dimensions(face, camera):
    q, _ = analyze(face, camera)
    assert q.status == "acceptable", codes(q)
    assert q.eligible and q.warnings == []
    assert q.dims["face_detection"] == 1.0
    assert q.dims["occlusion"] is None                      # unknown stays None, never invented
    assert q.dims["temporal_stability"] is None             # first frame: no previous frame
    assert 0 < q.dims["sharpness"] <= 1 and 0 < q.dims["exposure"] <= 1


def test_no_face_gives_plain_language_reason():
    q = FrameQualityAnalyzer(QualityThresholds()).analyze(textured_frame(W, H), None)
    assert q.status == "no_face" and not q.eligible
    assert q.warnings[0].code == "no_face" and "چهره" in q.warnings[0].message


@pytest.mark.parametrize("frame_kw,expected", [
    ({"blur": 6.0}, "blurry"),
    ({"luma": 20.0, "contrast": 4.0}, "too_dark"),
    ({"luma": 235.0, "contrast": 4.0}, "too_bright"),
])
def test_image_problems_reject_the_frame(face, camera, frame_kw, expected):
    q, _ = analyze(face, camera, frame_kw=frame_kw)
    assert q.status == "rejected" and expected in codes(q)
    assert all(w.message for w in q.warnings)


@pytest.mark.parametrize("project_kw,expected", [
    ({"distance_mm": 1800.0}, "face_too_small"),
    ({"distance_mm": 230.0}, "face_too_large"),
    ({"shift": (0.28, 0.0)}, "off_center"),
])
def test_framing_problems(face, camera, project_kw, expected):
    q, _ = analyze(face, camera, project_kw=project_kw)
    assert expected in codes(q) or "out_of_frame" in codes(q)
    assert q.status == "rejected"


def test_multiple_faces_is_blocking(face, camera):
    pts = face.project(0, 0, 0, camera=camera)
    q = FrameQualityAnalyzer(QualityThresholds()).analyze(textured_frame(W, H, pts), LandmarkResult(pts, num_faces=2))
    assert "multiple_faces" in codes(q) and q.status == "rejected"


def test_motion_between_consecutive_frames_is_detected(face, camera):
    an = FrameQualityAnalyzer(QualityThresholds())
    q1, _ = analyze(face, camera, analyzer=an)
    q2, _ = analyze(face, camera, analyzer=an, project_kw={"shift": (0.02, 0.0)})       # ~14 px jump
    assert q1.dims["temporal_stability"] is None
    assert "motion" in codes(q2) and q2.dims["temporal_stability"] == 0.0
    q3, _ = analyze(face, camera, analyzer=an, project_kw={"shift": (0.02, 0.0)})       # then still
    assert "motion" not in codes(q3) and q3.dims["temporal_stability"] == pytest.approx(1.0, abs=0.05)
    an.reset()
    q4, _ = analyze(face, camera, analyzer=an)
    assert q4.dims["temporal_stability"] is None


def test_closed_eyes_and_open_mouth_are_advisory_only(face, camera):
    pts = face.project(0, 0, 0, camera=camera)
    closed = pts.copy()
    for up, low in ((159, 145), (386, 374)):
        closed[up] = closed[low] + (closed[up] - closed[low]) * 0.1
    closed[14, 1] += 0.05                                    # drop the lower inner lip
    q = FrameQualityAnalyzer(QualityThresholds()).analyze(textured_frame(W, H, closed), LandmarkResult(closed, 1))
    assert {"eyes_closed", "mouth_open"} <= codes(q)
    assert q.status == "warning" and q.eligible              # advisory: does not reject the frame


def test_presence_when_reported_feeds_occlusion_dimension(face, camera):
    pts = face.project(0, 0, 0, camera=camera)
    presence = np.ones(len(pts)); presence[:94] = 0.0       # ~20% of mesh points not present
    q = FrameQualityAnalyzer(QualityThresholds()).analyze(textured_frame(W, H, pts),
                                                          LandmarkResult(pts, 1, presence=presence))
    assert q.dims["occlusion"] == pytest.approx(1 - 94 / 468, abs=1e-6)


def test_unexpected_landmark_count():
    q = FrameQualityAnalyzer(QualityThresholds()).analyze(textured_frame(W, H), LandmarkResult(np.zeros((10, 3)), 1))
    assert q.status == "no_face" and "unexpected_landmarks" in {w.code for w in q.warnings}
