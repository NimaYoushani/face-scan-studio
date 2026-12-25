"""`/ws/dashboard/{session_id}` - live view for the operator's dashboard (spec §26).

Authentication: the operator's session cookie (or X-Admin-Key header). Same-origin only (checked in the middleware).

Server -> dashboard
    snapshot{scan, live{guidance,metrics}}      first message
    scan_update{scan}                           every status change / camera connect / consent
    guidance{guidance}                          instruction for the person being scanned (latest wins)
    frame{frame_id, face_detected, landmark_count, pose, quality, overlay{points}, latency_ms, ...}   (latest wins)
    <binary>                                    preview JPEG in the same versioned envelope as camera frames, seq = frame_id
    metrics{metrics{fps_in, fps_processed, latency_ms, inference_ms, dropped, queue ...}}             (latest wins)
Dashboard -> server
    {"type":"stop_scan"} {"type":"cancel_scan"} {"type":"skip_stage"} {"type":"restart_stage"} {"type":"ping"}

Every dashboard has its own Outbox: live messages are coalesced ("latest wins"), so a slow browser sees fewer live
updates instead of making the scan or the server slower.
"""
from __future__ import annotations

import asyncio
import json
from typing import Optional

from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from ..services.outbox import CLOSED
from ..services.scan_manager import ScanError
from ..utils.common import dumps, iso
from ..utils.security import RateLimited, client_address
from .camera_stream import CLOSE_BAD_REQUEST, CLOSE_RATE, CLOSE_TOO_BIG, _Bucket, _parse_json

CLOSE_UNAUTHORIZED, CLOSE_NOT_FOUND = 4401, 4404
COMMANDS = ("stop_scan", "cancel_scan", "skip_stage", "restart_stage")


async def _pump(ws: WebSocket, outbox) -> None:
    try:
        while True:
            msg = await outbox.get()
            if msg is CLOSED:
                break
            if isinstance(msg, (bytes, bytearray)):
                await ws.send_bytes(bytes(msg))
            else:
                await ws.send_text(dumps(msg))
    except Exception:
        pass
    finally:
        if ws.application_state == WebSocketState.CONNECTED:
            try:
                await ws.close(code=1000 if not outbox.overflowed else 1013)
            except Exception:
                pass


async def dashboard_endpoint(ws: WebSocket) -> None:
    ctx = ws.app.state.ctx
    manager, lim = ctx.manager, ctx.settings.limits
    client = client_address(ws.scope)
    try:
        authed = ctx.auth.authenticate(ws.headers, ws.cookies, client)
    except RateLimited:
        authed = False
    if not authed:
        await ws.close(code=CLOSE_UNAUTHORIZED)                  # before accept -> HTTP 403 on the handshake
        return
    scan_id = manager.scan_id_for_session(ws.path_params["session_id"])
    if scan_id is None:
        await ws.close(code=CLOSE_NOT_FOUND)
        return
    await ws.accept()

    try:
        scan, sub = manager.subscribe(scan_id)
    except ScanError:                                            # finished long ago: one static snapshot, then close
        try:
            await ws.send_text(dumps(manager.static_snapshot(scan_id)))
            await ws.close(code=1000)
        except Exception:
            pass
        return

    pump = asyncio.create_task(_pump(ws, sub.outbox))
    bucket = _Bucket(lim.max_text_per_second, lim.max_text_per_second * 2)
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            text = msg.get("text")
            if text is None:
                continue                                         # dashboards never send binary; ignore it
            if not bucket.take():
                await ws.close(code=CLOSE_RATE)
                break
            try:
                obj = _parse_json(text, lim.max_text_message_bytes)
                await _command(manager, scan_id, sub, obj)
            except ScanError as exc:
                if exc.ws_close == CLOSE_TOO_BIG:
                    await ws.close(code=CLOSE_TOO_BIG)
                    break
                sub.outbox.put_reliable({"type": "error", "code": exc.code, "message": exc.message})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        manager.unsubscribe(scan, sub)
        pump.cancel()
        try:
            await pump
        except (asyncio.CancelledError, Exception):
            pass


async def _command(manager, scan_id: str, sub, obj: dict) -> None:
    kind = obj["type"]
    if kind == "ping":
        sub.outbox.put_reliable({"type": "pong", "t": obj.get("t") if isinstance(obj.get("t"), (int, float)) else None,
                                 "server_time": iso()})
    elif kind == "stop_scan":
        await manager.stop_scan(scan_id, source="dashboard", wait=False)
    elif kind == "cancel_scan":
        await manager.cancel_scan(scan_id, source="dashboard")
    elif kind in ("skip_stage", "restart_stage"):
        manager.command(scan_id, kind)
    else:
        raise ScanError("unknown_command", http=400)
