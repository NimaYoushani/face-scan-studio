"""Session-level quality report (spec §34): independent dimensions, unknown = null, NO hidden aggregate score.

Every dimension has a documented formula (docs/DATA_DICTIONARY.md) and a reporting band:
    ok >= 0.6 | limited >= 0.3 | poor < 0.3 | unknown (null)
The overall `status` is a RULE over these dimensions, not a weighted score:
    insufficient : no frame of the required 'front' stage was captured (no model can be built)
    limited      : a required stage is missing, or a known dimension is < 0.3
    acceptable   : otherwise
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from ..version import SCHEMA_VERSIONS
from .calibration import CalibrationProfile
from .fusion import FusedModel, view_consistency
from .scan_controller import Candidate

OK_MIN, LIMITED_MIN = 0.6, 0.3
STATUS_RULE = ("insufficient: no front view; limited: a required stage is missing or any known dimension < 0.3; "
               "acceptable: otherwise. No aggregate score is computed.")
STAGE_NAME_FA = {"front": "روبه‌رو", "turn_left": "چرخش به چپ", "turn_right": "چرخش به راست",
                 "look_up": "سر بالا", "look_down": "سر پایین", "final_check": "بررسی نهایی"}


DIM_NAME_FA = {
    "face_detection": "تشخیص چهره", "landmark_visibility": "دیده‌شدن نقاط چهره", "pose_coverage": "پوشش زاویه‌ها",
    "sharpness": "وضوح تصویر", "exposure": "نوردهی", "occlusion": "پوشیدگی چهره", "temporal_stability": "پایداری در زمان",
    "multi_view_consistency": "هم‌خوانی نماها",
}

def _band(v: Optional[float]) -> str:
    if v is None:
        return "unknown"
    return "ok" if v >= OK_MIN else "limited" if v >= LIMITED_MIN else "poor"


def _dim(value: Optional[float], formula: str, raw: Optional[dict] = None) -> dict:
    return {"value": None if value is None else float(value), "unit": "ratio", "status": _band(value),
            "formula": formula, "raw": raw or {}}


def _median(vals: list) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return float(np.median(vals)) if vals else None


def build_quality_report(scan_id: str, *, stage_report: list[dict], candidates: list[Candidate], fused: Optional[FusedModel],
                         cal: CalibrationProfile, counters: dict, thresholds: dict, synthetic: bool,
                         interrupted: bool, required_done: bool) -> dict:
    processed = counters.get("frames_processed", 0)
    detected = counters.get("frames_face_detected", 0)
    done = [s for s in stage_report if s["status"] == "done"]
    front_done = any(s["key"] == "front" and s["status"] == "done" for s in stage_report) or \
        any(c.stage == "front" for c in candidates)
    dims = {
        "face_detection": _dim(detected / processed if processed else None,
                               "frames_with_a_detected_face / frames_processed (a frame showing several faces counts as "
                               "detected here but is rejected by the multiple_faces warning)",
                               {"frames_face_detected": detected, "frames_processed": processed}),
        "landmark_visibility": _dim(_median([c.quality.dims.get("landmark_visibility") for c in candidates]),
                                    "median over selected frames of (share of mesh landmarks inside the frame, "
                                    "or the model's per-landmark presence when reported)"),
        "pose_coverage": _dim(len(done) / len(stage_report) if stage_report else None,
                              "completed guided stages / all guided stages",
                              {"completed": [s["key"] for s in done],
                               "skipped": [s["key"] for s in stage_report if s["status"] == "skipped"],
                               "pending": [s["key"] for s in stage_report if s["status"] in ("pending", "active")]}),
        "sharpness": _dim(_median([c.quality.dims.get("sharpness") for c in candidates]),
                          "median over selected frames of clamp(laplacian_variance / (2 * min_sharpness))"),
        "exposure": _dim(_median([c.quality.dims.get("exposure") for c in candidates]),
                         "median over selected frames of min(luma_term, clipping_term) (see DATA_DICTIONARY)"),
        "occlusion": _dim(_median([c.quality.dims.get("occlusion") for c in candidates]),
                          "median over selected frames of the share of landmarks reported present; null when the "
                          "model does not report per-landmark presence (unknown, not 'good')"),
        "temporal_stability": _dim(_median([c.quality.dims.get("temporal_stability") for c in candidates]),
                                   "median over selected frames of 1 - clamp(mean landmark shift per frame / "
                                   "face width / max_motion)"),
        "multi_view_consistency": _dim(None if fused is None else view_consistency(fused),
                                       "1 - clamp(median per-view RMS deviation to the fused model / 0.05 face "
                                       "widths); null with fewer than two different views"),
    }
    known = [d["value"] for d in dims.values() if d["value"] is not None]
    if not front_done:
        status = "insufficient"
    elif not required_done or (known and min(known) < LIMITED_MIN):
        status = "limited"
    else:
        status = "acceptable"

    limits: list[dict] = []

    def lim(code: str, text: str) -> None:
        limits.append({"code": code, "message": text})

    for s in stage_report:
        if s["status"] != "done" and s["required"]:
            lim(f"view_missing:{s['key']}", f"نمای «{STAGE_NAME_FA.get(s['key'], s['key'])}» کامل نشد؛ مدل از نماهای کمتر ساخته شد.")
        elif s["status"] == "skipped":
            lim(f"view_skipped:{s['key']}", f"مرحلهٔ اختیاری «{STAGE_NAME_FA.get(s['key'], s['key'])}» انجام نشد.")
    for k, d in dims.items():
        name = DIM_NAME_FA.get(k, k)
        if d["value"] is None:
            lim(f"dimension_unknown:{k}", f"شاخص «{name}» قابل‌اندازه‌گیری نبود و «نامشخص» ثبت شد؛ این نشانهٔ خوب بودن نیست.")
        elif d["status"] == "poor":
            lim(f"dimension_poor:{k}", f"شاخص «{name}» ضعیف است ({d['value']:.2f}).")
    if not cal.is_metric:
        lim("not_calibrated", "کالیبراسیون متریک انجام نشده است؛ اندازه‌ها فقط نسبت و اندازهٔ نسبی‌اند و مقدار mm وجود ندارد.")
    elif cal.experimental:
        lim("experimental_calibration", "مقیاس متریک آزمایشی (بر پایهٔ میانگین قطر عنبیه) و اعتبارسنجی‌نشده است.")
    if interrupted:
        lim("scan_interrupted", "اتصال دوربین حین اسکن قطع شد؛ فقط داده‌های معتبر دریافت‌شده استفاده شد.")
    if synthetic:
        lim("synthetic_demo", "داده تصنیعی (حالت دمو) است و مربوط به هیچ فرد واقعی نیست.")
    if fused is not None and fused.advisory_flags:
        lim("advisory_flags", "هشدارهای غیرمسدودکننده در فریم‌های منتخب: " + ", ".join(fused.advisory_flags))

    return {
        "schema_version": SCHEMA_VERSIONS["quality"], "scan_id": scan_id, "status": status, "status_rule": STATUS_RULE,
        "dimensions": dims, "limitations": limits,
        "frame_counts": {k: counters.get(k, 0) for k in (
            "frames_received", "frames_processed", "frames_dropped", "frames_rejected_protocol",
            "frames_face_detected", "frames_eligible")},
        "frame_quality_status_histogram": counters.get("quality_status_histogram", {}),
        "frame_warning_histogram": counters.get("warning_histogram", {}),
        "rates": counters.get("rates", {}),
        "selected_frames": [{"frame_id": c.frame_id, "stage": c.stage, "score": c.score, "pose": c.pose.as_dict(),
                             "quality": c.quality.full_dict()} for c in sorted(candidates, key=lambda c: (c.stage, c.frame_id))],
        "fusion_views": [] if fused is None else fused.views,
        "thresholds": thresholds,
        "confidence_definition": {"landmark_confidence": "1 - sigma/0.05 (clamped); sigma = weighted spread across "
                                                         "frames/views in face widths; null when < 2 effective samples",
                                  "min_measurement_confidence": thresholds.get("guided", {}).get("min_measurement_confidence")},
    }
