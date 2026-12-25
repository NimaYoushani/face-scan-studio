"""Metric calibration (spec §33): the MVP is `not_calibrated` by default.

Statuses: not_calibrated | scale_calibrated | metric_estimated | validated_metric.
`validated_metric` must never be produced until an independent validation procedure exists (spec §6.6/§33.3):
this module therefore NEVER returns it. The optional `iris_prior` provider is EXPERIMENTAL: it estimates a scale
from the average human iris diameter (11.7 mm +- 0.5 mm, population prior) - the error is person-dependent and
unvalidated, so its output is labelled `metric_estimated` and every mm value carries an uncertainty.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..utils.common import iso, new_id
from ..version import SCHEMA_VERSIONS
from . import landmark_map as lm
from .fusion import FusedModel

STATUSES = ("not_calibrated", "scale_calibrated", "metric_estimated", "validated_metric")
IRIS_PRIOR_MM = 11.7
IRIS_PRIOR_SD_MM = 0.5
IRIS_MIN_VISIBLE_WEIGHT = 0.5
# Systematic error of the landmark model that averaging cannot remove (perspective: features nearer to the camera
# look larger; measured -5.3 % on the synthetic fixture). Replace by a validated number in phase 7 (spec §36).
MODEL_ERROR_FLOOR = 0.05


@dataclass
class CalibrationProfile:
    id: str
    method: str                              # none | iris_prior
    status: str
    mm_per_relative_unit: Optional[float] = None
    relative_uncertainty: Optional[float] = None       # 1-sigma, fraction of the scale
    experimental: bool = False
    validation_status: str = "not_validated"           # not_validated | validated
    validation_report_id: Optional[str] = None
    parameters: dict = field(default_factory=dict)
    device_profile: dict = field(default_factory=dict)
    limitations: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    created_at: str = ""
    version: str = "1.0"

    @property
    def is_metric(self) -> bool:
        return self.status in ("scale_calibrated", "metric_estimated", "validated_metric") and bool(self.mm_per_relative_unit)

    def as_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSIONS["calibration"],
            "profile": {
                "id": self.id, "method": self.method, "status": self.status, "version": self.version,
                "experimental": self.experimental, "validation_status": self.validation_status,
                "validation_report_id": self.validation_report_id, "created_at": self.created_at,
                "scale": None if not self.is_metric else {
                    "mm_per_relative_unit": self.mm_per_relative_unit,
                    "relative_unit_definition": "distance between landmarks 234 and 454 of the fused model",
                    "relative_uncertainty_1sigma": self.relative_uncertainty},
                "parameters": self.parameters, "device_profile": self.device_profile,
            },
            "limitations": self.limitations, "warnings": self.warnings,
        }


NONE_LIMITATIONS = [
    "No metric calibration: distances are reported only as ratios and relative sizes (face width = 1).",
    "Millimetre values are intentionally null (status not_calibrated) until a validated calibration profile exists.",
]
IRIS_LIMITATIONS = [
    "EXPERIMENTAL: scale derived from the population-average iris diameter (11.7 mm +- 0.5 mm); the real iris "
    "diameter of a person differs, which directly scales every millimetre value.",
    "Not validated against an independent reference measurement (validation_status = not_validated).",
    "Landmark z-values are relative; 3D distances inherit the landmark model's depth error.",
    "Not a medical, diagnostic or biometric-identification measurement.",
]


def none_profile(device_profile: Optional[dict] = None, *, warnings: Optional[list] = None) -> CalibrationProfile:
    return CalibrationProfile(id=new_id(), method="none", status="not_calibrated", device_profile=device_profile or {},
                              limitations=list(NONE_LIMITATIONS), warnings=list(warnings or []), created_at=iso())


def iris_diameter_relative(model: FusedModel) -> tuple[Optional[float], Optional[float]]:
    """(mean iris diameter, its 1-sigma uncertainty) in relative units, or (None, None) if the iris is unusable."""
    diam, sig = [], []
    for side in ("right", "left"):
        idx = lm.IRIS[side]["boundary"]
        if max(idx) >= model.n_points or not model.visible[idx].all() or model.weight_sum[idx].min() < IRIS_MIN_VISIBLE_WEIGHT:
            continue
        b = model.points[idx]
        # the 4 boundary points follow the iris outline, so (0,2) and (1,3) are opposite points
        diam.append(float(np.mean([np.linalg.norm(b[0] - b[2]), np.linalg.norm(b[1] - b[3])])))
        s = model.sigma[idx]
        if np.isfinite(s).all():
            # d = |b0-b2| has sigma sqrt(2)*s; averaging the two diameters of one iris gives s again
            sig.append(float(np.sqrt(np.mean(s ** 2))))
    if not diam:
        return None, None
    d_sigma = float(np.sqrt(np.sum(np.square(sig))) / len(sig)) if len(sig) == len(diam) else None
    return float(np.mean(diam)), d_sigma


def iris_prior_profile(model: FusedModel, device_profile: Optional[dict] = None) -> CalibrationProfile:
    d_rel, d_sig = iris_diameter_relative(model)
    if d_rel is None or d_rel <= 1e-6:
        return none_profile(device_profile, warnings=["iris_prior calibration requested but the iris landmarks "
                                                      "were not usable; scan stays not_calibrated"])
    scale = IRIS_PRIOR_MM / d_rel
    rel_prior = IRIS_PRIOR_SD_MM / IRIS_PRIOR_MM
    rel_landmark = (d_sig / d_rel) if d_sig is not None else 0.0
    rel_u = float(np.sqrt(rel_prior ** 2 + rel_landmark ** 2 + MODEL_ERROR_FLOOR ** 2))
    warnings = ["experimental_calibration"]
    if d_sig is None:
        warnings.append("landmark_jitter_not_included_in_uncertainty")
    return CalibrationProfile(
        id=new_id(), method="iris_prior", status="metric_estimated", mm_per_relative_unit=scale,
        relative_uncertainty=rel_u, experimental=True, validation_status="not_validated",
        parameters={"iris_prior_mm": IRIS_PRIOR_MM, "iris_prior_sd_mm": IRIS_PRIOR_SD_MM,
                    "measured_iris_diameter_relative_unit": d_rel,
                    "measured_iris_diameter_sigma_relative_unit": d_sig,
                    "model_error_floor_relative": MODEL_ERROR_FLOOR,
                    "uncertainty_basis": "quadrature(prior_sd/prior, landmark_sigma/diameter, model_error_floor)"},
        device_profile=device_profile or {}, limitations=list(IRIS_LIMITATIONS), warnings=warnings, created_at=iso())


def make_profile(provider: str, model: FusedModel, device_profile: Optional[dict] = None) -> CalibrationProfile:
    provider = (provider or "none").lower()
    if provider == "none":
        return none_profile(device_profile)
    if provider == "iris_prior":
        return iris_prior_profile(model, device_profile)
    raise ValueError(f"unknown calibration provider '{provider}'")
