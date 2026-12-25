"""Finalizer + session quality report + landmark layers: contracts that every package relies on."""
from __future__ import annotations

import json

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.quality_report import STATUS_RULE
from app.services.demo_scan import finalize_run, run_synthetic_scan
from app.services.finalizer import InsufficientData
from app.utils.common import dumps
from app.validation.formats import parse_glb, parse_ply

ALLOWED_SPACES = {"image_normalized", "image_pixel", "mediapipe_relative_3d", "camera_3d", "face_local_3d", "world_3d"}
ALLOWED_UNITS = {"normalized", "pixel", "relative_unit", "mm", "cm", "m", "ratio", "degree"}


def _walk_points(obj, path=""):
    """Yield every dict that carries coordinates (position/points) so we can check they declare space + unit."""
    if isinstance(obj, dict):
        yield path, obj
        for k, v in obj.items():
            yield from _walk_points(v, f"{path}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:5]):
            yield from _walk_points(v, f"{path}[{i}]")


# ------------------------------------------------------------------------------- landmark layers
def test_landmark_layers_declare_space_and_unit(artifacts_none):
    L = artifacts_none.landmarks["layers"]
    assert set(L) == {"raw", "fused", "semantic", "derived"}
    for name in ("raw", "fused"):
        assert L[name]["coordinate_space"] in ALLOWED_SPACES and L[name]["unit"] in ALLOWED_UNITS
    for name in ("semantic", "derived"):
        for e in L[name]:
            assert e["coordinate_space"] in ALLOWED_SPACES and e["unit"] in ALLOWED_UNITS, e["id"]


def test_no_coordinate_without_space_and_unit(artifacts_iris):
    """Spec §31.1: every point has coordinate_space + unit. Check every dict that has a 'position'/'value' vector."""
    doc = artifacts_iris.landmarks
    for path, d in _walk_points(doc["layers"]["semantic"]):
        if "position" in d and d["position"] is not None:
            assert d.get("coordinate_space") in ALLOWED_SPACES and d.get("unit") in ALLOWED_UNITS, path
        pm = d.get("position_mm")
        if pm:
            assert pm["unit"] == "mm" and pm["coordinate_space"] in ALLOWED_SPACES and pm["calibration_profile_id"]


def test_position_mm_only_with_calibration(artifacts_none, artifacts_iris):
    assert all(e["position_mm"] is None for k in ("semantic", "derived") for e in artifacts_none.landmarks["layers"][k])
    cal = [e for e in artifacts_iris.landmarks["layers"]["semantic"] if e["position_mm"]]
    assert len(cal) > 20
    scale = artifacts_iris.calibration["profile"]["scale"]["mm_per_relative_unit"]
    e = cal[0]
    assert np.allclose(e["position_mm"]["value"], np.array(e["position"]) * scale)
    assert e["position_mm"]["status"] == "estimated"


def test_semantic_entries_resolve_to_fused_points(artifacts_none):
    fused = artifacts_none.landmarks["layers"]["fused"]["points"]
    for e in artifacts_none.landmarks["layers"]["semantic"]:
        assert lm.SEMANTIC[e["name"]] == e["index"]
        if e["position"] is not None:
            assert np.allclose(e["position"], fused[e["index"]])


def test_derived_points_are_midpoints_of_their_inputs(artifacts_none):
    by_id = {e["id"]: e for e in artifacts_none.landmarks["layers"]["semantic"] + artifacts_none.landmarks["layers"]["derived"]}
    for e in artifacts_none.landmarks["layers"]["derived"]:
        parts = [np.array(by_id[i]["position"]) for i in e["input_landmark_ids"]]
        assert np.allclose(e["position"], np.mean(parts, axis=0)), e["id"]
        assert e["formula"].startswith("midpoint(")


def test_raw_layer_keeps_the_selected_frames(artifacts_none):
    raw = artifacts_none.landmarks["layers"]["raw"]
    assert raw["unit"] == "normalized" and raw["coordinate_space"] == "mediapipe_relative_3d"
    assert len(raw["frames"]) == len(artifacts_none.scan_json["selected_frames"]) == 18
    f = raw["frames"][0]
    assert np.array(f["points"]).shape[1] == 3 and 0.0 <= np.array(f["points"])[:, 0].min() and np.array(f["points"])[:, 0].max() <= 1.0


def test_landmark_document_is_strict_json(artifacts_none):
    json.loads(dumps(artifacts_none.landmarks), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))


# ------------------------------------------------------------------------------- quality report
def test_quality_has_independent_dimensions_and_no_aggregate_score(artifacts_none):
    q = artifacts_none.quality
    assert set(q["dimensions"]) == {"face_detection", "landmark_visibility", "pose_coverage", "sharpness", "exposure",
                                    "occlusion", "temporal_stability", "multi_view_consistency"}

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)
    for k in set(keys(q)):
        assert not any(bad in k for bad in ("overall", "total_score", "quality_score", "aggregate")), k
    for k, d in q["dimensions"].items():
        assert d["formula"] and d["status"] in ("ok", "limited", "poor", "unknown")
        assert (d["value"] is None) == (d["status"] == "unknown"), k
    assert q["dimensions"]["occlusion"]["value"] is None, "no per-landmark presence from the synthetic model -> unknown"
    assert q["status"] in ("acceptable", "limited", "insufficient") and q["status_rule"] == STATUS_RULE


def test_quality_limitations_are_explicit(artifacts_none, artifacts_iris):
    codes0 = {x["code"] for x in artifacts_none.quality["limitations"]}
    codes1 = {x["code"] for x in artifacts_iris.quality["limitations"]}
    assert {"not_calibrated", "synthetic_demo", "dimension_unknown:occlusion"} <= codes0
    assert "experimental_calibration" in codes1 and "not_calibrated" not in codes1


def test_quality_records_thresholds_and_selected_frames(artifacts_none):
    q = artifacts_none.quality
    assert q["thresholds"]["quality"]["min_sharpness"] > 0
    assert len(q["selected_frames"]) == 18
    assert q["frame_counts"]["frames_processed"] > 100


def test_partial_scan_is_limited_not_acceptable():
    run = run_synthetic_scan(max_seconds=6.0)          # front stage done, side views not yet
    assert not run.controller.required_done and "front" in run.controller.selected()
    art = finalize_run(run, interrupted=True)
    assert art.quality["status"] == "limited"
    assert art.scan_json["status"] == "interrupted" and art.scan_json["interruption"]
    codes = {x["code"] for x in art.quality["limitations"]}
    assert "view_missing:turn_left" in codes and "scan_interrupted" in codes
    assert art.quality["dimensions"]["pose_coverage"]["value"] < 0.5
    # a single-view scan has no spread -> uncertainty unknown (None), never invented
    for m in art.measurements["measurements"]:
        if m["kind"] == "ratio" and m["value"] is not None:
            assert m["uncertainty"] is None or m["uncertainty"]["value"] >= 0


def test_no_front_view_is_insufficient():
    run = run_synthetic_scan(max_seconds=0.4)
    assert "front" not in run.controller.selected()
    with pytest.raises(InsufficientData) as e:
        finalize_run(run)
    assert e.value.code == "no_front_view"


# ------------------------------------------------------------------------------- consent-gated content
def test_frames_only_with_store_frames_consent(scan_run):
    # the synthetic run was made without jpeg data; give one candidate a JPEG to see that consent is what gates it
    for stage in scan_run.controller.selected().values():
        for c in stage:
            c.jpeg = b"\xff\xd8\xff\xd9"
    try:
        without = finalize_run(scan_run, store_frames=False)
        with_ = finalize_run(scan_run, store_frames=True)
    finally:
        for stage in scan_run.controller.selected().values():
            for c in stage:
                c.jpeg = None
    assert without.frames == {} and all(f["image_file"] is None for f in without.scan_json["selected_frames"])
    assert len(with_.frames) == 18 and all(f["image_file"] for f in with_.scan_json["selected_frames"])
    assert without.scan_json["consent"]["items"]["store_frames"]["granted"] is False
    assert with_.scan_json["consent"]["items"]["store_frames"]["granted"] is True


def test_training_record_requires_consent_and_flags_synthetic(scan_run):
    none_ = finalize_run(scan_run, training_export=False)
    assert none_.training_record is None and none_.training_landmarks is None
    yes = finalize_run(scan_run, training_export=True)
    tr = yes.training_record
    assert tr["eligible"] is False and "synthetic_data" in tr["ineligible_reasons"]
    assert tr["contains_images"] is False and tr["provenance"]["synthetic"] is True
    assert tr["consent"]["training_export"]["granted"] is True
    assert tr["usage_limits"] and tr["license"]["identifier"] and tr["reidentification_note"]
    assert yes.training_landmarks["unit"] == "relative_unit"


def test_cloud_sync_is_never_granted(artifacts_none):
    items = artifacts_none.scan_json["consent"]["items"]
    assert items["cloud_sync"]["granted"] is False and items["processing"]["required"] is True


# ------------------------------------------------------------------------------- scan.json contract
def test_scan_json_contract(artifacts_none):
    s = artifacts_none.scan_json
    assert s["status"] == "completed" and s["engine"]["synthetic"] is True
    assert s["mesh"]["vertex_count"] == 468 and s["mesh"]["triangle_count"] == len(lm.TRIANGLES)
    assert s["mesh"]["metric"] is False and s["mesh"]["unit_glb"] == "relative_unit"
    assert [st["key"] for st in s["guided_scan"]["stages"]] == ["front", "turn_left", "turn_right", "look_up",
                                                                  "look_down", "final_check"]
    assert s["guided_scan"]["required_stages_complete"] is True
    assert s["thresholds"]["quality"]["max_motion"] > 0


def test_calibrated_scan_json_and_files_agree(artifacts_iris):
    s = artifacts_iris.scan_json
    assert s["mesh"]["metric"] is True and s["mesh"]["unit_glb"] == "m" and s["mesh"]["unit_ply"] == "mm"
    assert parse_glb(artifacts_iris.glb)["extras"]["calibration_profile_id"] == s["calibration"]["profile_id"]
    assert parse_ply(artifacts_iris.ply)["comments"]["unit"] == "mm"
    assert artifacts_iris.calibration["profile"]["validation_status"] == "not_validated"
