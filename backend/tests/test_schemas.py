"""Artifacts must validate against the JSON Schemas; deliberately broken documents must be rejected."""
from __future__ import annotations

import copy
import json

import pytest

from app.utils.common import to_jsonable
from app.validation.schemas import load_schemas

S = load_schemas()


def J(doc):
    return json.loads(json.dumps(to_jsonable(doc)))        # exactly what ends up in the files


def test_all_schemas_are_valid_and_loaded():
    assert {"common", "manifest", "scan", "landmarks", "measurements", "calibration", "quality", "training_record"} <= set(S.docs)
    for name, d in S.docs.items():
        assert d["$schema"].endswith("2020-12/schema") and d["$id"].startswith("https://facescan.local/schemas/")


@pytest.mark.parametrize("fixture", ["artifacts_none", "artifacts_iris"])
def test_artifacts_validate(request, fixture):
    art = request.getfixturevalue(fixture)
    for name, doc in (("scan", art.scan_json), ("landmarks", art.landmarks), ("measurements", art.measurements),
                      ("calibration", art.calibration), ("quality", art.quality)):
        errs = S.errors(name, J(doc))
        assert not errs, (name, errs[:3])


def test_training_record_validates(artifacts_none):
    assert not S.errors("training_record", J(artifacts_none.training_record))


# --------------------------------------------------------------------------- negative: unit policy
def _meas(art):
    return J(art.measurements)


def test_mm_value_without_calibration_is_rejected(artifacts_none):
    doc = _meas(artifacts_none)
    m = next(x for x in doc["measurements"] if x["unit"] == "mm")
    m["value"] = 131.2                                                  # sneaking in an uncalibrated mm number
    errs = S.errors("measurements", doc)
    assert errs, "document-level rule: not_calibrated -> every mm value must be null"


def test_mm_value_without_uncertainty_is_rejected(artifacts_iris):
    doc = _meas(artifacts_iris)
    m = next(x for x in doc["measurements"] if x["unit"] == "mm" and x["value"] is not None)
    m["uncertainty"] = None
    assert S.errors("measurements", doc)


def test_mm_value_without_profile_id_is_rejected(artifacts_iris):
    doc = _meas(artifacts_iris)
    m = next(x for x in doc["measurements"] if x["unit"] == "mm" and x["value"] is not None)
    m["calibration_profile_id"] = None
    assert S.errors("measurements", doc)


def test_not_calibrated_status_with_value_is_rejected(artifacts_iris):
    doc = _meas(artifacts_iris)
    m = next(x for x in doc["measurements"] if x["unit"] == "mm" and x["value"] is not None)
    m["status"] = "not_calibrated"
    assert S.errors("measurements", doc)


def test_ratio_typed_as_mm_is_rejected(artifacts_none):
    doc = _meas(artifacts_none)
    m = next(x for x in doc["measurements"] if x["kind"] == "ratio")
    m["unit"] = "mm"
    assert S.errors("measurements", doc)


def test_unknown_unit_and_status_rejected(artifacts_none):
    doc = _meas(artifacts_none)
    doc["measurements"][0]["unit"] = "inch"
    doc["measurements"][1]["status"] = "great"
    errs = S.errors("measurements", doc)
    assert len(errs) >= 2


# --------------------------------------------------------------------------- negative: calibration
def test_validated_metric_needs_a_report(artifacts_iris):
    doc = J(artifacts_iris.calibration)
    doc["profile"]["status"] = "validated_metric"
    assert S.errors("calibration", doc)                       # experimental, not validated, no report id
    doc["profile"].update(experimental=False, validation_status="validated", validation_report_id=None)
    assert S.errors("calibration", doc)
    doc["profile"]["validation_report_id"] = "rep-2026-11-001"
    doc["profile"]["method"] = "none"                         # still contradictory? iris_prior rule no longer applies
    assert not [e for e in S.errors("calibration", doc) if "validation" in e["message"]]


def test_iris_prior_cannot_claim_validation(artifacts_iris):
    doc = J(artifacts_iris.calibration)
    doc["profile"].update(validation_status="validated", experimental=False)
    assert S.errors("calibration", doc)


def test_not_calibrated_cannot_have_a_scale(artifacts_none):
    doc = J(artifacts_none.calibration)
    doc["profile"]["scale"] = {"mm_per_relative_unit": 130.0, "relative_unit_definition": "x", "relative_uncertainty_1sigma": 0.1}
    assert S.errors("calibration", doc)


def test_metric_status_needs_a_scale(artifacts_iris):
    doc = J(artifacts_iris.calibration)
    doc["profile"]["scale"] = None
    assert S.errors("calibration", doc)


# --------------------------------------------------------------------------- negative: landmarks / quality / scan
def test_coordinate_without_space_or_unit_rejected(artifacts_none):
    doc = J(artifacts_none.landmarks)
    del doc["layers"]["semantic"][0]["unit"]
    assert S.errors("landmarks", doc)
    doc = J(artifacts_none.landmarks)
    doc["layers"]["semantic"][1]["coordinate_space"] = "screen"
    assert S.errors("landmarks", doc)
    doc = J(artifacts_none.landmarks)
    doc["layers"]["fused"]["unit"] = "mm"                        # fused geometry is relative; mm label would be a lie
    assert S.errors("landmarks", doc)


def test_position_mm_with_null_position_rejected(artifacts_iris):
    doc = J(artifacts_iris.landmarks)
    e = next(x for x in doc["layers"]["semantic"] if x["position_mm"])
    e["position"] = None
    assert S.errors("landmarks", doc)


def test_quality_unknown_must_be_null_and_vice_versa(artifacts_none):
    doc = J(artifacts_none.quality)
    doc["dimensions"]["occlusion"]["status"] = "ok"              # null value claimed as 'ok'
    assert S.errors("quality", doc)
    doc = J(artifacts_none.quality)
    doc["dimensions"]["sharpness"]["status"] = "unknown"         # known value claimed as 'unknown'
    assert S.errors("quality", doc)
    doc = J(artifacts_none.quality)
    doc["dimensions"]["overall_score"] = {"value": 0.9, "unit": "ratio", "status": "ok", "formula": "made up"}
    assert S.errors("quality", doc), "no aggregate score dimension allowed"
    doc = J(artifacts_none.quality)
    doc["dimensions"]["sharpness"]["value"] = 1.4
    assert S.errors("quality", doc)


def test_scan_mesh_unit_must_match_metric_flag(artifacts_none):
    doc = J(artifacts_none.scan_json)
    doc["mesh"]["unit_glb"] = "m"                                # uncalibrated mesh labelled metres
    assert S.errors("scan", doc)
    doc = J(artifacts_none.scan_json)
    doc["mesh"]["metric"] = True
    assert S.errors("scan", doc)


def test_scan_cloud_sync_cannot_be_granted(artifacts_none):
    doc = J(artifacts_none.scan_json)
    doc["consent"]["items"]["cloud_sync"]["granted"] = True
    assert S.errors("scan", doc)


def test_training_record_rules(artifacts_none):
    doc = J(artifacts_none.training_record)
    doc["eligible"] = True                                        # synthetic data can never be eligible
    assert S.errors("training_record", doc)
    doc = J(artifacts_none.training_record)
    doc["consent"]["training_export"]["granted"] = False
    assert S.errors("training_record", doc)
    doc = J(artifacts_none.training_record)
    doc["ineligible_reasons"] = []
    assert S.errors("training_record", doc)
