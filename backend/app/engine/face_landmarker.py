"""Landmark providers: MediaPipe Face Landmarker (Python Tasks API) and a synthetic DEMO provider.

The real model runs ONLY here, in the backend (spec §24.4). One provider instance per scan (VIDEO running mode
keeps tracking state) and it is only ever called from that scan's single inference thread (spec §26.5).
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol

import numpy as np

from ..utils.common import sha256_bytes, sha256_file
from .synthetic_face import DEFAULT_SCRIPT, CameraModel, HeadScript, SyntheticFace

MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/"
             "float16/1/face_landmarker.task")


class ModelUnavailable(RuntimeError):
    """The landmark model cannot be loaded (missing file, bad file, unsupported runtime)."""


class InferenceError(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelInfo:
    provider: str                    # "mediapipe" | "synthetic"
    name: str
    file: Optional[str]
    sha256: Optional[str]
    mediapipe_version: Optional[str]
    synthetic: bool

    def as_dict(self) -> dict:
        return {"provider": self.provider, "name": self.name, "file": self.file, "sha256": self.sha256,
                "mediapipe_version": self.mediapipe_version, "synthetic": self.synthetic}


@dataclass
class LandmarkResult:
    points: np.ndarray               # (N,3) mediapipe_relative_3d: x,y in [0,1] image fractions, z relative
    num_faces: int
    presence: Optional[np.ndarray] = None   # (N,) in [0,1] when the model reports it, else None (unknown)


class LandmarkProvider(Protocol):
    info: ModelInfo

    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int) -> Optional[LandmarkResult]: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class ProviderStatus:
    ready: bool
    name: str
    synthetic: bool
    error: Optional[str] = None
    info: Optional[ModelInfo] = None


# ----------------------------------------------------------------------------------------------
class MediaPipeProvider:
    """MediaPipe Tasks Vision FaceLandmarker (VIDEO mode)."""

    def __init__(self, model_path: Path, *, num_faces: int = 2, min_confidence: float = 0.5,
                 model_sha256: Optional[str] = None, _landmarker=None):
        self._lock = threading.Lock()
        self._last_ts = -1
        model_path = Path(model_path)
        try:
            import mediapipe as mp
        except Exception as exc:                                # pragma: no cover - environment specific
            raise ModelUnavailable(f"mediapipe cannot be imported: {exc}") from exc
        self._mp = mp
        if _landmarker is None:
            if not model_path.is_file():
                raise ModelUnavailable(
                    f"model file not found: {model_path}. Run: python scripts/download_model.py")
            try:
                from mediapipe.tasks.python import BaseOptions, vision
                options = vision.FaceLandmarkerOptions(
                    base_options=BaseOptions(model_asset_path=str(model_path)),
                    running_mode=vision.RunningMode.VIDEO,
                    num_faces=num_faces,
                    min_face_detection_confidence=min_confidence,
                    min_face_presence_confidence=min_confidence,
                    min_tracking_confidence=min_confidence,
                    output_face_blendshapes=False,
                    output_facial_transformation_matrixes=False,
                )
                _landmarker = vision.FaceLandmarker.create_from_options(options)
            except Exception as exc:
                raise ModelUnavailable(f"model could not be loaded: {exc}") from exc
        self._landmarker = _landmarker
        self.info = ModelInfo(
            provider="mediapipe", name="MediaPipe Face Landmarker", file=model_path.name,
            sha256=model_sha256 or (sha256_file(model_path) if model_path.is_file() else None),
            mediapipe_version=getattr(mp, "__version__", None), synthetic=False)

    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int) -> Optional[LandmarkResult]:
        rgb = np.ascontiguousarray(frame_bgr[:, :, ::-1])
        with self._lock:
            ts = max(int(timestamp_ms), self._last_ts + 1)        # detect_for_video needs strictly increasing ts
            self._last_ts = ts
            try:
                image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
                result = self._landmarker.detect_for_video(image, ts)
            except Exception as exc:
                raise InferenceError(f"inference failed: {type(exc).__name__}") from exc
        faces = list(getattr(result, "face_landmarks", None) or [])
        if not faces:
            return None
        arrays = [np.array([[p.x, p.y, p.z] for p in face], dtype=np.float64) for face in faces]
        areas = [float(np.ptp(a[:, 0]) * np.ptp(a[:, 1])) for a in arrays]
        k = int(np.argmax(areas))
        presence = None
        raw = faces[k]
        vals = [getattr(p, "presence", None) for p in raw]
        if all(v is not None for v in vals):
            presence = np.array(vals, dtype=np.float64)
        return LandmarkResult(points=arrays[k], num_faces=len(arrays), presence=presence)

    def close(self) -> None:
        try:
            self._landmarker.close()
        except Exception:                                         # pragma: no cover
            pass


# ----------------------------------------------------------------------------------------------
class SyntheticProvider:
    """DEMO provider: ignores the image content and replays a scripted head motion on the synthetic face.

    Everything produced with it is labelled `synthetic` in scan metadata / exports and in the UI.
    """

    def __init__(self, script: HeadScript = DEFAULT_SCRIPT, *, iris_diameter_mm: float = 11.7,
                 noise_px: float = 0.35, distance_mm: float = 450.0, seed: int = 0,
                 pose_fn: Optional[Callable[[float], tuple[float, float, float]]] = None,
                 speed: float = 1.0):
        self.face = SyntheticFace(iris_diameter_mm=iris_diameter_mm)
        self.script, self.noise_px, self.distance_mm, self.speed = script, noise_px, distance_mm, speed
        self.pose_fn = pose_fn
        self._rng = np.random.default_rng(seed)
        self._t0: Optional[int] = None
        self.info = ModelInfo(provider="synthetic", name="synthetic_face_v1", file=None,
                              sha256=sha256_bytes(b"synthetic_face_v1:" + self.face.points_mm.tobytes()),
                              mediapipe_version=None, synthetic=True)

    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int) -> Optional[LandmarkResult]:
        if self._t0 is None:
            self._t0 = int(timestamp_ms)
        t = max(0.0, (int(timestamp_ms) - self._t0) / 1000.0) * self.speed
        yaw, pitch, roll = self.pose_fn(t) if self.pose_fn else self.script.pose_at(t)
        h, w = frame_bgr.shape[:2]
        pts = self.face.project(yaw, pitch, roll, camera=CameraModel(w, h), distance_mm=self.distance_mm,
                                noise_px=self.noise_px, rng=self._rng)
        return LandmarkResult(points=pts, num_faces=1, presence=None)

    def close(self) -> None:
        pass


# ----------------------------------------------------------------------------------------------
def make_provider_factory(provider: str, model_path: Path) -> tuple[Callable[[], LandmarkProvider], ProviderStatus]:
    """Return (factory, status). The factory builds one provider per scan; status says if one can be built."""
    provider = (provider or "mediapipe").lower()
    if provider == "synthetic":
        proto = SyntheticProvider()
        return (lambda: SyntheticProvider()), ProviderStatus(True, "synthetic", True, None, proto.info)
    if provider != "mediapipe":
        raise ValueError(f"unknown provider '{provider}' (use 'mediapipe' or 'synthetic')")
    model_path = Path(model_path)
    try:
        probe = MediaPipeProvider(model_path)
        info = probe.info
        probe.close()
    except ModelUnavailable as exc:
        return (lambda: MediaPipeProvider(model_path)), ProviderStatus(False, "mediapipe", False, str(exc), None)
    sha = info.sha256
    return (lambda: MediaPipeProvider(model_path, model_sha256=sha)), ProviderStatus(True, "mediapipe", False, None, info)
