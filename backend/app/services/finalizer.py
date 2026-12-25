"""Scan finalisation: selected frames -> fused model -> measurements -> mesh -> every package artifact (in memory).

Pure function of its inputs (no I/O, no clock beyond `iso()`), so it is fully testable without a server.
Raw frames (JPEG) are returned ONLY when the scan has the separate `store_frames` consent (spec §34).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..config import Settings
from ..engine import landmark_map as lm
from ..engine.calibration import CalibrationProfile, make_profile, none_profile
from ..engine.face_landmarker import ModelInfo
from ..engine.fusion import FusedModel, FusionError, fuse
from ..engine.landmark_mapper import landmarks_document, resolve_all
from ..engine.measurement_engine import compute_measurements
from ..engine.model_export import build_mesh_arrays, glb_bytes, glb_extras, ply_bytes
from ..engine.previews import make_previews
from ..engine.quality_report import build_quality_report
from ..engine.scan_controller import GuidedScanController
from ..utils.common import iso
from ..version import (APP_NAME, APP_VERSION, MAPPING_VERSION, MEASUREMENT_DEFINITION_VERSION, PACKAGE_VERSION,
                       POLICY_VERSION, SCHEMA_VERSIONS)


class InsufficientData(RuntimeError):
    """Not enough valid frames to build a model (e.g. no frontal view was ever captured)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Consent:
    processing: bool = True
    store_frames: bool = False
    training_export: bool = False
    policy_version: str = POLICY_VERSION
    granted_at: Optional[str] = None

    def as_dict(self) -> dict:
        ts = self.granted_at
        return {"policy_version": self.policy_version, "items": {
            "processing": {"granted": self.processing, "granted_at": ts, "required": True},
            "store_frames": {"granted": self.store_frames, "granted_at": ts if self.store_frames else None,
                             "required": False},
            "training_export": {"granted": self.training_export, "granted_at": ts if self.training_export else None,
                                "required": False},
            "cloud_sync": {"granted": False, "granted_at": None, "required": False,
                           "note": "not available in the local MVP"},
        }}


@dataclass
class ScanInputs:
    scan_id: str
    created_at: str
    settings: Settings
    model_info: ModelInfo
    controller: GuidedScanController
    counters: dict
    consent: Consent
    device: dict = field(default_factory=dict)
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    calibration_provider: str = "none"
    interrupted: bool = False
    interruption: Optional[dict] = None
    finalize_reason: str = "completed"          # completed | stopped_by_user | interrupted


@dataclass
class ScanArtifacts:
    scan_json: dict
    landmarks: dict
    measurements: dict
    quality: dict
    calibration: dict
    glb: bytes
    ply: bytes
    previews: dict[str, bytes]
    frames: dict[str, bytes]
    training_record: Optional[dict]
    training_landmarks: Optional[dict]
    summary: dict
    fused: FusedModel = None          # type: ignore[assignment]


def build_artifacts(inp: ScanInputs) -> ScanArtifacts:
    ctrl = inp.controller
    selected = ctrl.selected()
    if "front" not in selected:
        raise InsufficientData("no_front_view", "No acceptable frontal frame was captured; a model cannot be built.")
    candidates = [c for stage in selected.values() for c in stage]
    try:
        fused = fuse(candidates)
    except FusionError as exc:
        raise InsufficientData("fusion_failed", str(exc)) from exc

    synthetic = inp.model_info.synthetic
    device_profile = {"device": inp.device.get("user_agent_summary"), "capture": inp.device.get("actual"),
                      "facing_mode": inp.device.get("facing_mode")}
    cal: CalibrationProfile = make_profile(inp.calibration_provider, fused, device_profile)
    resolved = resolve_all(fused, inp.settings.guided.min_measurement_confidence)
    lm_doc = landmarks_document(inp.scan_id, inp.model_info, candidates, fused, cal, resolved)
    meas = compute_measurements(fused, cal, min_confidence=inp.settings.guided.min_measurement_confidence)
    thresholds = inp.settings.thresholds_record()
    quality = build_quality_report(inp.scan_id, stage_report=ctrl.stage_report(), candidates=candidates, fused=fused,
                                   cal=cal, counters=inp.counters, thresholds=thresholds, synthetic=synthetic,
                                   interrupted=inp.interrupted, required_done=ctrl.required_done)

    # --- model files ---------------------------------------------------------------------------
    metric = cal.is_metric
    scale = (cal.mm_per_relative_unit or 1.0) if metric else 1.0
    mesh_glb = build_mesh_arrays(fused.points, fused.confidence, scale=scale * (0.001 if metric else 1.0))
    mesh_ply = build_mesh_arrays(fused.points, fused.confidence, scale=scale)
    glb = glb_bytes(mesh_glb, extras=glb_extras(scan_id=inp.scan_id, metric=metric, calibration_profile_id=cal.id if metric else None,
                                                synthetic=synthetic, calibration_status=cal.status))
    ply = ply_bytes(mesh_ply, scan_id=inp.scan_id, unit="mm" if metric else "relative_unit", metric=metric, synthetic=synthetic)
    caption = f"scan {inp.scan_id[:8]}" + ("" if metric else " - relative units (not calibrated)")
    previews = make_previews(fused.points, fused.confidence, synthetic=synthetic, caption=caption)

    # --- optional files (separate consent) ---------------------------------------------------------
    frames: dict[str, bytes] = {}
    if inp.consent.store_frames:
        for c in sorted(candidates, key=lambda c: (c.stage, c.frame_id)):
            if c.jpeg:
                frames[f"{c.stage}_{c.frame_id:06d}.jpg"] = c.jpeg
    selected_frames = [{
        "frame_id": c.frame_id, "stage": c.stage, "received_at": c.received_at, "pose": c.pose.as_dict(),
        "score": c.score, "quality": {"status": c.quality.status, "dims": c.quality.dims},
        "image_size": {"width": c.image_size[0], "height": c.image_size[1]},
        "image_file": f"frames/{c.stage}_{c.frame_id:06d}.jpg" if f"{c.stage}_{c.frame_id:06d}.jpg" in frames else None,
    } for c in sorted(candidates, key=lambda c: (c.stage, c.frame_id))]

    training_record = training_landmarks = None
    if inp.consent.training_export:
        reasons = []
        if synthetic:
            reasons.append("synthetic_data")
        if quality["status"] != "acceptable":
            reasons.append(f"quality_{quality['status']}")
        if not ctrl.required_done:
            reasons.append("required_stages_incomplete")
        training_record = {
            "schema_version": SCHEMA_VERSIONS["training_record"], "record_type": "face_geometry_training_record",
            "scan_id": inp.scan_id, "created_at": iso(),
            "eligible": not reasons, "ineligible_reasons": reasons,
            "provenance": {"app": f"{APP_NAME} {APP_VERSION}", "model": inp.model_info.as_dict(),
                           "mapping_version": MAPPING_VERSION, "measurement_definition_version": MEASUREMENT_DEFINITION_VERSION,
                           "schema_versions": SCHEMA_VERSIONS, "calibration_status": cal.status,
                           "device": inp.device.get("user_agent_summary"), "synthetic": synthetic},
            "consent": {"training_export": inp.consent.as_dict()["items"]["training_export"],
                        "policy_version": inp.consent.policy_version,
                        "scope": "Local research/model-development use by the operator of this installation only."},
            "license": {"identifier": "LicenseRef-FaceScan-ConsentScoped",
                        "description": "Use is limited to the consent scope above; no redistribution, no sale, no "
                                       "re-identification attempts, no biometric identification/verification."},
            "inclusion_criteria": ["training_export consent granted", "quality.status == acceptable",
                                   "all required guided stages complete", "not synthetic data"],
            "usage_limits": ["Not for identification or verification of a person.", "Not for medical, diagnostic or "
                             "aesthetic scoring.", "Do not combine with other data to re-identify the subject."],
            "reidentification_note": "Face geometry can be re-identifiable even after removing the name and account id.",
            "files": ["training/landmarks_training.json"], "contains_images": False,
        }
        training_landmarks = {"schema_version": SCHEMA_VERSIONS["landmarks"], "scan_id": inp.scan_id,
                              "coordinate_space": "face_local_3d", "unit": "relative_unit",
                              "scale_reference": fused.scale_reference, "points": lm_doc["layers"]["fused"]["points"],
                              "confidence": lm_doc["layers"]["fused"]["confidence"], "mapping_version": MAPPING_VERSION}

    # --- scan.json ----------------------------------------------------------------------------------
    n_tri = int(len(lm.TRIANGLES))
    scan_json = {
        "schema_version": SCHEMA_VERSIONS["scan"], "scan_id": inp.scan_id, "created_at": inp.created_at,
        "started_at": inp.started_at, "completed_at": inp.ended_at or iso(),
        "status": "interrupted" if inp.interrupted else "completed", "finalize_reason": inp.finalize_reason,
        "interruption": inp.interruption,
        "app": {"name": APP_NAME, "version": APP_VERSION, "package_version": PACKAGE_VERSION},
        "engine": {"provider": inp.model_info.provider, "synthetic": synthetic, "model": inp.model_info.as_dict(),
                   "mapping_version": MAPPING_VERSION, "measurement_definition_version": MEASUREMENT_DEFINITION_VERSION,
                   "fusion": {"method": "weighted_rigid_alignment_visibility_weighted_mean",
                              "views": len(fused.views), "frame_ids": fused.frame_ids}},
        "capture": {"device": inp.device, "frame_counts": {k: inp.counters.get(k, 0) for k in (
            "frames_received", "frames_processed", "frames_dropped", "frames_rejected_protocol")},
                    "rates": inp.counters.get("rates", {})},
        "guided_scan": {"stages": ctrl.stage_report(), "required_stages_complete": ctrl.required_done},
        "selected_frames": selected_frames,
        "quality_summary": {"status": quality["status"], "limitations": [x["code"] for x in quality["limitations"]],
                            "file": "quality.json"},
        "calibration": {"status": cal.status, "method": cal.method, "profile_id": cal.id,
                        "experimental": cal.experimental, "file": "calibration.json"},
        "mesh": {"status": "approximate", "vertex_count": int(lm.MESH_VERTEX_COUNT), "triangle_count": n_tri,
                 "landmark_count": int(fused.n_points), "coordinate_space": "face_local_3d",
                 "unit_glb": "m" if metric else "relative_unit", "unit_ply": "mm" if metric else "relative_unit",
                 "metric": metric, "files": {"glb": "face_model.glb", "ply": "geometry.ply"}},
        "consent": inp.consent.as_dict(),
        "thresholds": thresholds,
    }
    summary = {"status": scan_json["status"], "quality_status": quality["status"], "calibration_status": cal.status,
               "provider": inp.model_info.provider, "synthetic": synthetic, "measurement_status_counts": meas["status_counts"],
               "selected_frames": len(selected_frames), "stages_done": [s["key"] for s in ctrl.stage_report() if s["status"] == "done"]}
    return ScanArtifacts(scan_json, lm_doc, meas, quality, cal.as_dict(), glb, ply, previews, frames,
                         training_record, training_landmarks, summary, fused)
