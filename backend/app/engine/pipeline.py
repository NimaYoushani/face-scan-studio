"""One-frame pipeline: landmarks -> pose -> quality -> guided-scan controller (runs on the inference thread)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..config import Settings
from .face_landmarker import LandmarkProvider
from .pose_estimator import PoseEstimate, estimate_pose
from .quality_analyzer import FrameQuality, FrameQualityAnalyzer
from .scan_controller import FrameObservation, GuidedScanController, Guidance


@dataclass
class FrameOutcome:
    frame_id: int
    image_size: tuple[int, int]
    face_detected: bool
    points: Optional[np.ndarray]
    pose: Optional[PoseEstimate]
    quality: FrameQuality
    guidance: Guidance
    inference_ms: float
    num_faces: int = 0


class FramePipeline:
    def __init__(self, settings: Settings, provider: LandmarkProvider, controller: GuidedScanController):
        self.settings, self.provider, self.controller = settings, provider, controller
        self.analyzer = FrameQualityAnalyzer(settings.quality)
        self._pose_ema: Optional[np.ndarray] = None

    def process(self, frame_bgr: np.ndarray, *, frame_id: int, timestamp_ms: int, jpeg: Optional[bytes] = None,
                received_at: Optional[str] = None, now: Optional[float] = None) -> FrameOutcome:
        t0 = time.perf_counter()
        h, w = frame_bgr.shape[:2]
        result = self.provider.detect(frame_bgr, timestamp_ms)
        quality = self.analyzer.analyze(frame_bgr, result)
        pose = None
        if result is not None and quality.status != "no_face":
            pose = estimate_pose(result.points, w, h)
        inference_ms = (time.perf_counter() - t0) * 1000.0
        detected = pose is not None
        obs = FrameObservation(
            frame_id=frame_id, face_detected=detected, pose=pose, quality=quality,
            points=result.points if detected else None, image_size=(w, h),
            presence=result.presence if detected else None, jpeg=jpeg, received_at=received_at,
            now=time.monotonic() if now is None else now)
        guidance = self.controller.update(obs)
        return FrameOutcome(frame_id, (w, h), detected, obs.points, pose, quality, guidance, inference_ms,
                            0 if result is None else result.num_faces)
