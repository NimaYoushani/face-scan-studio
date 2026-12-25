"""Runtime settings, quality thresholds and guided-scan configuration.

All numeric thresholds are *starting points* (spec §6.3/§7/§27): they must be tuned on real devices.
Every scan records the exact values it ran with (see ScanManager), so results stay interpretable.
"""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class QualityThresholds:
    # framing: face height relative to min(frame_w, frame_h)
    min_face_height_ratio: float = 0.34
    max_face_height_ratio: float = 0.92
    max_off_center: float = 0.22          # |bbox centre - frame centre| / frame size
    min_in_frame_ratio: float = 0.99      # share of mesh landmarks inside the frame
    # image
    min_sharpness: float = 35.0           # variance of Laplacian on a 256 px wide face crop
    min_mean_luma: float = 55.0
    max_mean_luma: float = 205.0
    max_clip_high: float = 0.10           # share of face pixels >= 250
    max_clip_low: float = 0.30            # share of face pixels <= 8
    min_contrast: float = 22.0            # std of luma inside the face crop
    # temporal
    max_motion: float = 0.020             # mean landmark shift per frame / face width


@dataclass(frozen=True)
class StageTarget:
    key: str
    yaw: tuple[float, float]              # accepted range, degrees (+ = subject's left)
    pitch: tuple[float, float]            # accepted range, degrees (+ = looking up)
    roll_max: float
    required: bool
    hold_frames: int                      # consecutive acceptable frames needed to finish the stage
    target_hint_deg: Optional[float] = None


@dataclass(frozen=True)
class GuidedScanConfig:
    stages: tuple[StageTarget, ...] = (
        StageTarget("front", yaw=(-8, 8), pitch=(-10, 10), roll_max=8, required=True, hold_frames=12),
        StageTarget("turn_left", yaw=(25, 50), pitch=(-15, 15), roll_max=12, required=True,
                    hold_frames=6, target_hint_deg=35),
        StageTarget("turn_right", yaw=(-50, -25), pitch=(-15, 15), roll_max=12, required=True,
                    hold_frames=6, target_hint_deg=-35),
        StageTarget("look_up", yaw=(-12, 12), pitch=(10, 28), roll_max=12, required=False,
                    hold_frames=6, target_hint_deg=15),
        StageTarget("look_down", yaw=(-12, 12), pitch=(-28, -10), roll_max=12, required=False,
                    hold_frames=6, target_hint_deg=-15),
        # spec §7 "بررسی نهایی - ثابت بمانید": face forward again and hold still
        StageTarget("final_check", yaw=(-8, 8), pitch=(-10, 10), roll_max=8, required=False, hold_frames=8),
    )
    prepare_frames: int = 6               # acceptable frames (any pose within +-20 deg) before 'front'
    prepare_max_abs_deg: float = 20.0
    stage_timeout_s: float = 60.0         # optional stages are skipped after this; required ones only warn
    min_measurement_confidence: float = 0.5


@dataclass(frozen=True)
class CaptureDefaults:
    """Starting point for the phone camera (spec §27) - real values come from the track settings and are recorded."""
    width: int = 1280
    height: int = 720
    capture_fps: int = 15
    send_fps: int = 10
    jpeg_quality: float = 0.75
    max_in_flight: int = 1               # phone: at most one unsent / unacknowledged frame
    max_queue: int = 1                   # server: at most one frame waiting for inference (newest replaces older)


@dataclass(frozen=True)
class Limits:
    max_frame_bytes: int = 2 * 1024 * 1024
    min_dimension: int = 160
    max_dimension: int = 4096
    max_text_message_bytes: int = 64 * 1024
    max_json_body_bytes: int = 64 * 1024
    max_scans_listed: int = 200
    pair_code_ttl_s: int = 15 * 60
    pair_attempts_per_minute: int = 8
    login_attempts_per_minute: int = 8
    session_ttl_s: int = 12 * 3600
    hello_timeout_s: float = 10.0
    frame_timeout_s: float = 15.0        # scanning without any frame for this long -> interrupted
    max_scan_s: float = 600.0            # safety stop
    max_active_scans: int = 2
    max_protocol_errors: int = 40        # consecutive invalid frames before the camera is disconnected
    max_text_per_second: int = 40


@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 8000
    data_dir: Path = PROJECT_ROOT / "data"
    storage_dir: Path = PROJECT_ROOT / "backend" / "storage"
    schemas_dir: Path = PROJECT_ROOT / "schemas"
    model_path: Path = PROJECT_ROOT / "backend" / "models" / "face_landmarker.task"
    frontend_dist: Path = PROJECT_ROOT / "frontend" / "dist"
    provider: str = "mediapipe"           # mediapipe | synthetic (demo)
    admin_key: str = ""
    public_host: Optional[str] = None     # host/IP shown to the phone (defaults to detected LAN IP)
    tls_enabled: bool = False             # only affects the 'Secure' cookie flag and printed URLs
    preview_to_dashboard: bool = True
    preview_max_fps: float = 6.0
    calibration_provider: str = "none"    # none | iris_prior (experimental, opt-in)
    quality: QualityThresholds = field(default_factory=QualityThresholds)
    guided: GuidedScanConfig = field(default_factory=GuidedScanConfig)
    limits: Limits = field(default_factory=Limits)
    capture: CaptureDefaults = field(default_factory=CaptureDefaults)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "facescan.sqlite3"

    @property
    def scans_dir(self) -> Path:
        return self.data_dir / "scans"

    @property
    def exports_dir(self) -> Path:
        return self.storage_dir / "exports"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.scans_dir, self.storage_dir, self.exports_dir):
            d.mkdir(parents=True, exist_ok=True)

    def thresholds_record(self) -> dict:
        """JSON-able snapshot stored in every scan."""
        return {"quality": asdict(self.quality), "guided": asdict(self.guided), "limits": asdict(self.limits),
                "capture_defaults": asdict(self.capture)}

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        s = cls()
        s.host = e("FACESCAN_HOST", s.host)
        s.port = int(e("FACESCAN_PORT", s.port))
        if e("FACESCAN_DATA_DIR"):
            s.data_dir = Path(e("FACESCAN_DATA_DIR")).expanduser().resolve()
        if e("FACESCAN_MODEL_PATH"):
            s.model_path = Path(e("FACESCAN_MODEL_PATH")).expanduser().resolve()
        if e("FACESCAN_FRONTEND_DIST"):
            s.frontend_dist = Path(e("FACESCAN_FRONTEND_DIST")).expanduser().resolve()
        s.provider = e("FACESCAN_PROVIDER", s.provider).lower()
        s.public_host = e("FACESCAN_PUBLIC_HOST") or None
        s.tls_enabled = e("FACESCAN_TLS", "0") in ("1", "true", "yes")
        s.calibration_provider = e("FACESCAN_CALIBRATION", s.calibration_provider).lower()
        s.preview_to_dashboard = e("FACESCAN_PREVIEW", "1") not in ("0", "false", "no")
        s.admin_key = e("FACESCAN_ADMIN_KEY", "")
        override = e("FACESCAN_THRESHOLDS_JSON")
        if override:
            raw = json.loads(Path(override).read_text(encoding="utf-8"))
            if "quality" in raw:
                s.quality = QualityThresholds(**{**asdict(s.quality), **raw["quality"]})
        if not s.admin_key:
            s.admin_key = load_or_create_admin_key(s.data_dir)
        return s


def load_or_create_admin_key(data_dir: Path) -> str:
    """Persisted random key protecting the dashboard (Jupyter-style: printed in the server banner)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "admin_key"
    if path.exists():
        key = path.read_text(encoding="utf-8").strip()
        if len(key) >= 16:
            return key
    key = secrets.token_urlsafe(24)
    path.write_text(key, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key
