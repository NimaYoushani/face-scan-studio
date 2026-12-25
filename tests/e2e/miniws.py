"""Minimal RFC 6455 server protocol for uvicorn - TEST HARNESS ONLY.

The product runs on ``uvicorn[standard]`` (the ``websockets`` package).  This module exists so that the browser end-to-end
test (``tests/e2e/run_e2e.py``) can run on a machine where neither ``websockets`` nor ``wsproto`` can be installed:

    uvicorn.Config(app, ws=MiniWebSocketProtocol, ws_max_size=...)

What it implements (enough for this app, nothing more): the opening handshake, text / binary messages, fragmented
messages, ping -> pong, the closing handshake, a message size limit and strict UTF-8 for text.  It does NOT implement
extensions (no permessage-deflate), server-initiated keep-alive pings, or TLS-specific behaviour (uvicorn handles TLS).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import struct
from typing import Any, Optional
from urllib.parse import unquote

from uvicorn.protocols.utils import get_local_addr, get_remote_addr, is_ssl

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
log = logging.getLogger("miniws")


def unmask(data: bytes, mask: bytes) -> bytes:
    """XOR with the 4-byte masking key, at C speed (a 1 MB JPEG must not cost 100 ms)."""
    n = len(data)
    if n == 0:
        return b""
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


def build_frame(opcode: int, payload: bytes) -> bytes:
    """A server -> client frame: FIN set, never masked."""
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


class MiniWebSocketProtocol(asyncio.Protocol):
    def __init__(self, config, server_state, app_state: dict[str, Any], _loop: Optional[asyncio.AbstractEventLoop] = None):
        if not config.loaded:
            config.load()
        self.config = config
        self.app = config.loaded_app
        self.loop = _loop or asyncio.get_event_loop()
        self.logger = logging.getLogger("uvicorn.error")
        self.root_path = config.root_path
        self.asgi_version = config.asgi_version
        self.app_state = app_state
        self.connections = server_state.connections
        self.tasks = server_state.tasks
        self.default_headers = server_state.default_headers
        self.max_size = int(config.ws_max_size)

        self.transport: asyncio.Transport = None          # type: ignore[assignment]
        self.server = None
        self.client = None
        self.scheme = "ws"
        self.queue: asyncio.Queue = asyncio.Queue()
        self.buf = bytearray()
        self.head_done = False
        self.handshake_complete = False
        self.close_sent = False
        self.disconnected = False
        self.writable = asyncio.Event()
        self.writable.set()
        self.close_timer: Optional[asyncio.TimerHandle] = None
        self._parts: list[bytes] = []
        self._opcode: Optional[int] = None
        self._size = 0
        self._discard = False                                # after a protocol failure: ignore what the peer still sends
        self.scope: dict[str, Any] = {}

    # ------------------------------------------------------------------------------------------ asyncio.Protocol
    def connection_made(self, transport) -> None:                      # type: ignore[override]
        self.connections.add(self)
        self.transport = transport
        self.server = get_local_addr(transport)
        self.client = get_remote_addr(transport)
        self.scheme = "wss" if is_ssl(transport) else "ws"

    def connection_lost(self, exc) -> None:
        self.queue.put_nowait({"type": "websocket.disconnect", "code": 1005 if self.handshake_complete else 1006})
        self.connections.discard(self)
        self.handshake_complete = True
        self.disconnected = True
        self.writable.set()
        if self.close_timer is not None:
            self.close_timer.cancel()
            self.close_timer = None
        if exc is None:
            self.transport.close()

    def eof_received(self) -> None:
        pass

    def pause_writing(self) -> None:
        self.writable.clear()

    def resume_writing(self) -> None:
        self.writable.set()

    def shutdown(self) -> None:
        if self.close_timer is not None:
            self.close_timer.cancel()
            self.close_timer = None
        if self.handshake_complete and not self.close_sent and not self.transport.is_closing():
            self.queue.put_nowait({"type": "websocket.disconnect", "code": 1012})
            self.transport.write(build_frame(8, struct.pack("!H", 1012)))
        elif not self.handshake_complete:
            self._http_reply(500, "Internal Server Error")
        self.transport.close()

    def data_received(self, data: bytes) -> None:
        if self._discard:
            return
        self.buf += data
        if not self.head_done:
            end = self.buf.find(b"\r\n\r\n")
            if end < 0:
                if len(self.buf) > 65536:
                    self._http_reply(431, "Request Header Fields Too Large")
                    self.transport.close()
                return
            head = bytes(self.buf[:end])
            del self.buf[:end + 4]
            self.head_done = True
            if not self._handle_head(head):
                return
        self._parse_frames()

    # ------------------------------------------------------------------------------------------ handshake
    def _http_reply(self, status: int, phrase: str) -> None:
        if self.transport is None or self.transport.is_closing():
            return
        body = phrase.encode()
        self.transport.write(f"HTTP/1.1 {status} {phrase}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                             f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)

    def _handle_head(self, head: bytes) -> bool:
        lines = head.split(b"\r\n")
        try:
            method, target, _version = lines[0].decode("latin-1").split(" ", 2)
        except ValueError:
            self._http_reply(400, "Bad Request"); self.transport.close(); return False
        headers: list[tuple[bytes, bytes]] = []
        h: dict[str, str] = {}
        for line in lines[1:]:
            name, _, value = line.partition(b":")
            headers.append((name.strip().lower(), value.strip()))
            h[name.strip().lower().decode("latin-1")] = value.strip().decode("latin-1")
        ok = (method == "GET" and h.get("upgrade", "").lower() == "websocket" and "upgrade" in h.get("connection", "").lower()
              and h.get("sec-websocket-version") == "13" and bool(h.get("sec-websocket-key")))
        if not ok:
            self._http_reply(400, "Bad Request"); self.transport.close(); return False
        self.ws_key = h["sec-websocket-key"].encode()
        raw_path, _, query = target.partition("?")
        subprotocols = [p.strip() for p in h.get("sec-websocket-protocol", "").split(",") if p.strip()]
        self.scope = {
            "type": "websocket",
            "asgi": {"version": self.asgi_version, "spec_version": "2.4"},
            "http_version": "1.1",
            "scheme": self.scheme,
            "server": self.server,
            "client": self.client,
            "root_path": self.root_path,
            "path": self.root_path + unquote(raw_path),
            "raw_path": (self.root_path + raw_path).encode("ascii", "ignore"),
            "query_string": query.encode("ascii", "ignore"),
            "headers": headers,
            "subprotocols": subprotocols,
            "state": self.app_state.copy(),
            "extensions": {},
        }
        self.queue.put_nowait({"type": "websocket.connect"})
        task = self.loop.create_task(self._run_asgi())
        task.add_done_callback(self.tasks.discard)
        self.tasks.add(task)
        return True

    # ------------------------------------------------------------------------------------------ frames in
    def _fail(self, code: int, reason: str) -> None:
        """Fail the connection: send a close frame, keep draining (an immediate close would RST a peer that is still
        sending), and drop the TCP connection when the peer answers or after 2 s."""
        if self.transport.is_closing():
            return
        if not self.close_sent:
            self.close_sent = True
            self.queue.put_nowait({"type": "websocket.disconnect", "code": code, "reason": reason})
            self.transport.write(build_frame(8, struct.pack("!H", code) + reason.encode()[:100]))
        self._discard = True
        if self.close_timer is None:
            self.close_timer = self.loop.call_later(2.0, self.transport.close)

    def _parse_frames(self) -> None:
        while not self.disconnected:
            buf = self.buf
            if len(buf) < 2:
                return
            b0, b1 = buf[0], buf[1]
            fin, rsv, opcode = bool(b0 & 0x80), b0 & 0x70, b0 & 0x0F
            masked, length, pos = bool(b1 & 0x80), b1 & 0x7F, 2
            if length == 126:
                if len(buf) < 4:
                    return
                length, pos = struct.unpack("!H", bytes(buf[2:4]))[0], 4
            elif length == 127:
                if len(buf) < 10:
                    return
                length, pos = struct.unpack("!Q", bytes(buf[2:10]))[0], 10
            if rsv or not masked:
                self._fail(1002, "protocol error"); return
            if opcode >= 8 and (not fin or length > 125):
                self._fail(1002, "bad control frame"); return
            if length > self.max_size:
                self._fail(1009, "message too big"); return
            end = pos + 4 + length
            if len(buf) < end:
                return
            mask = bytes(buf[pos:pos + 4])
            payload = unmask(bytes(buf[pos + 4:end]), mask)
            del buf[:end]
            self._on_frame(fin, opcode, payload)
            if self.close_sent and self.transport.is_closing():
                return

    def _on_frame(self, fin: bool, opcode: int, payload: bytes) -> None:
        if opcode in (0, 1, 2):
            if opcode == 0:
                if self._opcode is None:
                    self._fail(1002, "unexpected continuation"); return
            else:
                if self._opcode is not None:
                    self._fail(1002, "new message inside a fragmented one"); return
                self._opcode = opcode
            self._parts.append(payload)
            self._size += len(payload)
            if self._size > self.max_size:
                self._fail(1009, "message too big"); return
            if fin:
                data, kind = b"".join(self._parts), self._opcode
                self._parts, self._opcode, self._size = [], None, 0
                if kind == 1:
                    try:
                        self.queue.put_nowait({"type": "websocket.receive", "text": data.decode("utf-8")})
                    except UnicodeDecodeError:
                        self._fail(1007, "invalid UTF-8")
                else:
                    self.queue.put_nowait({"type": "websocket.receive", "bytes": data})
        elif opcode == 8:                                                  # close
            code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
            reason = payload[2:].decode("utf-8", "replace") if len(payload) > 2 else ""
            if self.close_sent:                                           # the peer answered our close: done
                self.transport.close()
                return
            self.close_sent = True
            self.queue.put_nowait({"type": "websocket.disconnect", "code": code, "reason": reason})
            if not self.transport.is_closing():
                self.transport.write(build_frame(8, payload[:2] if len(payload) >= 2 else b""))
            self.transport.close()
        elif opcode == 9:                                                  # ping -> pong
            if not self.transport.is_closing():
                self.transport.write(build_frame(10, payload))
        elif opcode == 10:                                                 # pong: nothing to do
            pass
        else:
            self._fail(1002, "unknown opcode")

    # ------------------------------------------------------------------------------------------ ASGI
    async def _run_asgi(self) -> None:
        try:
            await self.app(self.scope, self.receive, self.send)
        except _Disconnected:
            pass
        except BaseException:
            self.logger.exception("Exception in ASGI application\n")
            if not self.handshake_complete:
                self._http_reply(500, "Internal Server Error")
        else:
            if not self.handshake_complete:
                self.logger.error("ASGI callable returned without completing the handshake.")
                self._http_reply(500, "Internal Server Error")
        if self.close_timer is None and not self.transport.is_closing():
            self.transport.close()

    async def receive(self):
        return await self.queue.get()

    async def send(self, message: dict) -> None:
        await self.writable.wait()
        if self.disconnected:
            raise _Disconnected()
        kind = message["type"]
        if not self.handshake_complete:
            if kind == "websocket.accept":
                accept = base64.b64encode(hashlib.sha1(self.ws_key + GUID).digest())
                lines = [b"HTTP/1.1 101 Switching Protocols", b"Upgrade: websocket", b"Connection: Upgrade",
                         b"Sec-WebSocket-Accept: " + accept]
                if message.get("subprotocol"):
                    lines.append(b"Sec-WebSocket-Protocol: " + message["subprotocol"].encode())
                for k, v in list(self.default_headers) + list(message.get("headers", [])):
                    lines.append(bytes(k) + b": " + bytes(v))
                if not self.transport.is_closing():
                    self.handshake_complete = True
                    self.transport.write(b"\r\n".join(lines) + b"\r\n\r\n")
            elif kind == "websocket.close":                              # refused before the handshake
                self.queue.put_nowait({"type": "websocket.disconnect", "code": 1006})
                self.handshake_complete = True
                self.close_sent = True
                self._http_reply(403, "Forbidden")
                self.transport.close()
            else:
                raise RuntimeError(f"expected websocket.accept or websocket.close, got {kind}")
            return
        if self.close_sent:
            raise RuntimeError(f"unexpected ASGI message {kind!r} after close")
        if kind == "websocket.send":
            data = message.get("bytes")
            if data is not None:
                frame = build_frame(2, bytes(data))
            else:
                frame = build_frame(1, (message.get("text") or "").encode("utf-8"))
            if not self.transport.is_closing():
                self.transport.write(frame)
        elif kind == "websocket.close":
            self.close_sent = True
            code = int(message.get("code", 1000))
            reason = (message.get("reason") or "").encode("utf-8")[:100]
            self.queue.put_nowait({"type": "websocket.disconnect", "code": code, "reason": reason.decode("utf-8", "ignore")})
            if not self.transport.is_closing():
                self.transport.write(build_frame(8, struct.pack("!H", code) + reason))
                self.close_timer = self.loop.call_later(5.0, self.transport.close)    # the peer has 5 s to echo the close
        else:
            raise RuntimeError(f"unexpected ASGI message {kind!r}")


class _Disconnected(Exception):
    pass
