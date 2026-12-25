"""Run the REAL frame pipeline with the synthetic provider (known ground truth) and finalise it into artifacts.

Used by the automated tests, the sample-package generator and the camera simulator - never to fake a real scan:
everything that comes out is labelled `synthetic` (spec: demo data must be distinguishable).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..config import Settings
from ..engine.demo_frames import textured_frame
from ..engine.face_landmarker import SyntheticProvider
from ..engine.pipeline import FramePipeline
from ..engine.scan_controller import GuidedScanController
from ..utils.common import iso, new_id
from .finalizer import Consent, ScanArtifacts, ScanInputs, build_artifacts


@dataclass
class Run:
    controller: GuidedScanController
    pipeline: FramePipeline
    provider: SyntheticProvider
    outcomes: list
    settings: Settings

    def counters(self) -> dict:
        n = len(self.outcomes)
        return {"frames_received": n, "frames_processed": n, "frames_dropped": 0, "frames_rejected_protocol": 0,
                "frames_face_detected": sum(1 for o in self.outcomes if o.face_detected),
                "frames_eligible": sum(1 for o in self.outcomes if o.quality.eligible),
                "quality_status_histogram": _hist(o.quality.status for o in self.outcomes),
                "warning_histogram": _hist(w.code for o in self.outcomes for w in o.quality.warnings),
                "rates": {}}


def _hist(items) -> dict:
    out: dict = {}
    for k in items:
        out[k] = out.get(k, 0) + 1
    return out


def run_synthetic_scan(*, iris_diameter_mm: float = 11.7, noise_px: float = 0.35, fps: float = 10.0,
                       max_seconds: float = 45.0, width: int = 720, height: int = 1280, seed: int = 0,
                       settings: Optional[Settings] = None, stop_when_finished: bool = True,
                       provider: Optional[SyntheticProvider] = None) -> Run:
    settings = settings or Settings()
    provider = provider or SyntheticProvider(iris_diameter_mm=iris_diameter_mm, noise_px=noise_px, seed=seed)
    controller = GuidedScanController(settings.guided, now=0.0)
    pipe = FramePipeline(settings, provider, controller)
    base = textured_frame(width, height, None, seed=seed)
    outcomes = []
    for i in range(int(max_seconds * fps)):
        t = i / fps
        outcomes.append(pipe.process(base, frame_id=i + 1, timestamp_ms=int(1000 + t * 1000), now=t))
        if stop_when_finished and controller.finished:
            break
    return Run(controller, pipe, provider, outcomes, settings)


def finalize_run(run: Run, *, scan_id: Optional[str] = None, calibration: str = "none", store_frames: bool = False,
                 training_export: bool = False, interrupted: bool = False, device: Optional[dict] = None) -> ScanArtifacts:
    inp = ScanInputs(scan_id=scan_id or new_id(), created_at=iso(), settings=run.settings,
                     model_info=run.provider.info, controller=run.controller, counters=run.counters(),
                     consent=Consent(store_frames=store_frames, training_export=training_export, granted_at=iso()),
                     device=device or {}, started_at=iso(), ended_at=iso(), calibration_provider=calibration,
                     interrupted=interrupted,
                     interruption={"reason": "test"} if interrupted else None,
                     finalize_reason="interrupted" if interrupted else "completed")
    return build_artifacts(inp)
