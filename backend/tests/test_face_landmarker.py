from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.face_landmarker import (InferenceError, MediaPipeProvider, ModelUnavailable, SyntheticProvider,
                                        make_provider_factory)
from app.engine.pose_estimator import estimate_pose
from app.engine.synthetic_face import DEFAULT_SCRIPT

FRAME = np.zeros((1280, 720, 3), np.uint8)


def test_synthetic_provider_replays_scripted_pose_by_timestamp():
    p = SyntheticProvider(noise_px=0.0)
    base = estimate_pose(p.detect(FRAME, 1000).points, 720, 1280)
    left = estimate_pose(p.detect(FRAME, 1000 + 7000).points, 720, 1280)         # script: yaw +35 at t=7 s
    right = estimate_pose(p.detect(FRAME, 1000 + 14500).points, 720, 1280)       # script: yaw -35 at t=14.5 s
    assert abs(base.yaw) < 1.5 and 30 < left.yaw < 42 and -42 < right.yaw < -30
    assert p.info.synthetic and p.info.provider == "synthetic" and len(p.info.sha256) == 64
    assert p.detect(FRAME, 1100).points.shape == (478, 3)
    assert DEFAULT_SCRIPT.duration > 30


class FakeLandmarker:
    def __init__(self, faces=None, raise_exc=None):
        self.faces, self.raise_exc, self.timestamps, self.closed = faces or [], raise_exc, [], False

    def detect_for_video(self, image, ts):
        self.timestamps.append(ts)
        if self.raise_exc:
            raise self.raise_exc
        return SimpleNamespace(face_landmarks=self.faces)

    def close(self):
        self.closed = True


def lm_list(points, presence=None):
    return [SimpleNamespace(x=float(x), y=float(y), z=float(z), presence=presence, visibility=None) for x, y, z in points]


def test_mediapipe_provider_glue_with_injected_landmarker(tmp_path):
    big = np.random.default_rng(0).uniform(0.2, 0.8, (478, 3))
    small = np.random.default_rng(1).uniform(0.45, 0.55, (478, 3))
    fake = FakeLandmarker([lm_list(small), lm_list(big, presence=0.9)])
    prov = MediaPipeProvider(tmp_path / "x.task", _landmarker=fake, model_sha256="ab" * 32)
    res = prov.detect(FRAME, 100)
    assert res.num_faces == 2 and res.points.shape == (478, 3)
    np.testing.assert_allclose(res.points, big)                      # largest face is selected
    assert res.presence is not None and res.presence[0] == 0.9
    prov.detect(FRAME, 100); prov.detect(FRAME, 50)                  # equal / decreasing timestamps from the caller
    assert fake.timestamps == sorted(set(fake.timestamps)) and len(fake.timestamps) == 3   # strictly increasing
    assert prov.info.provider == "mediapipe" and prov.info.sha256 == "ab" * 32 and not prov.info.synthetic
    prov.close(); assert fake.closed


def test_mediapipe_provider_no_face_and_failures(tmp_path):
    prov = MediaPipeProvider(tmp_path / "x.task", _landmarker=FakeLandmarker([]))
    assert prov.detect(FRAME, 1) is None
    prov = MediaPipeProvider(tmp_path / "x.task", _landmarker=FakeLandmarker(raise_exc=RuntimeError("boom")))
    with pytest.raises(InferenceError) as e:
        prov.detect(FRAME, 1)
    assert "boom" not in str(e.value)                                # no internal details / data in the message


def test_missing_or_broken_model_is_reported_not_crashing(tmp_path):
    with pytest.raises(ModelUnavailable) as e:
        MediaPipeProvider(tmp_path / "nope.task")
    assert "download_model" in str(e.value)
    bad = tmp_path / "bad.task"; bad.write_bytes(b"not a model")
    with pytest.raises(ModelUnavailable):
        MediaPipeProvider(bad)
    factory, status = make_provider_factory("mediapipe", tmp_path / "nope.task")
    assert not status.ready and status.name == "mediapipe" and "nope.task" in status.error
    factory, status = make_provider_factory("synthetic", tmp_path / "nope.task")
    assert status.ready and status.synthetic and factory().info.synthetic
    with pytest.raises(ValueError):
        make_provider_factory("opencv", tmp_path)


def test_landmark_count_is_not_assumed_by_the_pipeline_helpers():
    pts = np.random.default_rng(3).uniform(0.3, 0.7, (468, 3))        # model variant without iris points
    pose = estimate_pose(pts, 720, 1280)                              # must not raise
    assert np.isfinite([pose.yaw, pose.pitch, pose.roll]).all()
    assert lm.EXPECTED_LANDMARK_COUNT == 478 and lm.MESH_VERTEX_COUNT == 468
