"""Versioned measurement definitions + status logic (spec §9, §32, §33).

Policy (spec §33.3):
  * Distances are metric measurements: `value` (mm) is null unless a metric calibration exists; the dimensionless
    `relative` block (size in face widths) is always provided. Ratios / symmetry are non-metric and never carry mm.
  * Every measurement records method, formula, input landmark ids, definition version, status, unit, uncertainty.
  * The name of a measurement always means the SAME geometry: definitions below are versioned together.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..version import MEASUREMENT_DEFINITION_VERSION, SCHEMA_VERSIONS
from . import landmark_map as lm
from .calibration import CalibrationProfile
from .fusion import FusedModel
from .landmark_mapper import Resolved, resolve_all

STATUSES = ("available", "estimated", "not_calibrated", "not_visible", "low_confidence", "not_available",
            "failed_validation")
MM_FACE_WIDTH_RANGE = (90.0, 220.0)
DISCLAIMER_FA = ("شاخص‌های هندسی توصیفی‌اند؛ معیار زیبایی، تشخیص پزشکی یا ارزیابی سلامت نیستند و نقاط مش MediaPipe "
                 "با نقاط آناتومیک بالینی دقیقاً یکی نیستند.")


@dataclass(frozen=True)
class DistanceDef:
    key: str
    name_fa: str
    category: str
    a: str
    b: str
    rel_range: tuple[float, float]
    note: Optional[str] = None


DISTANCES: tuple[DistanceDef, ...] = (
    DistanceDef("face_width", "عرض صورت", "width", "right_face_edge", "left_face_edge", (1.0, 1.0),
                "فاصلهٔ نقاط لبهٔ مش (۲۳۴ و ۴۵۴)؛ عرض دوگونه‌ای (bizygomatic) بالینی نیست."),
    DistanceDef("face_height", "ارتفاع صورت", "length", "forehead_top", "chin_bottom", (0.9, 2.2),
                "از بالاترین نقطهٔ مش (۱۰، نه خط رویش مو) تا پایین چانه (۱۵۲)."),
    DistanceDef("interocular_distance", "فاصلهٔ مراکز عنبیه‌ها", "width", "right_iris_center", "left_iris_center",
                (0.2, 0.6), "فاصلهٔ بین مرکز دو عنبیه (۴۶۸ و ۴۷۳)؛ برابر IPD بالینی تضمین نمی‌شود."),
    DistanceDef("inner_canthal_distance", "فاصلهٔ گوشه‌های داخلی چشم‌ها", "width", "right_eye_inner",
                "left_eye_inner", (0.1, 0.4)),
    DistanceDef("outer_canthal_distance", "فاصلهٔ گوشه‌های خارجی چشم‌ها", "width", "right_eye_outer",
                "left_eye_outer", (0.4, 0.9)),
    DistanceDef("nose_width", "عرض بینی", "width", "right_nose_alar", "left_nose_alar", (0.15, 0.45)),
    DistanceDef("nose_length", "طول بینی", "length", "nasal_root", "nose_tip", (0.15, 0.6),
                "از ریشهٔ بینی (۱۶۸) تا نوک بینی (۱)."),
    DistanceDef("mouth_width", "عرض دهان", "width", "right_mouth_corner", "left_mouth_corner", (0.25, 0.7)),
    DistanceDef("cheek_width", "عرض گونه‌ها (کانتور)", "width", "right_cheek", "left_cheek", (0.6, 1.05),
                "فاصلهٔ دو نقطهٔ کانتور گونه (۹۳ و ۳۲۳)."),
    DistanceDef("jaw_width", "عرض فک (کانتور)", "width", "right_jaw", "left_jaw", (0.4, 1.0),
                "فاصلهٔ دو نقطهٔ کانتور فک (۵۸ و ۲۸۸)."),
)


@dataclass(frozen=True)
class RatioDef:
    key: str
    name_fa: str
    numerator: str
    denominator: str
    rng: tuple[float, float]


RATIOS: tuple[RatioDef, ...] = (
    RatioDef("face_height_to_width_ratio", "نسبت ارتفاع به عرض صورت", "face_height", "face_width", (0.9, 2.2)),
    RatioDef("nose_width_to_face_width_ratio", "نسبت عرض بینی به عرض صورت", "nose_width", "face_width", (0.15, 0.45)),
    RatioDef("mouth_width_to_face_width_ratio", "نسبت عرض دهان به عرض صورت", "mouth_width", "face_width", (0.25, 0.7)),
    RatioDef("interocular_to_face_width_ratio", "نسبت فاصلهٔ عنبیه‌ها به عرض صورت", "interocular_distance",
             "face_width", (0.2, 0.6)),
)
THIRDS = (("facial_thirds_upper_ratio", "سوم بالایی صورت (مش)", "forehead_top", "brow_line_midpoint"),
          ("facial_thirds_middle_ratio", "سوم میانی صورت (مش)", "brow_line_midpoint", "subnasale"),
          ("facial_thirds_lower_ratio", "سوم پایینی صورت (مش)", "subnasale", "chin_bottom"))
THIRDS_RANGE = (0.1, 0.6)
SYMMETRY_RANGE = (0.5, 1.0)


# ------------------------------------------------------------------------------------------------
def decide_status(*, kind: str, inputs_visible: bool, value: Optional[float],
                  valid_range: Optional[tuple[float, float]], calibration_status: str,
                  confidence: Optional[float], min_confidence: float) -> str:
    """Single, testable status rule (precedence: not_visible > not_available > failed_validation >
    not_calibrated (metric only) > low_confidence > estimated/available)."""
    if not inputs_visible:
        return "not_visible"
    if value is None or not math.isfinite(value):
        return "not_available"
    if valid_range is not None and not (valid_range[0] - 1e-9 <= value <= valid_range[1] + 1e-9):
        return "failed_validation"
    if kind == "metric_distance":
        if calibration_status == "validated_metric":
            base = "available"
        elif calibration_status in ("metric_estimated", "scale_calibrated"):
            base = "estimated"
        else:
            return "not_calibrated"
    else:
        base = "available"
    if confidence is not None and confidence < min_confidence:
        return "low_confidence"
    return base


def _dist(ra: Resolved, rb: Resolved) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """(distance, sigma, confidence) between two resolved landmarks in relative units."""
    if ra.position is None or rb.position is None:
        return None, None, None
    d = float(np.linalg.norm(ra.position - rb.position))
    sig = None if ra.sigma is None or rb.sigma is None else float(math.hypot(ra.sigma, rb.sigma))
    conf = None if ra.confidence is None or rb.confidence is None else float(min(ra.confidence, rb.confidence))
    return d, sig, conf


def _expr_warnings(flags: list[str], touches_eyes: bool, touches_mouth: bool) -> list[dict]:
    out = []
    if touches_eyes and "eyes_closed" in flags:
        out.append({"code": "expression_not_neutral", "message": "در برخی فریم‌ها چشم‌ها بسته بوده‌اند."})
    if touches_mouth and "mouth_open" in flags:
        out.append({"code": "expression_not_neutral", "message": "در برخی فریم‌ها دهان باز بوده است."})
    return out


def _uncertainty(value: Optional[float], unit: str, basis: str) -> Optional[dict]:
    if value is None or not math.isfinite(value):
        return None
    return {"value": float(value), "unit": unit, "kind": "estimated_1sigma", "basis": basis}


# ------------------------------------------------------------------------------------------------
def compute_measurements(model: FusedModel, cal: CalibrationProfile, *, min_confidence: float = 0.5) -> dict:
    res = resolve_all(model, min_confidence)
    out: list[dict] = []
    dist_cache: dict[str, tuple[Optional[float], Optional[float], Optional[float], bool]] = {}

    common = {"definition_version": MEASUREMENT_DEFINITION_VERSION, "coordinate_space": "face_local_3d",
              "calibration_profile_id": cal.id if cal.is_metric else None}

    for d in DISTANCES:
        ra, rb = res[d.a], res[d.b]
        dist, sig, conf = _dist(ra, rb)
        visible = ra.visible and rb.visible
        dist_cache[d.key] = (dist, sig, conf, visible)
        rel_range = None if d.key == "face_width" else d.rel_range
        status = decide_status(kind="metric_distance", inputs_visible=visible, value=dist, valid_range=rel_range,
                               calibration_status=cal.status, confidence=conf, min_confidence=min_confidence)
        value = unc = None
        basis = "frame_and_view_spread"
        if status in ("estimated", "available", "low_confidence") and cal.is_metric and dist is not None:
            s = cal.mm_per_relative_unit
            value = dist * s
            parts = [dist * s * (cal.relative_uncertainty or 0.0)]
            if sig is not None:
                parts.append(sig * s)
            unc = _uncertainty(float(np.sqrt(np.sum(np.square(parts)))), "mm",
                               "quadrature(scale_uncertainty, landmark_spread)")
            if cal.relative_uncertainty is None:
                unc = None
            if value is not None and not (MM_FACE_WIDTH_RANGE[0] * d.rel_range[0] <= value <= MM_FACE_WIDTH_RANGE[1] * d.rel_range[1]):
                status, value, unc = "failed_validation", None, None
        warnings = _expr_warnings(model.advisory_flags, "eye" in d.a or "iris" in d.a, "mouth" in d.a)
        if sig is None and visible:
            warnings.append({"code": "uncertainty_unknown", "message": "پراکندگی بین فریم‌ها قابل برآورد نبود."})
        if cal.experimental and cal.is_metric:
            warnings.append({"code": "experimental_calibration", "message": "کالیبراسیون آزمایشی و اعتبارسنجی‌نشده است."})
        rel_unc = None if sig is None else _uncertainty(sig, "ratio", basis)
        out.append({
            "id": f"m_{d.key}", "key": d.key, "name_fa": d.name_fa, "category": d.category, "kind": "metric_distance",
            "group": None, "value": value, "unit": "mm", "status": status, "uncertainty": unc,
            "relative": None if dist is None else {"value": dist, "unit": "ratio", "reference": "face_width",
                                                    "uncertainty": rel_unc},
            "confidence": conf, "method": "euclidean_distance_3d",
            "formula": f"|| P({d.a}) - P({d.b}) ||", "input_landmark_ids": [d.a, d.b],
            "definition_note": d.note, "warnings": warnings, **common})

    for r in RATIOS:
        num, den = dist_cache[r.numerator], dist_cache[r.denominator]
        ok = num[3] and den[3] and num[0] is not None and den[0] not in (None, 0.0)
        value = (num[0] / den[0]) if ok else None
        conf = None if not ok or num[2] is None or den[2] is None else min(num[2], den[2])
        sig = None
        if ok and num[1] is not None and den[1] is not None and num[0] > 0:
            sig = value * math.hypot(num[1] / num[0], den[1] / den[0])
        status = decide_status(kind="ratio", inputs_visible=num[3] and den[3], value=value, valid_range=r.rng,
                               calibration_status=cal.status, confidence=conf, min_confidence=min_confidence)
        a = next(d for d in DISTANCES if d.key == r.numerator)
        b = next(d for d in DISTANCES if d.key == r.denominator)
        out.append({
            "id": f"m_{r.key}", "key": r.key, "name_fa": r.name_fa, "category": "ratio", "kind": "ratio",
            "group": None, "value": value, "unit": "ratio", "status": status,
            "uncertainty": _uncertainty(sig, "ratio", "first_order_propagation_of_landmark_spread"),
            "relative": None, "confidence": conf, "method": "ratio_of_distances",
            "formula": f"{r.numerator} / {r.denominator}",
            "input_landmark_ids": sorted({a.a, a.b, b.a, b.b}, key=[a.a, a.b, b.a, b.b].index),
            "definition_note": None,
            "warnings": _expr_warnings(model.advisory_flags, "interocular" in r.key, "mouth" in r.key), **common})

    # facial thirds: vertical (face_local Y) extents of three mesh-based segments, as shares of their sum
    segs = []
    for key, name_fa, top, bottom in THIRDS:
        rt, rb = res[top], res[bottom]
        ok = rt.visible and rb.visible
        h = abs(float(rt.position[1] - rb.position[1])) if ok else None
        sg = None if not ok or rt.sigma is None or rb.sigma is None else math.hypot(rt.sigma, rb.sigma)
        cf = None if not ok or rt.confidence is None or rb.confidence is None else min(rt.confidence, rb.confidence)
        segs.append((key, name_fa, top, bottom, ok, h, sg, cf))
    total_ok = all(s[4] for s in segs) and sum(s[5] for s in segs) > 0
    total = sum(s[5] for s in segs) if total_ok else None
    for key, name_fa, top, bottom, ok, h, sg, cf in segs:
        value = (h / total) if total_ok else None
        sig = None if not total_ok or any(s[6] is None for s in segs) else \
            value * math.hypot(sg / max(h, 1e-9), math.sqrt(sum(s[6] ** 2 for s in segs)) / total)
        confs = [s[7] for s in segs]
        conf = None if not total_ok or any(c is None for c in confs) else min(confs)
        status = decide_status(kind="ratio", inputs_visible=total_ok, value=value, valid_range=THIRDS_RANGE,
                               calibration_status=cal.status, confidence=conf, min_confidence=min_confidence)
        out.append({
            "id": f"m_{key}", "key": key, "name_fa": name_fa, "category": "proportion", "kind": "ratio",
            "group": "facial_thirds", "value": value, "unit": "ratio", "status": status,
            "uncertainty": _uncertainty(sig, "ratio", "first_order_propagation_of_landmark_spread"),
            "relative": None, "confidence": conf, "method": "vertical_extent_share",
            "formula": f"|y({top}) - y({bottom})| / sum of the three vertical extents (forehead_top, "
                       f"brow_line_midpoint, subnasale, chin_bottom)",
            "input_landmark_ids": ["forehead_top", "brow_line_midpoint", "subnasale", "chin_bottom"],
            "definition_note": "تقسیم سه‌گانهٔ مبتنی بر مش (از بالای مش، نه خط رویش مو)؛ با سه‌گانهٔ بالینی برابر نیست.",
            "warnings": [], **common})

    sym_value, sym_sig, sym_conf, n_pairs = _symmetry(model)
    sym_status = decide_status(kind="symmetry", inputs_visible=n_pairs >= 8, value=sym_value, valid_range=SYMMETRY_RANGE,
                               calibration_status=cal.status, confidence=sym_conf, min_confidence=min_confidence)
    sym_warn = [] if n_pairs >= 8 else [{"code": "few_pairs", "message": "تعداد جفت نقاط قابل‌مقایسه کم است."}]
    out.append({
        "id": "m_bilateral_symmetry", "key": "bilateral_symmetry", "name_fa": "تقارن دوطرفه", "category": "symmetry",
        "kind": "symmetry", "group": None, "value": sym_value, "unit": "ratio", "status": sym_status,
        "uncertainty": _uncertainty(sym_sig, "ratio", "mean_pair_confidence_spread"),
        "relative": None, "confidence": sym_conf, "method": "mirror_pair_residual",
        "formula": "1 - mean_i( || L_i - reflect(R_i) || ) over mirror pairs, reflection in the best-fit "
                   "mid-sagittal plane, in face widths",
        "input_landmark_ids": [], "definition_note": "۱ = کاملاً متقارن نسبت به صفحهٔ میانی برآوردشده؛ "
                                                      "فقط نقاط متناظر مش، نه کل بافت صورت.",
        "warnings": sym_warn + _expr_warnings(model.advisory_flags, True, True), **common})

    counts: dict[str, int] = {}
    for m in out:
        counts[m["status"]] = counts.get(m["status"], 0) + 1
    return {
        "schema_version": SCHEMA_VERSIONS["measurements"], "definition_version": MEASUREMENT_DEFINITION_VERSION,
        "coordinate_space": "face_local_3d", "reference_unit": "relative_unit (face width = 1)",
        "calibration_status": cal.status, "calibration_profile_id": cal.id,
        "unit_policy": "mm values exist only with a metric calibration profile; otherwise value is null and "
                       "status is not_calibrated. Ratios and relative sizes are dimensionless.",
        "disclaimer": DISCLAIMER_FA, "status_counts": counts, "measurements": out,
    }


def _symmetry(model: FusedModel) -> tuple[Optional[float], Optional[float], Optional[float], int]:
    pairs = lm.MIRROR_PAIRS[(lm.MIRROR_PAIRS < model.n_points).all(axis=1)]
    pairs = pairs[model.visible[pairs[:, 0]] & model.visible[pairs[:, 1]]]
    if len(pairs) < 8:
        return None, None, None, len(pairs)
    R, L = model.points[pairs[:, 0]], model.points[pairs[:, 1]]
    n = (L - R).mean(axis=0)
    n /= max(np.linalg.norm(n), 1e-12)
    c = ((L + R) / 2.0).mean(axis=0)
    reflected = R - 2.0 * ((R - c) @ n)[:, None] * n[None, :]
    residual = np.linalg.norm(L - reflected, axis=1)
    value = float(1.0 - residual.mean())
    pc = np.minimum(model.confidence[pairs[:, 0]], model.confidence[pairs[:, 1]])
    conf = float(np.nanmean(pc)) if np.isfinite(pc).any() else None
    sig = None
    ps = np.hypot(model.sigma[pairs[:, 0]], model.sigma[pairs[:, 1]])
    if np.isfinite(ps).any():
        sig = float(np.nanmean(ps) / math.sqrt(len(pairs)))
    return value, sig, conf, len(pairs)
