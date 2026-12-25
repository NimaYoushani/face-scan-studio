"""Self-test of the test-only WebSocket server (tests/e2e/miniws.py), driven by a raw socket client.

    python -m pytest tests/e2e/test_miniws.py -q
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
import sys
import threading
import time

import pytest
import uvicorn

sys.path.insert(0, os.path.dirname(__file__))
from miniws import GUID, MiniWebSocketProtocol          # noqa: E402

MAX = 2 * 1024 * 1024


async def echo_app(scope, receive, send):
    assert scope["type"] == "websocket"
    if scope["path"] == "/refuse":
        await receive()
        await send({"type": "websocket.close", "code": 4403})
        return
    await receive()
    await send({"type": "websocket.accept"})
    while True:
        ev = await receive()
        if ev["type"] == "websocket.disconnect":
            return
        if ev.get("text") is not None:
            if ev["text"] == "close-me":
                await send({"type": "websocket.close", "code": 4001, "reason": "bye"})
            elif ev["text"] == "who":
                q = scope["query_string"].decode()
                await send({"type": "websocket.send", "text": f"{scope['path']}?{q}|{dict(scope['headers']).get(b'host', b'').decode()}"})
            else:
                await send({"type": "websocket.send", "text": ev["text"]})
        else:
            await send({"type": "websocket.send", "bytes": ev["bytes"]})


@pytest.fixture(scope="module")
def server():
    cfg = uvicorn.Config(echo_app, host="127.0.0.1", port=0, ws=MiniWebSocketProtocol, lifespan="off", log_level="warning", ws_max_size=MAX)
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started
    port = srv.servers[0].sockets[0].getsockname()[1]
    yield port
    srv.should_exit = True
    t.join(5)


class Client:
    def __init__(self, port: int, path: str = "/echo", headers: str = ""):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n{headers}\r\n").encode())
        self.head = self._read_head()
        self.accept_ok = base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode() in self.head

    def _read_head(self) -> str:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.s.recv(4096)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        self.rest = rest
        return head.decode()

    def _read(self, n: int) -> bytes:
        while len(self.rest) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise EOFError
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def send(self, opcode: int, payload: bytes = b"", fin: bool = True, mask: bool = True) -> None:
        b0 = (0x80 if fin else 0) | opcode
        n = len(payload)
        m = 0x80 if mask else 0
        head = struct.pack("!BB", b0, m | n) if n < 126 else (struct.pack("!BBH", b0, m | 126, n) if n < 65536 else struct.pack("!BBQ", b0, m | 127, n))
        if mask:
            key = os.urandom(4)
            body = bytes(b ^ key[i % 4] for i, b in enumerate(payload)) if n < 4096 else \
                (int.from_bytes(payload, "big") ^ int.from_bytes((key * (n // 4 + 1))[:n], "big")).to_bytes(n, "big")
            self.s.sendall(head + key + body)
        else:
            self.s.sendall(head + payload)

    def recv(self) -> tuple[int, bytes]:
        b0, b1 = self._read(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read(8))[0]
        assert not (b1 & 0x80), "server frames must not be masked"
        return b0 & 0x0F, self._read(n)

    def close(self) -> None:
        self.s.close()


def test_handshake_and_text_echo(server):
    c = Client(server, "/echo?a=1&b=%C3%A9")
    assert c.head.startswith("HTTP/1.1 101") and c.accept_ok
    c.send(1, "سلام".encode())
    assert c.recv() == (1, "سلام".encode())
    c.send(1, b"who")
    op, data = c.recv()
    assert data.decode() == f"/echo?a=1&b=%C3%A9|127.0.0.1:{server}"
    c.close()


def test_binary_megabyte_is_echoed_exactly(server):
    c = Client(server)
    payload = os.urandom(1024 * 1024)
    c.send(2, payload)
    op, data = c.recv()
    assert op == 2 and data == payload
    c.close()


def test_fragmented_message_is_reassembled(server):
    c = Client(server)
    c.send(1, b"hel", fin=False)
    c.send(9, b"mid")                                   # a ping may be interleaved between fragments
    assert c.recv() == (10, b"mid")
    c.send(0, b"lo ", fin=False)
    c.send(0, b"world", fin=True)
    assert c.recv() == (1, b"hello world")
    c.close()


def test_ping_gets_pong(server):
    c = Client(server)
    c.send(9, b"abc")
    assert c.recv() == (10, b"abc")
    c.close()


def test_server_initiated_close_carries_code_and_reason(server):
    c = Client(server)
    c.send(1, b"close-me")
    op, data = c.recv()
    assert op == 8 and struct.unpack("!H", data[:2])[0] == 4001 and data[2:] == b"bye"
    c.send(8, struct.pack("!H", 4001))                  # echo the close frame
    c.close()


def test_client_close_is_acknowledged(server):
    c = Client(server)
    c.send(8, struct.pack("!H", 1000) + b"done")
    op, data = c.recv()
    assert op == 8 and struct.unpack("!H", data[:2])[0] == 1000
    c.close()


def test_refused_before_accept_is_http_403(server):
    c = Client(server, "/refuse")
    assert c.head.startswith("HTTP/1.1 403")
    c.close()


def test_oversized_message_is_closed_with_1009(server):
    c = Client(server)
    c.send(2, b"x" * (MAX + 1))
    op, data = c.recv()
    assert op == 8 and struct.unpack("!H", data[:2])[0] == 1009
    c.close()


def test_unmasked_client_frame_is_a_protocol_error(server):
    c = Client(server)
    c.send(1, b"hi", mask=False)
    op, data = c.recv()
    assert op == 8 and struct.unpack("!H", data[:2])[0] == 1002
    c.close()


def test_invalid_utf8_text_is_closed_with_1007(server):
    c = Client(server)
    c.send(1, b"\xff\xfe\xfd")
    op, data = c.recv()
    assert op == 8 and struct.unpack("!H", data[:2])[0] == 1007
    c.close()
