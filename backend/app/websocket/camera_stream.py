"""`/ws/camera/{session_id}` - the phone's camera stream (spec §26).

Client -> server
    text   {"type":"hello","protocol":1,"token":"..."}                    first message, within hello_timeout_s
    text   {"type":"start_scan","scan_id":"...","device":"mobile-camera-client","requested_resolution":"1280x720",
            "requested_fps":15,"encoding":"jpeg","actual":{"width":..,"height":..,"frame_rate":..,"facing_mode":"user"}}
    binary versioned envelope (b"FS", v1, JSON header, JPEG) - NO Base64
    text   {"type":"stop_scan"}   {"type":"ping","t":..}
Server -> client
    hello_ack, scan_started, ack{seq,frame_id}, frame_result{...}, error{code,message}, scan_finished, pong

The server records its own frame number and receive time; the phone's clock is never trusted. A frame that cannot be
parsed is rejected with an error message and counted - it never crashes the stream. The server keeps at most ONE
frame waiting for inference (newest replaces older); the phone should keep at most ONE unacknowledged frame.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Optional

from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from ..protocol import EnvelopeError, decode_frame
from ..services.outbox import CLOSED
from ..services.scan_manager import ActiveScan, CameraLink, ScanError
from ..utils.common import dumps, iso
from ..utils.security import client_address
from ..version import PROTOCOL_VERSION

CLOSE_BAD_REQUEST, CLOSE_TOO_BIG, CLOSE_HELLO_TIMEOUT, CLOSE_RATE = 4400, 4413, 4408, 4429


class _Bucket:
    """Token bucket for text messages (a flood of tiny JSON messages must not eat the CPU)."""

    def __init__(self, per_second: float, burst: float):
        self.rate, self.burst, self.tokens, self.t = per_second, burst, burst, time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


class _ErrorGate:
    """At most one error message per code per half second (a broken client must not get a message storm)."""

    def __init__(self) -> None:
        self.last: dict[str, float] = {}

    def allow(self, code: str) -> bool:
        now = time.monotonic()
        if now - self.last.get(code, -1e9) < 0.5:
            return False
        self.last[code] = now
        return True


async def _pump(ws: WebSocket, link: CameraLink) -> None:
    """Outbox -> socket. When the outbox closes (scan finished / session over) the server closes the socket."""
    try:
        while True:
            msg = await link.outbox.get()
            if msg is CLOSED:
                break
            if isinstance(msg, (bytes, bytearray)):
                await ws.send_bytes(bytes(msg))
            else:
                await ws.send_text(dumps(msg))
    except Exception:                                           # the socket is gone
        pass
    finally:
        if ws.application_state == WebSocketState.CONNECTED:
            try:
                await ws.close(code=link.close_code)
            except Exception:
                pass


async def _recv_text_first(ws: WebSocket, timeout: float, max_bytes: int) -> dict:
    msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
    if msg["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(msg.get("code", 1000))
    text = msg.get("text")
    if text is None:
        raise ScanError("bad_request", "پیام اول باید hello (متنی) باشد.", ws_close=CLOSE_BAD_REQUEST)
    return _parse_json(text, max_bytes)


def _parse_json(text: str, max_bytes: int) -> dict:
    if len(text.encode("utf-8")) > max_bytes:
        raise ScanError("bad_request", "پیام بیش از حد بزرگ است.", ws_close=CLOSE_TOO_BIG)
    try:
        obj = json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except ValueError:
        raise ScanError("bad_json", "پیام JSON معتبر نیست.", ws_close=CLOSE_BAD_REQUEST)
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        raise ScanError("bad_request", "پیام باید شیء JSON با فیلد type باشد.", ws_close=CLOSE_BAD_REQUEST)
    return obj


async def camera_endpoint(ws: WebSocket) -> None:
    ctx = ws.app.state.ctx
    manager, lim = ctx.manager, ctx.settings.limits
    session_id = ws.path_params["session_id"]
    client = client_address(ws.scope)
    await ws.accept()
    scan: Optional[ActiveScan] = None
    link: Optional[CameraLink] = None
    pump: Optional[asyncio.Task] = None
    gate, bucket = _ErrorGate(), _Bucket(lim.max_text_per_second, lim.max_text_per_second * 2)
    try:
        # --- 1. hello (authentication) ------------------------------------------------------------------------------
        hello = await _recv_text_first(ws, lim.hello_timeout_s, lim.max_text_message_bytes)
        if hello.get("type") != "hello":
            raise ScanError("bad_request", "پیام اول باید hello باشد.", ws_close=CLOSE_BAD_REQUEST)
        if hello.get("protocol") != PROTOCOL_VERSION:
            raise ScanError("bad_request", f"نسخهٔ پروتکل پشتیبانی نمی‌شود (لازم: {PROTOCOL_VERSION}).", ws_close=CLOSE_BAD_REQUEST)
        token = hello.get("token")
        scan, link = await manager.camera_connect(session_id, token if isinstance(token, str) else None, client,
                                                  ws.headers.get("user-agent", ""))
        link.outbox.put_reliable({
            "type": "hello_ack", "protocol": PROTOCOL_VERSION, "scan_id": scan.id, "status": scan.status,
            "consent": manager.describe(scan.id)["consent"], "capture": manager.capture_config(),
            "limits": manager.limits_for_phone(), "synthetic": manager.provider_status.synthetic, "server_time": iso()})
        pump = asyncio.create_task(_pump(ws, link))

        # --- 2. main loop -------------------------------------------------------------------------------------------
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is not None:
                await _on_frame(manager, lim, scan, link, data, gate)
            elif msg.get("text") is not None:
                if not bucket.take():
                    raise ScanError("rate_limited", "پیام‌های متنی بیش از حد مجاز است.", ws_close=CLOSE_RATE)
                await _on_text(manager, scan, link, _parse_json(msg["text"], lim.max_text_message_bytes), gate)
    except WebSocketDisconnect:
        pass
    except asyncio.TimeoutError:
        await _reject(ws, link, "hello_timeout", "پیام hello در زمان مجاز نرسید.", CLOSE_HELLO_TIMEOUT)
    except ScanError as exc:
        await _reject(ws, link, exc.code, exc.message, exc.ws_close)
    except Exception:                                           # never let a handler bug leak a stack trace to the phone
        await _reject(ws, link, "internal_error", "خطای داخلی سرور.", 1011)
    finally:
        if scan is not None and link is not None:
            await manager.camera_disconnected(scan, link)
        if pump is not None:
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass
        if ws.application_state == WebSocketState.CONNECTED:
            try:
                await ws.close()
            except Exception:
                pass


async def _reject(ws: WebSocket, link: Optional[CameraLink], code: str, message: str, close_code: int) -> None:
    """Tell the peer what was wrong, then close. Before authentication nothing but the code is revealed."""
    try:
        if ws.application_state == WebSocketState.CONNECTED:
            await ws.send_text(dumps({"type": "error", "code": code, "message": message, "fatal": True}))
            await ws.close(code=close_code)
    except Exception:
        pass


async def _on_frame(manager, lim, scan: ActiveScan, link: CameraLink, data: bytes, gate: _ErrorGate) -> None:
    try:
        frame = decode_frame(data, max_bytes=lim.max_frame_bytes, min_dim=lim.min_dimension, max_dim=lim.max_dimension)
    except EnvelopeError as exc:
        streak = manager.note_protocol_error(scan, exc.code)
        if gate.allow(exc.code):
            link.outbox.put_reliable({"type": "error", "code": exc.code, "message": exc.message})
        if streak > lim.max_protocol_errors:
            raise ScanError("bad_request", "تعداد زیادی فریم نامعتبر پشت‌سرهم دریافت شد.", ws_close=CLOSE_BAD_REQUEST)
        return
    try:
        res = manager.submit_frame(scan, frame)
    except ScanError as exc:
        if scan.status == "processing":
            return                              # the scan is being finalised: late frames are ignored, `scan_finished` follows
        if gate.allow(exc.code):
            link.outbox.put_reliable({"type": "error", "code": exc.code, "message": exc.message})
        return
    link.outbox.put_reliable({"type": "ack", "seq": frame.seq, "frame_id": res.frame_id, "replaced_older": res.replaced})


async def _on_text(manager, scan: ActiveScan, link: CameraLink, obj: dict, gate: _ErrorGate) -> None:
    kind = obj["type"]
    try:
        if kind == "start_scan":
            await manager.start_scan(scan, link, obj)
        elif kind == "stop_scan":
            if obj.get("scan_id") not in (None, scan.id):
                raise ScanError("scan_mismatch")
            await manager.stop_scan(scan.id, source="phone")
        elif kind == "ping":
            link.outbox.put_reliable({"type": "pong", "t": obj.get("t") if isinstance(obj.get("t"), (int, float)) else None,
                                      "server_time": iso()})
        elif kind == "hello":
            raise ScanError("bad_request", "hello فقط یک‌بار و در ابتدا مجاز است.")
        else:
            raise ScanError("bad_request", f"نوع پیام ناشناخته است: {kind[:40]}")
    except ScanError as exc:
        if exc.ws_close in (4401, 4404, 4409, 4410, 4429):       # authentication-level failures end the connection
            raise
        link.outbox.put_reliable({"type": "error", "code": exc.code, "message": exc.message})
