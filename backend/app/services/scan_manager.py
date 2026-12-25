"""Scan lifecycle (spec §26.5, §35.1): pairing -> consent gate -> start -> live processing -> finalisation.

    waiting_for_camera --start--> scanning --finish--> processing --> completed | interrupted | failed
            |                         |
            +--> expired / cancelled  +--> cancelled (discarded)

* A phone disconnect while `scanning` ends the scan as `interrupted`; whatever valid data exists (at least a frontal
  view) is finalised and kept, otherwise the scan is recorded as interrupted without results. The server never crashes.
* Everything blocking (model loading, finalisation, file writes) runs in worker threads; the event loop only routes
  messages. Frame inference lives on the per-scan inference thread (FrameProcessor).
* Dashboards subscribe per scan; every subscriber has its own Outbox so a slow dashboard cannot slow down a scan.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import numpy as np

from ..config import Settings
from ..engine.face_landmarker import LandmarkProvider, ProviderStatus
from ..engine.demo_frames import textured_frame
from ..engine.scan_controller import GuidedScanController
from ..protocol import DecodedFrame, encode_frame, jpeg_dimensions
from ..utils.common import hash_token, iso, new_token, secrets_equal
from ..utils.ratelimit import SlidingWindowLimiter
from ..utils.useragent import summarize_user_agent
from ..version import POLICY_VERSION
from .finalizer import Consent, InsufficientData, ScanInputs, build_artifacts
from .frame_processor import FrameProcessor, ProcessedFrame, SubmitResult
from .outbox import Outbox
from .scan_files import write_artifacts
from .storage_service import NotFound, StorageService

CALIBRATION_CHOICES = ("none", "iris_prior")
INTERRUPT_REASONS = {"camera_disconnected", "frame_timeout", "max_duration", "server_shutdown", "inference_failed"}
_RES = re.compile(r"^(\d{2,5})x(\d{2,5})$")

MESSAGES_FA = {
    "unknown_session": "نشست پیدا نشد.",
    "bad_token": "کد اتصال معتبر نیست.",
    "pairing_expired": "کد اتصال منقضی شده است؛ در داشبورد اسکن تازه‌ای بسازید.",
    "session_closed": "این اسکن دیگر فعال نیست.",
    "camera_already_connected": "یک دوربین دیگر به این اسکن وصل است.",
    "rate_limited": "تلاش‌های ناموفق زیاد بود؛ کمی بعد دوباره امتحان کنید.",
    "consent_required": "برای شروع اسکن، رضایت پردازش لازم است.",
    "policy_version_mismatch": "متن رضایت قدیمی است؛ صفحه را دوباره باز کنید.",
    "busy": "تعداد اسکن‌های فعال به حد مجاز رسیده است.",
    "model_unavailable": "مدل تشخیص چهره آماده نیست.",
    "not_scanning": "اسکن در حال اجرا نیست.",
    "not_running": "این اسکن در وضعیتی نیست که بتوان آن را متوقف کرد.",
    "invalid_calibration": "روش کالیبراسیون نامعتبر است.",
    "demo_unavailable": "حالت نمایشی فقط با ارائه‌دهندهٔ synthetic فعال می‌شود.",
    "scan_mismatch": "شناسهٔ اسکن با نشست مطابقت ندارد.",
    "bad_request": "درخواست نامعتبر است.",
    "unknown_command": "فرمان ناشناخته است.",
}


def consent_public(c: Consent) -> dict:
    """Flat consent description for the API / WebSocket (the package files use Consent.as_dict())."""
    return {"processing": c.processing, "store_frames": c.store_frames, "training_export": c.training_export,
            "cloud_sync": False, "policy_version": c.policy_version, "granted_at": c.granted_at}


class ScanError(Exception):
    """Predictable error with a stable `code`, a Persian message and the HTTP / WebSocket-close mapping."""

    def __init__(self, code: str, message: Optional[str] = None, *, http: int = 400, ws_close: int = 4400,
                 detail: Optional[str] = None):
        super().__init__(message or MESSAGES_FA.get(code, code))
        self.code, self.message, self.http, self.ws_close, self.detail = code, message or MESSAGES_FA.get(code, code), http, ws_close, detail


@dataclass
class CameraLink:
    """The (single) camera connection of a scan. The WebSocket handler pumps `outbox` to the socket."""
    outbox: Outbox
    client: str
    connected_at: str
    user_agent: str = ""
    demo: bool = False
    close_code: int = 1000


@dataclass
class Subscriber:
    outbox: Outbox


@dataclass
class ActiveScan:
    id: str
    session_id: str
    created_at: str
    calibration_provider: str
    status: str = "waiting_for_camera"
    token: Optional[str] = None
    pair_deadline: float = 0.0
    pair_expires_at: Optional[str] = None
    consent: Consent = field(default_factory=lambda: Consent(processing=False))
    camera: Optional[CameraLink] = None
    subscribers: list[Subscriber] = field(default_factory=list)
    controller: Optional[GuidedScanController] = None
    processor: Optional[FrameProcessor] = None
    provider: Optional[LandmarkProvider] = None
    model_info: Any = None
    device: dict = field(default_factory=dict)
    started_at: Optional[str] = None
    started_mono: float = 0.0
    last_frame_mono: float = 0.0
    last_metrics_mono: float = 0.0
    last_guidance_json: Optional[str] = None
    finishing: bool = False
    pending_result: Optional[ProcessedFrame] = None
    result_lock: threading.Lock = field(default_factory=threading.Lock)
    demo_task: Optional[asyncio.Task] = None
    finish_task: Optional[asyncio.Task] = None
    protocol_error_streak: int = 0


class ScanManager:
    def __init__(self, settings: Settings, storage: StorageService,
                 provider_factory: Callable[[], LandmarkProvider], provider_status: ProviderStatus):
        self.settings, self.storage = settings, storage
        self.provider_factory, self.provider_status = provider_factory, provider_status
        self.scans: dict[str, ActiveScan] = {}
        self._by_session: dict[str, ActiveScan] = {}
        self.pair_limiter = SlidingWindowLimiter(settings.limits.pair_attempts_per_minute, 60.0)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._sweeper: Optional[asyncio.Task] = None
        self._closing = False
        self.recovered: list[str] = []
        self.demo_fps = 10.0                                         # real-time feed of the demo; tests raise it

    # ============================================================================================ lifecycle of the manager
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.recovered = await asyncio.to_thread(self.storage.recover_incomplete)
        self._sweeper = asyncio.create_task(self._sweep_loop(), name="scan-sweeper")

    async def shutdown(self) -> None:
        """Server stop: scans in progress are finalised as `interrupted` (valid data kept), nothing is left half-written."""
        self._closing = True
        if self._sweeper:
            self._sweeper.cancel()
            try:
                await self._sweeper
            except (asyncio.CancelledError, Exception):
                pass
        for scan in list(self.scans.values()):
            if scan.demo_task:
                scan.demo_task.cancel()
            if scan.status == "scanning":
                try:
                    await asyncio.wait_for(self.finish(scan, "server_shutdown"), timeout=20)
                except Exception:
                    pass
            elif scan.finish_task:
                try:
                    await asyncio.wait_for(asyncio.shield(scan.finish_task), timeout=20)
                except Exception:
                    pass
            for sub in scan.subscribers:
                sub.outbox.close()
            if scan.camera:
                scan.camera.outbox.close()

    # ============================================================================================ creation / pairing
    async def create_scan(self, *, calibration: Optional[str] = None, demo: bool = False) -> tuple[dict, dict]:
        calibration = (calibration or self.settings.calibration_provider or "none").lower()
        if calibration not in CALIBRATION_CHOICES:
            raise ScanError("invalid_calibration", http=400)
        if not self.provider_status.ready:
            raise ScanError("model_unavailable", f"{MESSAGES_FA['model_unavailable']} ({self.provider_status.error})", http=503)
        if demo and not self.provider_status.synthetic:
            raise ScanError("demo_unavailable", http=409)
        token = new_token(24)
        ttl = self.settings.limits.pair_code_ttl_s
        expires = iso(datetime.now(timezone.utc) + timedelta(seconds=ttl))
        row = await asyncio.to_thread(
            self.storage.create_scan, provider=self.provider_status.name, synthetic=self.provider_status.synthetic,
            calibration_provider=calibration, token=token, pair_expires_at=expires)
        scan = ActiveScan(id=row["id"], session_id=row["session_id"], created_at=row["created_at"],
                          calibration_provider=calibration, token=token, pair_deadline=time.monotonic() + ttl,
                          pair_expires_at=expires)
        self.scans[scan.id] = scan
        self._by_session[scan.session_id] = scan
        if demo:
            await self._start_demo(scan)                              # consumes the pairing: the demo has no phone
        return self.describe(scan.id), self.pairing(scan.id)

    def pairing(self, scan_id: str) -> Optional[dict]:
        """Secrets for the phone link - only while the scan waits for its camera (never persisted in plain text)."""
        scan = self.scans.get(scan_id)
        if scan is None or scan.status != "waiting_for_camera" or not scan.token:
            return None
        if time.monotonic() > scan.pair_deadline:
            return None
        return {"session_id": scan.session_id, "token": scan.token, "expires_at": scan.pair_expires_at}

    async def rotate_pairing(self, scan_id: str) -> dict:
        scan = self._active(scan_id)
        if scan.status != "waiting_for_camera":
            raise ScanError("session_closed", http=409)
        ttl = self.settings.limits.pair_code_ttl_s
        scan.token = new_token(24)
        scan.pair_deadline = time.monotonic() + ttl
        scan.pair_expires_at = iso(datetime.now(timezone.utc) + timedelta(seconds=ttl))
        await asyncio.to_thread(self.storage.rotate_token, scan.id, scan.token, scan.pair_expires_at)
        return self.pairing(scan.id)  # type: ignore[return-value]

    def _active(self, scan_id: str) -> ActiveScan:
        scan = self.scans.get(scan_id)
        if scan is None:
            if self.storage.get_scan(scan_id) is None:
                raise ScanError("unknown_session", "اسکن پیدا نشد.", http=404)
            raise ScanError("session_closed", http=409)
        return scan

    # ============================================================================================ phone authentication
    def authenticate_camera(self, session_id: str, token: Optional[str], client: str) -> ActiveScan:
        """Session id + pairing token -> the scan. Failed attempts are rate limited per client address."""
        if self.pair_limiter.blocked(client):
            raise ScanError("rate_limited", http=429, ws_close=4429)
        scan = self._by_session.get(session_id)
        if scan is None:
            self.pair_limiter.fail(client)
            raise ScanError("unknown_session", http=404, ws_close=4404)
        if not token or scan.token is None or not secrets_equal(hash_token(token), hash_token(scan.token)):
            self.pair_limiter.fail(client)
            raise ScanError("bad_token", http=401, ws_close=4401)
        if scan.status != "waiting_for_camera":
            raise ScanError("session_closed", http=409, ws_close=4410)
        if time.monotonic() > scan.pair_deadline:
            raise ScanError("pairing_expired", http=410, ws_close=4410)
        return scan

    async def record_consent(self, session_id: str, token: Optional[str], client: str, payload: dict) -> dict:
        scan = self.authenticate_camera(session_id, token, client)
        if payload.get("policy_version") != POLICY_VERSION:
            raise ScanError("policy_version_mismatch", http=409)
        flags = {}
        for item in ("processing", "store_frames", "training_export"):
            v = payload.get(item, False)
            if not isinstance(v, bool):
                raise ScanError("bad_request", f"{item} must be true or false", http=400)
            flags[item] = v
        consent = Consent(policy_version=POLICY_VERSION, granted_at=iso(), **flags)
        await asyncio.to_thread(self.storage.record_consent, scan.id, consent, source="phone")
        scan.consent = consent
        self.storage.add_event(scan.id, "consent_recorded", {k: v for k, v in flags.items()})
        self._notify_update(scan)
        return consent_public(consent)

    async def camera_connect(self, session_id: str, token: Optional[str], client: str, user_agent: str) -> tuple[ActiveScan, CameraLink]:
        scan = self.authenticate_camera(session_id, token, client)
        if scan.camera is not None and not scan.camera.outbox.closed:
            raise ScanError("camera_already_connected", http=409, ws_close=4409)
        link = CameraLink(Outbox(), client=client, connected_at=iso(), user_agent=user_agent)
        scan.camera = link
        self.storage.add_event(scan.id, "camera_connected", {"agent": summarize_user_agent(user_agent)})
        self._notify_update(scan)
        return scan, link

    async def camera_disconnected(self, scan: ActiveScan, link: CameraLink) -> None:
        """Called by the WebSocket handler when the phone connection ends (cleanly or not)."""
        if scan.camera is not link:
            return
        scan.camera = None
        link.outbox.close()
        self.storage.add_event(scan.id, "camera_disconnected", {"status": scan.status})
        if scan.status == "scanning" and not self._closing:
            await self.finish(scan, "camera_disconnected")
        else:
            self._notify_update(scan)

    # ============================================================================================ start
    async def start_scan(self, scan: ActiveScan, link: CameraLink, msg: dict) -> None:
        if scan.camera is not link:
            raise ScanError("session_closed", http=409, ws_close=4410)
        if scan.status != "waiting_for_camera":
            raise ScanError("session_closed", "این اسکن قبلاً شروع شده یا تمام شده است.", http=409)
        if msg.get("scan_id") not in (None, scan.id):
            raise ScanError("scan_mismatch", http=400)
        if not scan.consent.processing:
            raise ScanError("consent_required", http=403)
        if sum(1 for s in self.scans.values() if s.status in ("scanning", "processing")) >= self.settings.limits.max_active_scans:
            raise ScanError("busy", http=429)

        device = self._device_info(msg, link)
        try:
            provider = await asyncio.to_thread(self.provider_factory)
        except Exception as exc:
            self.storage.add_event(scan.id, "provider_failed", {"error": type(exc).__name__})
            raise ScanError("model_unavailable", f"{MESSAGES_FA['model_unavailable']} ({exc})", http=503) from exc
        if scan.status != "waiting_for_camera" or scan.camera is not link:        # cancelled / disconnected meanwhile
            await asyncio.to_thread(provider.close)
            raise ScanError("session_closed", http=409, ws_close=4410)

        now = time.monotonic()
        controller = GuidedScanController(self.settings.guided, now=now)
        processor = FrameProcessor(
            self.settings, provider, controller, scan_id=scan.id, store_frames=scan.consent.store_frames,
            on_processed=lambda pf, s=scan: self._enqueue_result(s, pf),
            on_guidance=lambda g, s=scan: self._hop(self._publish_guidance, s, g),
            on_fatal=lambda why, s=scan: self._hop(self._on_fatal, s, why))
        processor.want_preview = bool(scan.subscribers) and self.settings.preview_to_dashboard
        scan.provider, scan.controller, scan.processor, scan.model_info = provider, controller, processor, provider.info
        scan.device = device
        scan.started_at, scan.started_mono, scan.last_frame_mono = iso(), now, now
        scan.status = "scanning"
        scan.token = None                                           # pairing token is consumed by the start
        processor.start()
        await asyncio.to_thread(
            self.storage.update_scan, scan.id, status="scanning", started_at=scan.started_at, device=device,
            provider=provider.info.provider, synthetic=provider.info.synthetic, camera_token_sha256=None, pair_expires_at=None)
        self.storage.add_event(scan.id, "started", {"provider": provider.info.provider, "synthetic": provider.info.synthetic,
                                                    "store_frames": scan.consent.store_frames})
        if not link.demo:
            link.outbox.put_reliable({"type": "scan_started", "scan_id": scan.id, "started_at": scan.started_at,
                                      "capture": self.capture_config(), "limits": self.limits_for_phone()})
        self._notify_update(scan)

    def _device_info(self, msg: dict, link: CameraLink) -> dict:
        """Minimal, sanitised device record (spec §34): browser/OS family + the REAL capture settings the phone reports."""

        def num(v, lo, hi):
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else None

        actual_in = msg.get("actual") if isinstance(msg.get("actual"), dict) else {}
        actual = {"width": num(actual_in.get("width"), 1, 16384), "height": num(actual_in.get("height"), 1, 16384),
                  "frame_rate": num(actual_in.get("frame_rate"), 0, 1000)}
        for k in ("width", "height"):
            actual[k] = None if actual[k] is None else int(actual[k])
        facing = actual_in.get("facing_mode")
        req_res = msg.get("requested_resolution")
        req_res = req_res if isinstance(req_res, str) and _RES.match(req_res) else None
        return {"kind": str(msg.get("device") or "mobile-camera-client")[:40],
                "user_agent_summary": "demo" if link.demo else summarize_user_agent(link.user_agent),
                "facing_mode": facing if facing in ("user", "environment") else None,
                "requested": {"resolution": req_res, "fps": num(msg.get("requested_fps"), 1, 240),
                              "encoding": "jpeg", "jpeg_quality": num(msg.get("jpeg_quality"), 0.05, 1.0)},
                "actual": actual}

    def capture_config(self) -> dict:
        c = self.settings.capture
        return {"requested_resolution": f"{c.width}x{c.height}", "requested_fps": c.capture_fps, "send_fps": c.send_fps,
                "jpeg_quality": c.jpeg_quality, "max_in_flight": c.max_in_flight, "encoding": "jpeg"}

    def limits_for_phone(self) -> dict:
        lim = self.settings.limits
        return {"max_frame_bytes": lim.max_frame_bytes, "min_dimension": lim.min_dimension,
                "max_dimension": lim.max_dimension, "max_text_message_bytes": lim.max_text_message_bytes}

    # ============================================================================================ frames
    def submit_frame(self, scan: ActiveScan, frame: DecodedFrame) -> SubmitResult:
        if scan.status != "scanning" or scan.processor is None:
            raise ScanError("not_scanning", http=409)
        scan.last_frame_mono = time.monotonic()
        return scan.processor.submit(frame)

    def note_protocol_error(self, scan: ActiveScan, code: str) -> int:
        """Count a rejected frame (counted in the scan record); returns the current error streak."""
        scan.protocol_error_streak += 1
        if scan.processor is not None:
            scan.processor.metrics.on_rejected(code)
        return scan.protocol_error_streak

    # --- results coming back from the inference thread ------------------------------------------------------------
    def _hop(self, fn: Callable, *args: Any) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:                                         # loop already closing
            pass

    def _enqueue_result(self, scan: ActiveScan, pf: ProcessedFrame) -> None:
        """Inference thread: keep only the NEWEST unhandled result (coalescing) and wake the loop once."""
        with scan.result_lock:
            first = scan.pending_result is None
            scan.pending_result = pf
        if first:
            self._hop(self._drain_result, scan)

    def _drain_result(self, scan: ActiveScan) -> None:
        with scan.result_lock:
            pf, scan.pending_result = scan.pending_result, None
        if pf is not None and scan.status == "scanning":
            self._handle_processed(scan, pf)

    def _handle_processed(self, scan: ActiveScan, pf: ProcessedFrame) -> None:
        link = scan.camera
        phone = link if link is not None and not link.demo else None
        if pf.error is not None:
            if phone:
                phone.outbox.put_reliable({"type": "error", "code": pf.error["code"], "message": pf.error["message"],
                                           "frame_id": pf.frame_id, "seq": pf.seq})
            return
        out = pf.outcome
        assert out is not None
        scan.protocol_error_streak = 0
        pose = out.pose.as_dict() if out.pose is not None else None
        n_points = int(len(out.points)) if out.points is not None else 0
        guidance = pf.guidance or {}
        common = {"scan_id": scan.id, "frame_id": pf.frame_id, "received_at": pf.received_at,
                  "face_detected": out.face_detected, "landmark_count": n_points, "pose": pose,
                  "quality": out.quality.as_dict(), "latency_ms": round(pf.latency_ms, 1),
                  "inference_ms": round(pf.inference_ms, 1)}
        if phone:
            phone.outbox.put_latest("frame_result", {"type": "frame_result", "seq": pf.seq, **common, "guidance": guidance})
        if scan.subscribers:
            overlay = None
            if self.settings.preview_to_dashboard and out.points is not None:
                xy = np.rint(out.points[:, :2] * 10000.0).astype(np.int32)
                overlay = {"coordinate_space": "image_normalized", "unit": "fraction_of_image", "scale": 10000,
                           "points": xy.ravel().tolist()}
            self._publish(scan, {"type": "frame", **common, "image": {"width": pf.width, "height": pf.height},
                                 "overlay": overlay}, key="frame")
            if pf.thumbnail:
                try:
                    tw, th = jpeg_dimensions(pf.thumbnail)
                    self._publish(scan, encode_frame(pf.thumbnail, seq=pf.frame_id, t_ms=None, width=tw, height=th),
                                  key="preview")
                except Exception:
                    pass
            self._publish_guidance(scan, guidance)
            now = time.monotonic()
            if now - scan.last_metrics_mono >= 0.5 and scan.processor is not None:
                scan.last_metrics_mono = now
                self._publish(scan, {"type": "metrics", "scan_id": scan.id,
                                     "metrics": scan.processor.metrics.snapshot(waiting=scan.processor.slot.waiting)},
                              key="metrics")
        if guidance.get("finished") and not scan.finishing:
            self.start_finish(scan, "completed")

    def _publish_guidance(self, scan: ActiveScan, guidance: dict) -> None:
        blob = json.dumps(guidance, sort_keys=True)
        if blob == scan.last_guidance_json:
            return
        scan.last_guidance_json = blob
        self._publish(scan, {"type": "guidance", "scan_id": scan.id, "guidance": guidance}, key="guidance")

    def _on_fatal(self, scan: ActiveScan, why: str) -> None:
        self.storage.add_event(scan.id, "inference_fatal", {"error": why[:200]})
        if scan.status == "scanning":
            self.start_finish(scan, "inference_failed")

    # ============================================================================================ finish / cancel
    async def stop_scan(self, scan_id: str, *, source: str, wait: bool = True) -> dict:
        """Stop = finalise what was captured (valid data is kept). A scan that never started is just cancelled."""
        scan = self._active(scan_id)
        if scan.status == "scanning":
            self.storage.add_event(scan.id, "stop_requested", {"source": source})
            if wait:
                await self.finish(scan, "stopped_by_user")
            else:
                self.start_finish(scan, "stopped_by_user")
        elif scan.status == "waiting_for_camera":
            await self._cancel(scan, source)
        elif scan.status == "processing" and scan.finish_task is not None:
            if wait:
                await asyncio.shield(scan.finish_task)
        else:
            raise ScanError("not_running", http=409)
        return self.describe(scan.id)

    async def cancel_scan(self, scan_id: str, *, source: str) -> dict:
        scan = self._active(scan_id)
        if scan.status not in ("waiting_for_camera", "scanning"):
            raise ScanError("not_running", http=409)
        await self._cancel(scan, source)
        return self.describe(scan.id)

    async def _cancel(self, scan: ActiveScan, source: str) -> None:
        """Discard: nothing is finalised or written. Used for a scan that never started or that the user abandons."""
        was_scanning = scan.status == "scanning"
        scan.status, scan.finishing = "cancelled", True
        if scan.demo_task:
            scan.demo_task.cancel()
        if was_scanning and scan.processor is not None:
            await asyncio.to_thread(scan.processor.stop, 5.0)
            await asyncio.to_thread(self._close_provider, scan)
        scan.token = None
        ended = iso()
        await asyncio.to_thread(self.storage.update_scan, scan.id, status="cancelled", ended_at=ended,
                                camera_token_sha256=None, pair_expires_at=None, has_results=False, end_reason="cancelled")
        self.storage.add_event(scan.id, "cancelled", {"source": source, "was_scanning": was_scanning})
        await self._after_finish(scan, reason="cancelled")

    def command(self, scan_id: str, name: str) -> None:
        scan = self._active(scan_id)
        if scan.status != "scanning" or scan.processor is None:
            raise ScanError("not_scanning", http=409)
        try:
            scan.processor.post_command(name)
        except ValueError as exc:
            raise ScanError("unknown_command", http=400) from exc

    def start_finish(self, scan: ActiveScan, reason: str) -> Optional[asyncio.Task]:
        """Begin finalisation as its OWN task (survives the cancellation of whoever asked for it)."""
        if scan.status != "scanning" or scan.finishing:
            return scan.finish_task
        scan.finish_task = asyncio.ensure_future(self._finish(scan, reason))
        return scan.finish_task

    async def finish(self, scan: ActiveScan, reason: str) -> str:
        """Finalise and wait for the result. Idempotent; never leaves a scan in `processing`."""
        task = self.start_finish(scan, reason)
        if task is not None:
            await asyncio.shield(task)
        return scan.status

    async def _finish(self, scan: ActiveScan, reason: str) -> str:
        scan.finishing = True
        scan.status = "processing"
        if scan.demo_task and scan.demo_task is not asyncio.current_task():
            scan.demo_task.cancel()
        await asyncio.to_thread(self.storage.update_scan, scan.id, status="processing")
        self.storage.add_event(scan.id, "finishing", {"reason": reason})
        self._notify_update(scan)
        try:
            await self._finalize(scan, reason)
        except Exception as exc:                                     # last resort - report, never hang
            await self._record_failure(scan, "finalize_failed", f"{type(exc).__name__}: {exc}", reason)
        finally:
            await self._after_finish(scan, reason=reason)
        return scan.status

    def _close_provider(self, scan: ActiveScan) -> None:
        try:
            if scan.provider is not None:
                scan.provider.close()
        finally:
            scan.provider = None
            scan.processor = None
            scan.controller = None

    async def _finalize(self, scan: ActiveScan, reason: str) -> None:
        proc, ctrl = scan.processor, scan.controller
        assert proc is not None and ctrl is not None
        ended = iso()
        await asyncio.to_thread(proc.stop, 5.0)
        counters = proc.metrics.counters()
        interrupted = reason in INTERRUPT_REASONS
        finalize_reason = "interrupted" if interrupted else ("completed" if reason == "completed" else "stopped_by_user")
        interruption = ({"reason": reason, "at": ended, "frames_received": counters["frames_received"],
                         "required_stages_complete": bool(ctrl.required_done)} if interrupted else None)
        inp = ScanInputs(scan_id=scan.id, created_at=scan.created_at, settings=self.settings, model_info=scan.model_info,
                         controller=ctrl, counters=counters, consent=scan.consent, device=scan.device,
                         started_at=scan.started_at, ended_at=ended, calibration_provider=scan.calibration_provider,
                         interrupted=interrupted, interruption=interruption, finalize_reason=finalize_reason)
        try:
            summary = await asyncio.to_thread(self._build_and_write, scan.id, inp)
        except InsufficientData as exc:
            status = "interrupted" if interrupted else "failed"
            scan.status = status
            await asyncio.to_thread(
                self.storage.update_scan, scan.id, status=status, ended_at=ended, has_results=False,
                finalize_reason=finalize_reason, error_code=exc.code, error_message=exc.message, end_reason=reason,
                metrics_json=counters)
            self.storage.add_event(scan.id, status, {"reason": reason, "error": exc.code})
        else:
            status = "interrupted" if interrupted else "completed"
            scan.status = status
            await asyncio.to_thread(
                self.storage.update_scan, scan.id, status=status, ended_at=ended, has_results=True,
                finalize_reason=finalize_reason, quality_status=summary["quality_status"],
                calibration_status=summary["calibration_status"], summary=summary, metrics_json=counters,
                error_code=None, error_message=None, end_reason=reason)
            self.storage.add_event(scan.id, status, {"reason": reason, "frames_received": counters["frames_received"],
                                                     "quality": summary["quality_status"]})
        await asyncio.to_thread(self._close_provider, scan)

    def _build_and_write(self, scan_id: str, inp: ScanInputs) -> dict:
        art = build_artifacts(inp)
        scan_dir = self.storage.scan_dir(scan_id)
        try:
            write_artifacts(scan_dir, art)
        except Exception:
            shutil.rmtree(scan_dir, ignore_errors=True)               # never keep a half-written scan
            raise
        return art.summary

    async def _record_failure(self, scan: ActiveScan, code: str, message: str, reason: str) -> None:
        scan.status = "failed"
        try:
            await asyncio.to_thread(self.storage.update_scan, scan.id, status="failed", ended_at=iso(), has_results=False,
                                    error_code=code, error_message=message[:300], end_reason=reason)
            self.storage.add_event(scan.id, "failed", {"reason": reason, "error": code})
            await asyncio.to_thread(self._close_provider, scan)
        except Exception:
            pass

    async def _after_finish(self, scan: ActiveScan, *, reason: str) -> None:
        row = self.storage.get_scan(scan.id) or {}
        link = scan.camera
        if link is not None:
            if not link.demo:
                link.outbox.put_reliable({"type": "scan_finished", "scan_id": scan.id, "status": scan.status, "reason": reason,
                                          "has_results": bool(row.get("has_results")),
                                          "error": ({"code": row.get("error_code"), "message": row.get("error_message")}
                                                    if row.get("error_code") else None)})
            link.close_code = 1000
            link.outbox.close()                                       # the handler drains, then closes the socket
        self._notify_update(scan)

    # ============================================================================================ dashboards
    def scan_id_for_session(self, session_id: str) -> Optional[str]:
        scan = self._by_session.get(session_id)
        if scan is not None:
            return scan.id
        row = self.storage.get_scan_by_session(session_id)
        return None if row is None else row["id"]

    def static_snapshot(self, scan_id: str) -> dict:
        """Snapshot of a scan that is no longer live (loaded from the database)."""
        return {"type": "snapshot", "scan": self.describe(scan_id), "live": None, "server_time": iso(),
                "preview_enabled": self.settings.preview_to_dashboard}

    def subscribe(self, scan_id: str) -> tuple[ActiveScan, Subscriber]:
        scan = self._active(scan_id)
        sub = Subscriber(Outbox(max_reliable=512))
        scan.subscribers.append(sub)
        if scan.processor is not None:
            scan.processor.want_preview = self.settings.preview_to_dashboard
        sub.outbox.put_reliable(self.snapshot(scan))
        return scan, sub

    def unsubscribe(self, scan: ActiveScan, sub: Subscriber) -> None:
        sub.outbox.close()
        if sub in scan.subscribers:
            scan.subscribers.remove(sub)
        if not scan.subscribers and scan.processor is not None:
            scan.processor.want_preview = False                        # nobody watches -> no thumbnail work

    def snapshot(self, scan: ActiveScan) -> dict:
        live = None
        if scan.processor is not None:
            live = {"guidance": scan.processor.last_guidance,
                    "metrics": scan.processor.metrics.snapshot(waiting=scan.processor.slot.waiting)}
        return {"type": "snapshot", "scan": self.describe(scan.id), "live": live, "server_time": iso(),
                "preview_enabled": self.settings.preview_to_dashboard}

    def _publish(self, scan: ActiveScan, msg: Any, key: Optional[str] = None) -> None:
        for sub in list(scan.subscribers):
            if sub.outbox.closed:
                continue
            if key:
                sub.outbox.put_latest(key, msg)
            else:
                sub.outbox.put_reliable(msg)

    def _notify_update(self, scan: ActiveScan) -> None:
        if scan.subscribers:
            self._publish(scan, {"type": "scan_update", "scan": self.describe(scan.id)})

    # ============================================================================================ description
    def describe(self, scan_id: str, row: Optional[dict] = None) -> dict:
        row = row or self.storage.get_scan(scan_id)
        if row is None:
            raise NotFound(scan_id)
        scan = self.scans.get(scan_id)
        consent = scan.consent if scan is not None and scan.consent.granted_at is not None \
            else self.storage.current_consent(scan_id)
        out = {k: row[k] for k in ("id", "session_id", "status", "created_at", "started_at", "ended_at", "updated_at", "provider",
                                   "synthetic", "calibration_provider", "calibration_status", "quality_status",
                                   "has_results", "finalize_reason", "end_reason", "summary", "device", "metrics")}
        out["error"] = {"code": row["error_code"], "message": row["error_message"]} if row["error_code"] else None
        out["consent"] = None if consent is None else consent_public(consent)
        out["camera_connected"] = bool(scan and scan.camera and not scan.camera.outbox.closed)
        pairing_active = bool(scan and self.pairing(scan_id))
        out["pairing"] = {"active": pairing_active, "expires_at": scan.pair_expires_at if pairing_active and scan else None}
        out["live"] = None
        if scan is not None and scan.processor is not None and scan.status == "scanning":
            out["live"] = {"guidance": scan.processor.last_guidance}
        if row["has_results"]:
            base = f"/api/scans/{scan_id}"
            out["links"] = {"landmarks": f"{base}/landmarks", "measurements": f"{base}/measurements",
                            "quality": f"{base}/quality", "calibration": f"{base}/calibration", "model": f"{base}/model",
                            "model_glb": f"{base}/model.glb", "geometry_ply": f"{base}/geometry.ply",
                            "previews": f"{base}/preview/{{name}}", "export": f"{base}/export"}
        else:
            out["links"] = None
        return out

    # ============================================================================================ background sweeper
    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self._sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception:                                         # the sweeper must survive anything
                pass

    async def _sweep_once(self) -> None:
        now = time.monotonic()
        lim = self.settings.limits
        for scan in list(self.scans.values()):
            if scan.status == "waiting_for_camera" and now > scan.pair_deadline:
                scan.status, scan.finishing = "expired", True
                scan.token = None
                await asyncio.to_thread(self.storage.update_scan, scan.id, status="expired", ended_at=iso(),
                                        camera_token_sha256=None, pair_expires_at=None, end_reason="expired")
                self.storage.add_event(scan.id, "expired", None)
                if scan.camera and not scan.camera.demo:
                    scan.camera.outbox.put_reliable({"type": "error", "code": "pairing_expired",
                                                     "message": MESSAGES_FA["pairing_expired"]})
                await self._after_finish(scan, reason="expired")
            elif scan.status == "scanning":
                if now - scan.last_frame_mono > lim.frame_timeout_s:
                    await self.finish(scan, "frame_timeout")
                elif now - scan.started_mono > lim.max_scan_s:
                    await self.finish(scan, "max_duration")
                elif scan.subscribers and scan.processor is not None and now - scan.last_metrics_mono >= 1.0:
                    scan.last_metrics_mono = now                       # metrics keep flowing even without frames
                    self._publish(scan, {"type": "metrics", "scan_id": scan.id,
                                         "metrics": scan.processor.metrics.snapshot(waiting=scan.processor.slot.waiting)},
                                  key="metrics")
            elif scan.status in ("completed", "interrupted", "failed", "cancelled", "expired"):
                if not scan.subscribers and scan.camera is None and (scan.finish_task is None or scan.finish_task.done()):
                    self.scans.pop(scan.id, None)
                    self._by_session.pop(scan.session_id, None)

    # ============================================================================================ demo (synthetic provider only)
    async def _start_demo(self, scan: ActiveScan) -> None:
        """Operator-started demo: the SYNTHETIC provider replays a scripted head motion; no person is scanned.

        Used to try the dashboard / results / export without a phone, HTTPS or the MediaPipe model. Labelled
        `synthetic` everywhere; the consent item is recorded with source 'demo'.
        """
        consent = Consent(processing=True, store_frames=False, training_export=False, granted_at=iso())
        await asyncio.to_thread(self.storage.record_consent, scan.id, consent, source="demo")
        scan.consent = consent
        link = CameraLink(Outbox(), client="demo-feeder", connected_at=iso(), user_agent="", demo=True)
        scan.camera = link
        await self.start_scan(scan, link, {"device": "demo-feeder", "requested_resolution": "720x1280", "requested_fps": 10,
                                           "actual": {"width": 720, "height": 1280, "frame_rate": 10}})
        scan.demo_task = asyncio.create_task(self._demo_feeder(scan), name=f"demo-{scan.id[:8]}")

    async def _demo_feeder(self, scan: ActiveScan) -> None:
        import cv2
        w, h, fps = 720, 1280, self.demo_fps
        ok, buf = cv2.imencode(".jpg", textured_frame(w, h, None, seed=1), [int(cv2.IMWRITE_JPEG_QUALITY), 70])
        jpeg = buf.tobytes()
        seq = 0
        while scan.status == "scanning":
            seq += 1
            try:
                self.submit_frame(scan, DecodedFrame(seq=seq, t_ms=None, width=w, height=h, jpeg=jpeg))
            except ScanError:
                break
            await asyncio.sleep(1.0 / fps)
