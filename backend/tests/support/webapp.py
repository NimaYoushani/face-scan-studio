"""Build the real ASGI app against a temp directory with the synthetic provider (for API / WebSocket tests)."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path

from starlette.testclient import TestClient

from app.config import Settings
from app.engine.face_landmarker import ProviderStatus, SyntheticProvider
from app.main import create_app
from app.protocol import encode_frame
from app.version import POLICY_VERSION
from tests.support.frames import jpeg_bytes

ADMIN_KEY = "test-admin-key-0123456789abcdef"
W, H = 360, 640


class SteppedProvider(SyntheticProvider):
    """Synthetic head whose script advances 0.1 s per PROCESSED frame instead of with the wall clock - a whole guided
    scan runs in about a second and does not depend on how fast the test machine is."""

    def __init__(self, step_ms: int = 100, **kw):
        super().__init__(**kw)
        self._n, self._step = 0, step_ms

    def detect(self, frame_bgr, timestamp_ms):
        self._n += 1
        return super().detect(frame_bgr, 1000 + self._n * self._step)


def make_settings(tmp_path: Path, **overrides) -> Settings:
    s = Settings()
    s.data_dir, s.storage_dir = tmp_path / "data", tmp_path / "storage"
    s.frontend_dist = tmp_path / "dist"
    s.admin_key = ADMIN_KEY
    s.provider = "synthetic"
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def make_app(tmp_path: Path, *, factory=None, settings: Settings | None = None, **overrides):
    settings = settings or make_settings(tmp_path, **overrides)
    factory = factory or (lambda: SteppedProvider())
    proto = SyntheticProvider()
    status = ProviderStatus(True, "synthetic", True, None, proto.info)
    return create_app(settings, provider_factory=factory, provider_status=status), settings


@contextmanager
def running(tmp_path: Path, *, factory=None, settings: Settings | None = None, **overrides):
    """Yield (client, settings); the client sends the admin key header and talks to http://localhost."""
    app, settings = make_app(tmp_path, factory=factory, settings=settings, **overrides)
    with TestClient(app, base_url="http://localhost") as client:
        client.headers["X-Admin-Key"] = ADMIN_KEY
        yield client, settings


def create_scan(client, **body):
    r = client.post("/api/scans", json=body)
    assert r.status_code == 201, r.text
    j = r.json()
    return j["scan"], j["pairing"]


def grant_consent(client, pairing, *, processing=True, store_frames=False, training_export=False):
    r = client.post(f"/api/camera/{pairing['session_id']}/consent",
                    headers={"Authorization": f"Bearer {pairing['token']}", "X-Admin-Key": ""},
                    json={"processing": processing, "store_frames": store_frames, "training_export": training_export,
                          "policy_version": POLICY_VERSION})
    return r


def connect_phone(client, pairing, *, origin: str | None = None):
    """Open /ws/camera, send hello and return (ws_context, ack)."""
    headers = {"Origin": origin} if origin else {}
    return client.websocket_connect(f"ws://localhost/ws/camera/{pairing['session_id']}", headers=headers)


def hello(ws, pairing, protocol: int = 1):
    ws.send_text(json.dumps({"type": "hello", "protocol": protocol, "token": pairing["token"]}))
    return ws.receive_json()


def start_msg(scan_id: str, **kw):
    return json.dumps({"type": "start_scan", "scan_id": scan_id, "device": "mobile-camera-client",
                       "requested_resolution": "1280x720", "requested_fps": 15, "encoding": "jpeg",
                       "actual": {"width": W, "height": H, "frame_rate": 15, "facing_mode": "user"}, **kw})


_JPEG = None


def frame_bytes(seq: int) -> bytes:
    global _JPEG
    if _JPEG is None:
        _JPEG = jpeg_bytes(W, H)
    return encode_frame(_JPEG, seq=seq, t_ms=float(seq * 100), width=W, height=H)


def recv_until(ws, pred, *, limit: int = 400):
    """Read messages until `pred(msg)` is true (returns it); fails after `limit` messages."""
    seen = []
    for _ in range(limit):
        msg = ws.receive_json()
        seen.append(msg)
        if pred(msg):
            return msg
    raise AssertionError(f"expected message not received; last types: {[m.get('type') for m in seen[-8:]]}")


def wait_status(client, scan_id: str, statuses, timeout: float = 15.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        s = client.get(f"/api/scans/{scan_id}").json()["scan"]
        if s["status"] in statuses:
            return s
        time.sleep(0.05)
    raise AssertionError(f"scan {scan_id} did not reach {statuses}; last={s['status']}")
