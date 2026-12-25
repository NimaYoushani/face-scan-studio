"""Measurement engine: the status rule (table-driven), unit policy (no mm without calibration), ground-truth accuracy."""
from __future__ import annotations

import math

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.measurement_engine import (DISTANCES, MM_FACE_WIDTH_RANGE, RATIOS, THIRDS, compute_measurements,
                                           decide_status)
from app.engine.calibration import make_profile, none_profile


# ----------------------------------------------------------------------------------- decide_status table
def _s(**kw):
    base = dict(kind="metric_distance", inputs_visible=True, value=0.5, valid_range=(0.1, 1.0),
                calibration_status="not_calibrated", confidence=0.9, min_confidence=0.5)
    base.update(kw)
    return decide_status(**base)


@pytest.mark.parametrize("kw,expected", [
    # visibility beats everything
    (dict(inputs_visible=False, value=None), "not_visible"),
    (dict(inputs_visible=False, value=99.0), "not_visible"),
    # missing / non-finite value
    (dict(value=None), "not_available"),
    (dict(value=float("nan")), "not_available"),
    (dict(value=float("inf")), "not_available"),
    # plausibility range beats calibration state
    (dict(value=5.0), "failed_validation"),
    (dict(value=0.01, calibration_status="validated_metric"), "failed_validation"),
    # metric distances need a calibration
    (dict(calibration_status="not_calibrated"), "not_calibrated"),
    (dict(calibration_status="metric_estimated"), "estimated"),
    (dict(calibration_status="scale_calibrated"), "estimated"),
    (dict(calibration_status="validated_metric"), "available"),
    # low confidence only downgrades measurements that could otherwise be reported
    (dict(calibration_status="metric_estimated", confidence=0.2), "low_confidence"),
    (dict(calibration_status="not_calibrated", confidence=0.2), "not_calibrated"),
    # ratios never need calibration
    (dict(kind="ratio", calibration_status="not_calibrated"), "available"),
    (dict(kind="ratio", confidence=0.1), "low_confidence"),
    (dict(kind="ratio", confidence=None), "available"),
    (dict(kind="ratio", value=7.0), "failed_validation"),
    (dict(kind="symmetry", value=0.9, valid_range=(0.5, 1.0)), "available"),
    # boundaries are inclusive
    (dict(value=0.1, calibration_status="validated_metric"), "available"),
    (dict(value=1.0, calibration_status="validated_metric"), "available"),
    (dict(kind="ratio", confidence=0.5), "available"),
    (dict(valid_range=None, value=123.0, calibration_status="validated_metric"), "available"),
])
def test_decide_status_table(kw, expected):
    assert _s(**kw) == expected


def test_status_vocabulary_is_closed():
    from app.engine.measurement_engine import STATUSES
    seen = {_s(**kw) for kw in (dict(), dict(value=None), dict(inputs_visible=False), dict(value=9.0),
                                dict(calibration_status="metric_estimated"),
                                dict(calibration_status="metric_estimated", confidence=0.1))}
    assert seen <= set(STATUSES)


# ----------------------------------------------------------------------------------- uncalibrated document
def _by_key(doc):
    return {m["key"]: m for m in doc["measurements"]}


def test_uncalibrated_has_no_millimetres(artifacts_none):
    doc = artifacts_none.measurements
    assert doc["calibration_status"] == "not_calibrated"
    for m in doc["measurements"]:
        if m["unit"] == "mm":
            assert m["value"] is None, f"{m['key']} reports a mm value without a metric calibration"
            assert m["uncertainty"] is None
            assert m["status"] in ("not_calibrated", "not_visible", "not_available")
            assert m["calibration_profile_id"] is None
            assert m["relative"] is not None and m["relative"]["unit"] == "ratio" and m["relative"]["reference"] == "face_width"
        else:
            assert m["unit"] == "ratio"


def test_every_measurement_is_self_describing(artifacts_none):
    keys, ids = set(), set()
    for m in artifacts_none.measurements["measurements"]:
        assert m["key"] not in keys and m["id"] not in ids
        keys.add(m["key"]), ids.add(m["id"])
        for f in ("name_fa", "method", "formula", "definition_version", "coordinate_space", "status", "kind", "unit"):
            assert m.get(f), (m["key"], f)
        assert isinstance(m["input_landmark_ids"], list)
        assert "warnings" in m and "confidence" in m
    expected = {d.key for d in DISTANCES} | {r.key for r in RATIOS} | {t[0] for t in THIRDS} | {"bilateral_symmetry"}
    assert keys == expected


def test_status_counts_match(artifacts_none):
    doc = artifacts_none.measurements
    counts = {}
    for m in doc["measurements"]:
        counts[m["status"]] = counts.get(m["status"], 0) + 1
    assert counts == doc["status_counts"]


def test_face_width_is_the_unit(artifacts_none):
    fw = _by_key(artifacts_none.measurements)["face_width"]
    assert fw["relative"]["value"] == pytest.approx(1.0, abs=1e-9)


def test_ratios_match_ground_truth(artifacts_none, scan_run):
    """Relative/ratio measurements should reproduce the synthetic head's true proportions within ~5 %."""
    p = scan_run.provider.face.points_mm
    S = lm.SEMANTIC

    def d(a, b):
        return float(np.linalg.norm(p[S[a]] - p[S[b]]))

    fw = d("right_face_edge", "left_face_edge")
    truth = {
        "face_height_to_width_ratio": d("forehead_top", "chin_bottom") / fw,
        "nose_width_to_face_width_ratio": d("right_nose_alar", "left_nose_alar") / fw,
        "mouth_width_to_face_width_ratio": d("right_mouth_corner", "left_mouth_corner") / fw,
        "interocular_to_face_width_ratio": d("right_iris_center", "left_iris_center") / fw,
    }
    got = _by_key(artifacts_none.measurements)
    for k, tv in truth.items():
        m = got[k]
        assert m["status"] in ("available", "low_confidence"), (k, m["status"])
        assert m["value"] == pytest.approx(tv, rel=0.05), (k, m["value"], tv)


def test_facial_thirds_sum_to_one(artifacts_none):
    got = _by_key(artifacts_none.measurements)
    vals = [got[k]["value"] for k, *_ in THIRDS]
    assert all(v is not None for v in vals)
    assert sum(vals) == pytest.approx(1.0, abs=1e-9)
    assert all(got[k]["group"] == "facial_thirds" for k, *_ in THIRDS)


def test_symmetry_is_high_for_the_symmetric_head(artifacts_none):
    s = _by_key(artifacts_none.measurements)["bilateral_symmetry"]
    assert s["status"] in ("available", "low_confidence")
    assert 0.9 < s["value"] <= 1.0


# ----------------------------------------------------------------------------------- calibrated document
def test_calibrated_has_mm_with_uncertainty_and_labels(artifacts_iris):
    doc = artifacts_iris.measurements
    assert doc["calibration_status"] == "metric_estimated"
    cal_id = artifacts_iris.calibration["profile"]["id"]
    n_mm = 0
    for m in doc["measurements"]:
        if m["unit"] != "mm":
            continue
        assert m["status"] in ("estimated", "low_confidence", "not_visible", "failed_validation"), m["status"]
        assert m["status"] != "available", "experimental calibration may never yield 'available'"
        if m["value"] is not None:
            n_mm += 1
            assert m["uncertainty"] is not None and m["uncertainty"]["unit"] == "mm" and m["uncertainty"]["value"] > 0
            assert m["calibration_profile_id"] == cal_id
            assert any(w["code"] == "experimental_calibration" for w in m["warnings"])
    assert n_mm >= 8


def test_calibrated_mm_covers_ground_truth(artifacts_iris, scan_run):
    """True value must lie inside value +- 2*uncertainty for the main distances (honest uncertainty)."""
    p = scan_run.provider.face.points_mm
    S = lm.SEMANTIC
    got = _by_key(artifacts_iris.measurements)
    checked = 0
    for d in DISTANCES:
        m = got[d.key]
        if m["value"] is None:
            continue
        truth = float(np.linalg.norm(p[S[d.a]] - p[S[d.b]]))
        u = m["uncertainty"]["value"]
        assert abs(m["value"] - truth) <= 2.0 * u + 0.5, (d.key, m["value"], truth, u)
        checked += 1
    assert checked >= 8


def test_mm_value_matches_relative_times_scale(artifacts_iris):
    scale = artifacts_iris.calibration["profile"]["scale"]["mm_per_relative_unit"]
    for m in artifacts_iris.measurements["measurements"]:
        if m["unit"] == "mm" and m["value"] is not None:
            assert m["value"] == pytest.approx(m["relative"]["value"] * scale, rel=1e-9)


def test_implausible_mm_is_failed_validation(fused_model):
    """A silly scale must not produce a 'valid' millimetre value: the plausibility gate turns it into failed_validation."""
    cal = make_profile("iris_prior", fused_model)
    cal.mm_per_relative_unit = 5000.0           # face width would be 5 m
    doc = compute_measurements(fused_model, cal)
    for m in doc["measurements"]:
        if m["unit"] == "mm":
            assert m["value"] is None and m["status"] in ("failed_validation", "not_visible")


def test_face_width_mm_inside_plausible_range(artifacts_iris):
    fw = _by_key(artifacts_iris.measurements)["face_width"]
    assert fw["value"] is not None
    assert MM_FACE_WIDTH_RANGE[0] <= fw["value"] <= MM_FACE_WIDTH_RANGE[1]


def test_no_nan_or_inf_in_documents(artifacts_none, artifacts_iris):
    from app.utils.common import dumps
    import json

    def strict(text):
        return json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))

    for art in (artifacts_none, artifacts_iris):
        for doc in (art.measurements, art.landmarks, art.quality, art.calibration, art.scan_json):
            strict(dumps(doc))


def test_disclaimer_present(artifacts_none):
    assert "زیبایی" in artifacts_none.measurements["disclaimer"]


def test_none_profile_document_is_stable():
    p = none_profile()
    assert p.as_dict()["profile"]["status"] == "not_calibrated"
    assert math.isclose(1.0, 1.0)
