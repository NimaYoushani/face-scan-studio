"""Frame queue + the single inference thread of ONE scan (spec §26.5).

    event loop (WebSocket handler)                      inference thread (one per scan)
    ------------------------------                      -------------------------------
    submit(frame)  --- LatestFrameSlot (1 place) --->   decode JPEG -> FramePipeline.process -> on_processed(...)

* The slot holds at most ONE waiting frame. A new frame replaces an older waiting one (the old one is counted as
  dropped) - so the queue can never grow, however slow inference is.
* Inference NEVER runs on the asyncio event loop: it lives on this thread. Exactly one pipeline per scan.
* Timestamps for MediaPipe `detect_for_video` come from the SERVER clock (receive time), strictly increasing.
* The phone's own timestamp is informational only (spec §26.3); frame ids and `received_at` are assigned here.
* Raw JPEG bytes are kept in memory only for the few selected candidate frames, and only when the scan has the
  separate store_frames consent (`store_frames=True`).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Optional

import cv2
import numpy as np

from ..config import Settings
from ..engine.face_landmarker import InferenceError, LandmarkProvider
from ..engine.pipeline import FrameOutcome, FramePipeline
from ..engine.scan_controller import GuidedScanController
from ..protocol import DecodedFrame
from ..utils.common import iso

PREVIEW_WIDTH = 480
PREVIEW_JPEG_QUALITY = 60
MAX_CONSECUTIVE_INFERENCE_ERRORS = 25


@dataclass
class QueuedFrame:
    frame: DecodedFrame
    frame_id: int                      # assigned by the server, strictly increasing from 1
    received_at: str                   # SERVER clock, ISO-8601 UTC (spec §26.3)
    received_mono: float


@dataclass
class SubmitResult:
    frame_id: int
    received_at: str
    replaced: bool                     # an older waiting frame was dropped to make room


@dataclass
class ProcessedFrame:
    scan_id: str
    frame_id: int
    seq: int
    received_at: str
    width: int
    height: int
    outcome: Optional[FrameOutcome]
    error: Optional[dict]
    latency_ms: float
    inference_ms: float
    guidance: Optional[dict]
    thumbnail: Optional[bytes]


# ---------------------------------------------------------------------------------------------- single-slot queue
class LatestFrameSlot:
    """Room for exactly one waiting item; `put` replaces (and returns) the older one."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._item: Optional[QueuedFrame] = None
        self._closed = False

    def put(self, item: QueuedFrame) -> Optional[QueuedFrame]:
        with self._cv:
            if self._closed:
                return item                                   # nobody will ever process it
            old, self._item = self._item, item
            self._cv.notify()
            return old

    def get(self, timeout: float) -> Optional[QueuedFrame]:
        with self._cv:
            if self._item is None and not self._closed:
                self._cv.wait(timeout)
            item, self._item = self._item, None
            return item

    def close(self) -> Optional[QueuedFrame]:
        with self._cv:
            self._closed = True
            leftover, self._item = self._item, None
            self._cv.notify_all()
            return leftover

    @property
    def waiting(self) -> int:
        with self._cv:
            return 0 if self._item is None else 1

    @property
    def closed(self) -> bool:
        return self._closed


# ---------------------------------------------------------------------------------------------- metrics
def _pct(values: list[float], q: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    return float(s[min(len(s) - 1, int(round(q * (len(s) - 1))))])


class Metrics:
    """Rates / latency / drops shown on the dashboard (spec §27, §35.1) and stored with the scan (spec §34)."""

    WINDOW_S = 5.0

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self.t_start = clock()
        self.received = self.processed = self.dropped = self.rejected = 0
        self.bytes_total = 0
        self.face_detected = self.eligible = 0
        self.inference_errors = 0
        self.quality_hist: dict[str, int] = {}
        self.warning_hist: dict[str, int] = {}
        self.reject_codes: dict[str, int] = {}
        self.max_waiting_observed = 0
        self._recv: deque[tuple[float, int]] = deque()
        self._proc: deque[float] = deque()
        self._latency: deque[float] = deque(maxlen=300)
        self._inference: deque[float] = deque(maxlen=300)
        self._last_latency: Optional[float] = None
        self._last_inference: Optional[float] = None

    def _trim(self, now: float) -> None:
        while self._recv and now - self._recv[0][0] > self.WINDOW_S:
            self._recv.popleft()
        while self._proc and now - self._proc[0] > self.WINDOW_S:
            self._proc.popleft()

    def on_received(self, nbytes: int) -> None:
        now = self._clock()
        with self._lock:
            self.received += 1
            self.bytes_total += nbytes
            self._recv.append((now, nbytes))
            self._trim(now)

    def on_dropped(self, n: int = 1) -> None:
        with self._lock:
            self.dropped += n

    def on_rejected(self, code: str) -> None:
        with self._lock:
            self.rejected += 1
            self.reject_codes[code] = self.reject_codes.get(code, 0) + 1

    def on_waiting(self, waiting: int) -> None:
        with self._lock:
            self.max_waiting_observed = max(self.max_waiting_observed, waiting)

    def on_inference_error(self) -> None:
        with self._lock:
            self.inference_errors += 1

    def on_processed(self, *, latency_ms: float, inference_ms: float, face: bool, quality_status: str,
                     warnings: list[str]) -> None:
        now = self._clock()
        with self._lock:
            self.processed += 1
            self.face_detected += int(face)
            self.eligible += int(quality_status in ("acceptable", "warning"))
            self.quality_hist[quality_status] = self.quality_hist.get(quality_status, 0) + 1
            for w in warnings:
                self.warning_hist[w] = self.warning_hist.get(w, 0) + 1
            self._proc.append(now)
            self._latency.append(latency_ms)
            self._inference.append(inference_ms)
            self._last_latency, self._last_inference = latency_ms, inference_ms
            self._trim(now)

    def _rate(self, n: int, now: float) -> float:
        span = min(self.WINDOW_S, max(now - self.t_start, 1e-3))
        return n / span

    def snapshot(self, *, waiting: int = 0) -> dict:
        now = self._clock()
        with self._lock:
            self._trim(now)
            lat, inf = list(self._latency), list(self._inference)
            window_bytes = sum(b for _, b in self._recv)
            span = min(self.WINDOW_S, max(now - self.t_start, 1e-3))
            return {
                "elapsed_s": round(now - self.t_start, 2),
                "fps_in": round(self._rate(len(self._recv), now), 2),
                "fps_processed": round(self._rate(len(self._proc), now), 2),
                "latency_ms": {"last": self._last_latency and round(self._last_latency, 1),
                               "p50": _pct(lat, 0.5) and round(_pct(lat, 0.5), 1),
                               "p95": _pct(lat, 0.95) and round(_pct(lat, 0.95), 1)},
                "inference_ms": {"last": self._last_inference and round(self._last_inference, 1),
                                 "avg": round(sum(inf) / len(inf), 1) if inf else None,
                                 "p95": _pct(inf, 0.95) and round(_pct(inf, 0.95), 1)},
                "bytes_per_s": int(window_bytes / span),
                "queue": {"max_waiting_allowed": 1, "waiting": waiting, "max_waiting_observed": self.max_waiting_observed},
                "totals": {"frames_received": self.received, "frames_processed": self.processed,
                           "frames_dropped": self.dropped, "frames_rejected_protocol": self.rejected,
                           "frames_face_detected": self.face_detected, "frames_eligible": self.eligible,
                           "inference_errors": self.inference_errors},
                "drop_ratio": round(self.dropped / self.received, 4) if self.received else 0.0,
            }

    def counters(self) -> dict:
        """Counters in the shape the finalizer / quality report expect (+ averaged rates for the scan record)."""
        now = self._clock()
        with self._lock:
            duration = max(now - self.t_start, 1e-3)
            lat, inf = list(self._latency), list(self._inference)
            return {
                "frames_received": self.received, "frames_processed": self.processed, "frames_dropped": self.dropped,
                "frames_rejected_protocol": self.rejected, "frames_face_detected": self.face_detected,
                "frames_eligible": self.eligible, "quality_status_histogram": dict(self.quality_hist),
                "warning_histogram": dict(self.warning_hist),
                "rates": {"duration_s": round(duration, 2), "fps_in_avg": round(self.received / duration, 2),
                          "fps_processed_avg": round(self.processed / duration, 2),
                          "latency_ms_p50": _pct(lat, 0.5), "latency_ms_p95": _pct(lat, 0.95),
                          "inference_ms_avg": round(sum(inf) / len(inf), 2) if inf else None,
                          "drop_ratio": round(self.dropped / self.received, 4) if self.received else 0.0,
                          "max_waiting_observed": self.max_waiting_observed, "bytes_total": self.bytes_total,
                          "reject_codes": dict(self.reject_codes)},
            }


# ---------------------------------------------------------------------------------------------- processor
class FrameProcessor:
    def __init__(self, settings: Settings, provider: LandmarkProvider, controller: GuidedScanController, *,
                 scan_id: str, store_frames: bool,
                 on_processed: Callable[[ProcessedFrame], None],
                 on_guidance: Optional[Callable[[dict], None]] = None,
                 on_fatal: Optional[Callable[[str], None]] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.settings, self.provider, self.controller = settings, provider, controller
        self.scan_id, self.store_frames = scan_id, store_frames
        self.pipeline = FramePipeline(settings, provider, controller)
        self.slot = LatestFrameSlot()
        self.metrics = Metrics(clock)
        self.want_preview = False
        self.last_guidance: dict = controller.guidance().as_dict()
        self._on_processed, self._on_guidance, self._on_fatal = on_processed, on_guidance, on_fatal
        self._clock = clock
        self._commands: deque[str] = deque()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"inference-{scan_id[:8]}", daemon=True)
        self._id_lock = threading.Lock()
        self._next_frame_id = 1
        self._t0: Optional[float] = None
        self._last_ts = -1
        self._last_preview = 0.0
        self._consecutive_errors = 0
        self.fatal: Optional[str] = None

    # ------------------------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> bool:
        """Stop accepting frames, discard a waiting one, join the thread. Returns True when it ended in time."""
        self._stop.set()
        leftover = self.slot.close()
        if leftover is not None:
            self.metrics.on_dropped()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout)
        return not self._thread.is_alive()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    # ------------------------------------------------------------------------------------ producer side (event loop)
    def submit(self, frame: DecodedFrame) -> SubmitResult:
        """Non-blocking. If a frame is already waiting it is replaced (dropped) - newest wins (spec §26.5)."""
        with self._id_lock:
            frame_id = self._next_frame_id
            self._next_frame_id += 1
        qf = QueuedFrame(frame, frame_id, iso(), self._clock())
        self.metrics.on_received(len(frame.jpeg))
        old = self.slot.put(qf)
        if old is not None:
            self.metrics.on_dropped()
        self.metrics.on_waiting(self.slot.waiting)
        return SubmitResult(frame_id, qf.received_at, replaced=old is not None)

    def post_command(self, name: str) -> None:
        if name not in ("skip_stage", "restart_stage"):
            raise ValueError(f"unknown command '{name}'")
        self._commands.append(name)

    # ------------------------------------------------------------------------------------ consumer side (thread)
    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self._drain_commands()
                qf = self.slot.get(timeout=0.2)
                if qf is None:
                    continue
                pf = self._process(qf)
                try:
                    self._on_processed(pf)
                except Exception:                                   # a bad consumer must not kill inference
                    pass
                if self.fatal:
                    break
        except Exception as exc:                                     # pragma: no cover - defensive
            self.fatal = f"{type(exc).__name__}: {exc}"
        finally:
            if self.fatal and self._on_fatal:
                try:
                    self._on_fatal(self.fatal)
                except Exception:
                    pass

    def _drain_commands(self) -> None:
        changed = False
        while self._commands:
            name = self._commands.popleft()
            now = self._clock()
            if name == "skip_stage":
                changed |= self.controller.skip_current(now)
            elif name == "restart_stage":
                changed |= self.controller.restart_stage(now)
        if changed:
            self.last_guidance = self.controller.guidance().as_dict()
            if self._on_guidance:
                try:
                    self._on_guidance(self.last_guidance)
                except Exception:
                    pass

    def _timestamp(self, received_mono: float) -> int:
        if self._t0 is None:
            self._t0 = received_mono
        ts = 1000 + int((received_mono - self._t0) * 1000.0)
        if ts <= self._last_ts:                                       # strictly increasing (spec §26.5)
            ts = self._last_ts + 1
        self._last_ts = ts
        return ts

    def _error(self, qf: QueuedFrame, code: str, message: str, *, t_start: float) -> ProcessedFrame:
        return ProcessedFrame(self.scan_id, qf.frame_id, qf.frame.seq, qf.received_at, qf.frame.width, qf.frame.height,
                              None, {"code": code, "message": message}, (self._clock() - qf.received_mono) * 1000.0,
                              (self._clock() - t_start) * 1000.0, None, None)

    def _process(self, qf: QueuedFrame) -> ProcessedFrame:
        t_start = self._clock()
        img = cv2.imdecode(np.frombuffer(qf.frame.jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            self.metrics.on_rejected("bad_jpeg")
            return self._error(qf, "bad_jpeg", "the JPEG could not be decoded", t_start=t_start)
        h, w = img.shape[:2]
        if (w, h) != (qf.frame.width, qf.frame.height):
            self.metrics.on_rejected("bad_dimensions")
            return self._error(qf, "bad_dimensions", f"decoded size {w}x{h} differs from the JPEG header", t_start=t_start)
        try:
            outcome = self.pipeline.process(
                img, frame_id=qf.frame_id, timestamp_ms=self._timestamp(qf.received_mono),
                jpeg=qf.frame.jpeg if self.store_frames else None, received_at=qf.received_at, now=qf.received_mono)
        except InferenceError as exc:
            self.metrics.on_inference_error()
            self._consecutive_errors += 1
            if self._consecutive_errors >= MAX_CONSECUTIVE_INFERENCE_ERRORS:
                self.fatal = f"inference failed {self._consecutive_errors} times in a row: {exc}"
            return self._error(qf, "inference_failed", str(exc), t_start=t_start)
        self._consecutive_errors = 0
        latency_ms = (self._clock() - qf.received_mono) * 1000.0
        self.metrics.on_processed(latency_ms=latency_ms, inference_ms=outcome.inference_ms, face=outcome.face_detected,
                                  quality_status=outcome.quality.status,
                                  warnings=[x.code for x in outcome.quality.warnings])
        self.last_guidance = outcome.guidance.as_dict()
        thumb = self._thumbnail(img) if self.want_preview else None
        return ProcessedFrame(self.scan_id, qf.frame_id, qf.frame.seq, qf.received_at, w, h, outcome, None, latency_ms,
                              outcome.inference_ms, self.last_guidance, thumb)

    def _thumbnail(self, img: np.ndarray) -> Optional[bytes]:
        now = self._clock()
        if now - self._last_preview < 1.0 / max(self.settings.preview_max_fps, 0.5):
            return None
        self._last_preview = now
        h, w = img.shape[:2]
        if w > PREVIEW_WIDTH:
            img = cv2.resize(img, (PREVIEW_WIDTH, max(1, int(round(h * PREVIEW_WIDTH / w)))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), PREVIEW_JPEG_QUALITY])
        return buf.tobytes() if ok else None
