"""Multi-view fusion + calibration against the synthetic ground truth (known head, known iris diameter)."""
from __future__ import annotations

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.calibration import (IRIS_PRIOR_MM, MODEL_ERROR_FLOOR, make_profile, none_profile,
                                    iris_diameter_relative)
from app.engine.fusion import FusionError, fuse, kabsch, vertex_normals, view_consistency
from app.engine.synthetic_face import SyntheticFace

TRUE_IRIS_MM = 12.0


def _truth_relative(face: SyntheticFace) -> np.ndarray:
    """Ground-truth landmarks in face_local relative units (face width 234<->454 = 1), from the synthetic head."""
    p = face.points_mm
    # synthetic face is in the same local convention (X = subject's left); normalise by its own face width
    fw = np.linalg.norm(p[454] - p[234])
    return (p - p.mean(axis=0)) / fw


def test_fusion_needs_candidates():
    with pytest.raises(FusionError):
        fuse([])


def test_kabsch_recovers_rigid_transform(rng):
    src = rng.normal(size=(60, 3))
    th = np.deg2rad(23)
    R0 = np.array([[np.cos(th), -np.sin(th), 0], [np.sin(th), np.cos(th), 0], [0, 0, 1]])
    t0 = np.array([0.3, -0.2, 0.5])
    dst = src @ R0.T + t0
    R, t = kabsch(src, dst, np.ones(60))
    assert np.allclose(R, R0, atol=1e-9) and np.allclose(t, t0, atol=1e-9)
    assert np.isclose(np.linalg.det(R), 1.0)


def test_fused_model_shape_and_scale(fused_model):
    assert fused_model.points.shape[1] == 3
    assert fused_model.points.shape[0] >= lm.MESH_VERTEX_COUNT
    fw = np.linalg.norm(fused_model.points[454] - fused_model.points[234])
    assert fw == pytest.approx(1.0, abs=1e-9), "relative_unit is defined as the 234-454 distance"
    assert np.isfinite(fused_model.points).all()
    assert set(fused_model.stages_used) >= {"front", "turn_left", "turn_right"}
    assert fused_model.visible.shape == (fused_model.n_points,)


def test_fused_model_matches_ground_truth_shape(fused_model, scan_run):
    """After a similarity alignment the fused mesh must match the synthetic head within ~5 % of the face width."""
    truth = scan_run.provider.face.points_mm
    est = fused_model.points
    n = lm.MESH_VERTEX_COUNT
    # the estimate lives in face_local; compare after an unrestricted rigid+scale fit (shape error only)
    A = est[:n] - est[:n].mean(axis=0)
    B = truth[:n] - truth[:n].mean(axis=0)
    s = np.sqrt((B ** 2).sum() / (A ** 2).sum())
    R, _ = kabsch(A * s, B, np.ones(n))
    err = np.linalg.norm((A * s) @ R.T - B, axis=1) / np.linalg.norm(truth[454] - truth[234])
    assert np.median(err) < 0.03
    assert np.percentile(err, 95) < 0.08


def test_sigma_and_confidence_semantics(fused_model):
    sig, conf = fused_model.sigma, fused_model.confidence
    assert np.all((np.isnan(sig)) == (np.isnan(conf))), "unknown sigma <-> unknown confidence"
    known = ~np.isnan(conf)
    assert known.any()
    assert np.all((conf[known] >= 0) & (conf[known] <= 1))
    assert np.allclose(conf[known], np.clip(1 - sig[known] / 0.05, 0, 1))


def test_single_view_has_unknown_uncertainty(candidates):
    one = [max((c for c in candidates if c.stage == "front"), key=lambda c: c.score)]
    m = fuse(one)
    assert np.isnan(m.sigma).all(), "one sample cannot give a spread - must be NaN (unknown), never 0"
    assert np.isnan(m.confidence).all()


def test_view_consistency_range(fused_model, candidates):
    vc = view_consistency(fused_model)
    assert vc is not None and 0.0 <= vc <= 1.0
    assert view_consistency(fuse([c for c in candidates if c.stage == "front"])) is None


def test_vertex_normals_point_forward_on_front(fused_model):
    n = vertex_normals(fused_model.points)
    assert np.allclose(np.linalg.norm(n, axis=1), 1.0, atol=1e-6)
    nose = lm.SEMANTIC["nose_tip"]
    assert n[nose, 2] > 0.3, "nose tip normal must point toward +Z (forward) in face_local_3d"


def test_fusion_deterministic(candidates):
    a, b = fuse(candidates), fuse(candidates)
    assert np.array_equal(a.points, b.points)


# ------------------------------------------------------------------------------- calibration
def test_none_profile_is_not_metric():
    p = none_profile()
    assert p.status == "not_calibrated" and not p.is_metric and p.mm_per_relative_unit is None
    d = p.as_dict()
    assert d["profile"]["scale"] is None
    assert d["limitations"], "limitations must be listed"


def test_iris_prior_is_experimental_never_validated(fused_model):
    p = make_profile("iris_prior", fused_model)
    assert p.status == "metric_estimated" and p.experimental and p.is_metric
    assert p.validation_status == "not_validated"
    assert p.status != "validated_metric"
    assert any("EXPERIMENTAL" in x for x in p.limitations)
    assert p.parameters["iris_prior_mm"] == IRIS_PRIOR_MM


def test_iris_scale_error_is_inside_declared_uncertainty(fused_model, scan_run):
    """Honesty check: the true scale error must be covered by the uncertainty the profile declares (2 sigma)."""
    p = make_profile("iris_prior", fused_model)
    truth = scan_run.provider.face.points_mm
    true_mm_per_rel = float(np.linalg.norm(truth[454] - truth[234]))      # the fused model has fw=1
    rel_err = abs(p.mm_per_relative_unit - true_mm_per_rel) / true_mm_per_rel
    assert rel_err < 2.0 * p.relative_uncertainty, (rel_err, p.relative_uncertainty)
    # the dominant error here is the 11.7 prior vs the true 12.0 mm iris -> ~2.5 %
    assert p.relative_uncertainty >= MODEL_ERROR_FLOOR


def test_iris_diameter_relative_is_plausible(fused_model):
    d, s = iris_diameter_relative(fused_model)
    assert d is not None and 0.04 < d < 0.12          # iris ~ 12 mm of ~140 mm face width
    assert s is None or s >= 0


def test_unknown_provider_rejected(fused_model):
    with pytest.raises(ValueError):
        make_profile("laser_pointer", fused_model)


def test_provider_none_is_default_and_case_insensitive(fused_model):
    assert make_profile("NONE", fused_model).status == "not_calibrated"
    assert make_profile("", fused_model).status == "not_calibrated"
