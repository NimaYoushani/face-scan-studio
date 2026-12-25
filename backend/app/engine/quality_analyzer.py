"""Per-frame quality analysis with plain-language reasons (spec §7: say WHY a frame was rejected).

Independent dimensions (spec §34) - unknown values are None, never invented. Documented formulas live in
docs/DATA_DICTIONARY.md chapter 6 (6.1-6.4). All numeric thresholds come from `QualityThresholds` (starting points).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from ..config import QualityThresholds
from ..utils.common import clamp
from . import landmark_map as lm
from .face_landmarker import LandmarkResult

MESSAGES_FA = {
    "no_face": "چهره‌ای دیده نمی‌شود؛ صورت را وسط قاب بیاورید.",
    "multiple_faces": "بیش از یک چهره در تصویر است؛ فقط یک نفر مقابل دوربین باشد.",
    "face_too_small": "صورت کوچک است؛ کمی به دوربین نزدیک‌تر شوید.",
    "face_too_large": "صورت بزرگ است؛ کمی از دوربین دور شوید.",
    "out_of_frame": "بخشی از صورت بیرون از قاب است.",
    "off_center": "صورت را بیشتر وسط قاب بیاورید.",
    "blurry": "تصویر محو است؛ دوربین و سر را ثابت نگه دارید یا نور را بیشتر کنید.",
    "too_dark": "نور کم است؛ به منبع نور نزدیک‌تر شوید.",
    "too_bright": "نور بیش از حد زیاد است؛ از نور مستقیم دور شوید.",
    "overexposed": "بخشی از صورت بیش‌ازحد روشن (سوخته) است؛ نور مستقیم را کم کنید.",
    "underexposed": "بخشی از صورت بیش‌ازحد تاریک است؛ نور را یکنواخت‌تر کنید.",
    "low_contrast": "کنتراست تصویر پایین است؛ نور بهتری فراهم کنید.",
    "motion": "حرکت زیاد است؛ لحظه‌ای ثابت بمانید.",
    "eyes_closed": "چشم‌ها را باز نگه دارید.",
    "mouth_open": "دهان را بسته و حالت چهره را خنثی نگه دارید.",
    "unexpected_landmarks": "خروجی مدل تعداد نقاط غیرمنتظره دارد.",
}

BLOCKING = {"no_face", "multiple_faces", "face_too_small", "face_too_large", "out_of_frame", "off_center",
            "blurry", "too_dark", "too_bright", "overexposed", "underexposed", "motion", "unexpected_landmarks"}

EYE_OPEN_MIN_EAR = 0.12
MOUTH_OPEN_MAX_RATIO = 0.15
GOOD_LUMA = (90.0, 170.0)


@dataclass
class QualityWarning:
    code: str
    severity: str                     # "blocking" | "advisory"
    message: str


@dataclass
class FrameQuality:
    status: str                       # acceptable | warning | rejected | no_face
    warnings: list[QualityWarning] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    dims: dict = field(default_factory=dict)

    @property
    def eligible(self) -> bool:
        return self.status in ("acceptable", "warning")

    def has(self, code: str) -> bool:
        return any(w.code == code for w in self.warnings)

    def as_dict(self) -> dict:
        return {"status": self.status,
                "warnings": [{"code": w.code, "severity": w.severity, "message": w.message} for w in self.warnings]}

    def full_dict(self) -> dict:
        return {**self.as_dict(), "metrics": self.metrics, "dims": self.dims}


def _warn(code: str) -> QualityWarning:
    return QualityWarning(code, "blocking" if code in BLOCKING else "advisory", MESSAGES_FA[code])


def _ear(P: np.ndarray, w: int, h: int, corner_a: int, corner_b: int, up: int, low: int) -> Optional[float]:
    if max(corner_a, corner_b, up, low) >= len(P):
        return None
    s = np.array([w, h], dtype=np.float64)
    horiz = np.linalg.norm((P[corner_a, :2] - P[corner_b, :2]) * s)
    vert = np.linalg.norm((P[up, :2] - P[low, :2]) * s)
    return float(vert / horiz) if horiz > 1e-6 else None


class FrameQualityAnalyzer:
    def __init__(self, thresholds: QualityThresholds):
        self.t = thresholds
        self._prev: Optional[np.ndarray] = None

    def reset(self) -> None:
        self._prev = None

    # ------------------------------------------------------------------------------------------
    def analyze(self, frame_bgr: np.ndarray, result: Optional[LandmarkResult]) -> FrameQuality:
        t = self.t
        if result is None or len(result.points) < lm.MESH_VERTEX_COUNT:
            self._prev = None
            code = "no_face" if result is None else "unexpected_landmarks"
            return FrameQuality("no_face", [_warn(code)], {"num_faces": 0},
                                {"face_detection": 0.0, "landmark_visibility": None, "sharpness": None,
                                 "exposure": None, "occlusion": None, "temporal_stability": None})
        h, w = frame_bgr.shape[:2]
        P = result.points
        mesh = P[:lm.MESH_VERTEX_COUNT]
        px = mesh[:, :2] * np.array([w, h])
        x0, y0 = px.min(axis=0)
        x1, y1 = px.max(axis=0)
        face_h, face_w = float(y1 - y0), float(x1 - x0)
        in_frame = float(np.mean((mesh[:, 0] >= 0) & (mesh[:, 0] <= 1) & (mesh[:, 1] >= 0) & (mesh[:, 1] <= 1)))
        height_ratio = face_h / float(min(w, h))
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        off_center = max(abs(cx - w / 2.0) / w, abs(cy - h / 2.0) / h)

        # image statistics on a small grayscale crop of the face
        pad = 0.1
        ax0, ay0 = int(max(0, x0 - pad * face_w)), int(max(0, y0 - pad * face_h))
        ax1, ay1 = int(min(w, x1 + pad * face_w)), int(min(h, y1 + pad * face_h))
        sharp = luma = clip_hi = clip_lo = contrast = None
        if ax1 - ax0 >= 8 and ay1 - ay0 >= 8:
            crop = cv2.cvtColor(frame_bgr[ay0:ay1, ax0:ax1], cv2.COLOR_BGR2GRAY)
            scale = 256.0 / crop.shape[1]
            if scale < 1.0:
                crop = cv2.resize(crop, (256, max(8, int(round(crop.shape[0] * scale)))), interpolation=cv2.INTER_AREA)
            sharp = float(cv2.Laplacian(crop, cv2.CV_64F).var())
            luma, contrast = float(crop.mean()), float(crop.std())
            clip_hi, clip_lo = float((crop >= 250).mean()), float((crop <= 8).mean())

        motion = None
        if self._prev is not None and len(self._prev) == len(mesh) and face_w > 1:
            motion = float(np.linalg.norm((mesh[:, :2] - self._prev[:, :2]) * np.array([w, h]), axis=1).mean() / face_w)
        self._prev = mesh.copy()

        ear_r = _ear(P, w, h, 33, 133, 159, 145)
        ear_l = _ear(P, w, h, 362, 263, 386, 374)
        mouth_open = None
        if len(P) > 308:
            mw = np.linalg.norm((P[61, :2] - P[291, :2]) * np.array([w, h]))
            mouth_open = float(np.linalg.norm((P[13, :2] - P[14, :2]) * np.array([w, h])) / mw) if mw > 1e-6 else None

        codes: list[str] = []
        if result.num_faces > 1:
            codes.append("multiple_faces")
        if in_frame < t.min_in_frame_ratio:
            codes.append("out_of_frame")
        if height_ratio < t.min_face_height_ratio:
            codes.append("face_too_small")
        if height_ratio > t.max_face_height_ratio:
            codes.append("face_too_large")
        if off_center > t.max_off_center and "out_of_frame" not in codes:
            codes.append("off_center")
        if sharp is not None and sharp < t.min_sharpness:
            codes.append("blurry")
        if luma is not None:
            if luma < t.min_mean_luma:
                codes.append("too_dark")
            elif luma > t.max_mean_luma:
                codes.append("too_bright")
            if clip_hi > t.max_clip_high and "too_bright" not in codes:
                codes.append("overexposed")
            if clip_lo > t.max_clip_low and "too_dark" not in codes:
                codes.append("underexposed")
            if contrast < t.min_contrast:
                codes.append("low_contrast")
        if motion is not None and motion > t.max_motion:
            codes.append("motion")
        eyes = [e for e in (ear_r, ear_l) if e is not None]
        if eyes and min(eyes) < EYE_OPEN_MIN_EAR:
            codes.append("eyes_closed")
        if mouth_open is not None and mouth_open > MOUTH_OPEN_MAX_RATIO:
            codes.append("mouth_open")

        warnings = [_warn(c) for c in codes]
        status = "rejected" if any(x.severity == "blocking" for x in warnings) else ("warning" if warnings else "acceptable")

        presence_score = None
        if result.presence is not None:
            presence_score = float(np.mean(result.presence[:lm.MESH_VERTEX_COUNT] >= 0.5))
        dims = {
            "face_detection": 1.0 if result.num_faces == 1 else 0.5,
            "landmark_visibility": presence_score if presence_score is not None else in_frame,
            "sharpness": None if sharp is None else clamp(sharp / (2.0 * t.min_sharpness)),
            "exposure": None if luma is None else self._exposure(luma, clip_hi, clip_lo),
            "occlusion": presence_score,                 # None unless the model reports per-landmark presence
            "temporal_stability": None if motion is None else clamp(1.0 - motion / t.max_motion),
        }
        metrics = {"num_faces": result.num_faces, "face_height_ratio": face_h / float(min(w, h)),
                   "off_center": off_center, "in_frame_ratio": in_frame, "sharpness": sharp, "mean_luma": luma,
                   "clip_high": clip_hi, "clip_low": clip_lo, "contrast": contrast, "motion": motion,
                   "eye_aspect_ratio_right": ear_r, "eye_aspect_ratio_left": ear_l, "mouth_open_ratio": mouth_open}
        return FrameQuality(status, warnings, metrics, dims)

    def _exposure(self, luma: float, clip_hi: float, clip_lo: float) -> float:
        t = self.t
        lo_good, hi_good = GOOD_LUMA
        if luma < lo_good:
            luma_term = (luma - t.min_mean_luma) / max(lo_good - t.min_mean_luma, 1e-9)
        elif luma > hi_good:
            luma_term = (t.max_mean_luma - luma) / max(t.max_mean_luma - hi_good, 1e-9)
        else:
            luma_term = 1.0
        clip_term = 1.0 - max(clip_hi / max(t.max_clip_high, 1e-9), clip_lo / max(t.max_clip_low, 1e-9))
        return clamp(min(luma_term, clip_term))
