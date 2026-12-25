"""Mobile -> PC binary frame envelope (spec §26.3: "versioned binary envelope", no Base64).

    offset  size  field
    0       2     magic            b"FS"
    2       1     envelope version 1
    3       1     kind             1 = JPEG video frame
    4       4     uint32 LE        header_len (bytes of the JSON header, <= MAX_HEADER_BYTES)
    8       hl    UTF-8 JSON       {"seq":int, "t_ms":number, "w":int, "h":int, "mirrored":false, "orient":0}
    8+hl    rest  JPEG bytes       must start FF D8 FF and end FF D9

* `seq` is the client's own counter (used for acks / one-in-flight flow control only).
* `t_ms` is the client clock: informational ONLY - the server stamps `received_at` itself (spec §26.3).
* Frames are never mirrored: `mirrored: true` is rejected because left/right semantics would silently flip.

The TypeScript encoder (frontend/src/services/cameraSocket.ts) implements the same layout; a cross-language
golden vector (tests/golden/frame_envelope_v1.bin) is checked on both sides.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from typing import Any

MAGIC = b"FS"
ENVELOPE_VERSION = 1
KIND_JPEG_FRAME = 1
FIXED_HEADER = struct.Struct("<2sBBI")           # magic, version, kind, header_len
MAX_HEADER_BYTES = 2048
MAX_PIXELS = 16_000_000

_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
_NO_LEN = {0x01, 0xD8, 0xD9} | set(range(0xD0, 0xD8))


class EnvelopeError(ValueError):
    """Predictable, client-visible protocol error (`code` is sent back in the error message)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class DecodedFrame:
    seq: int
    t_ms: float | None
    width: int
    height: int
    jpeg: bytes
    meta: dict[str, Any] = field(default_factory=dict)


def jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """(width, height) from the first SOF marker, without decoding pixels."""
    if len(data) < 4 or data[:3] != b"\xff\xd8\xff":
        raise EnvelopeError("bad_jpeg", "payload is not a JPEG (missing SOI marker)")
    i, n = 2, len(data)
    while i + 3 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:       # fill bytes
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in _NO_LEN:
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", data[i:i + 2])[0]
        if marker in _SOF:
            if i + 7 > n:
                break
            height, width = struct.unpack(">HH", data[i + 3:i + 7])
            if width == 0 or height == 0:
                raise EnvelopeError("bad_jpeg", "JPEG reports zero width/height")
            return width, height
        if marker == 0xDA:                      # start of scan without a SOF
            break
        i += seg_len
    raise EnvelopeError("bad_jpeg", "JPEG has no readable frame header")


def encode_frame(jpeg: bytes, *, seq: int, t_ms: float | None, width: int, height: int,
                 mirrored: bool = False, orientation: int = 0) -> bytes:
    header = json.dumps({"seq": seq, "t_ms": t_ms, "w": width, "h": height, "mirrored": mirrored,
                         "orient": orientation}, separators=(",", ":")).encode("utf-8")
    return FIXED_HEADER.pack(MAGIC, ENVELOPE_VERSION, KIND_JPEG_FRAME, len(header)) + header + jpeg


def decode_frame(data: bytes, *, max_bytes: int, min_dim: int = 1, max_dim: int = 8192) -> DecodedFrame:
    if len(data) > max_bytes:
        raise EnvelopeError("frame_too_large", f"frame is {len(data)} bytes; the limit is {max_bytes}")
    if len(data) < FIXED_HEADER.size + 2:
        raise EnvelopeError("bad_envelope", "message is too short to be a frame envelope")
    magic, version, kind, header_len = FIXED_HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise EnvelopeError("bad_envelope", "bad magic bytes (expected 'FS')")
    if version != ENVELOPE_VERSION:
        raise EnvelopeError("unsupported_version", f"envelope version {version} is not supported")
    if kind != KIND_JPEG_FRAME:
        raise EnvelopeError("bad_envelope", f"unsupported frame kind {kind}")
    if header_len == 0 or header_len > MAX_HEADER_BYTES or FIXED_HEADER.size + header_len >= len(data):
        raise EnvelopeError("bad_header", "invalid header length")
    try:
        meta = json.loads(data[FIXED_HEADER.size:FIXED_HEADER.size + header_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EnvelopeError("bad_header", "frame header is not valid UTF-8 JSON") from exc
    if not isinstance(meta, dict):
        raise EnvelopeError("bad_header", "frame header must be a JSON object")
    seq = meta.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise EnvelopeError("bad_header", "header.seq must be a non-negative integer")
    t_ms = meta.get("t_ms")
    if t_ms is not None and (not isinstance(t_ms, (int, float)) or isinstance(t_ms, bool)):
        raise EnvelopeError("bad_header", "header.t_ms must be a number")
    if meta.get("mirrored") not in (None, False):
        raise EnvelopeError("mirrored_frame", "frames must be sent un-mirrored (mirroring is a display-only choice)")

    jpeg = data[FIXED_HEADER.size + header_len:]
    if not jpeg.rstrip(b"\x00").endswith(b"\xff\xd9"):
        raise EnvelopeError("bad_jpeg", "JPEG is truncated (missing EOI marker)")
    width, height = jpeg_dimensions(jpeg)
    if min(width, height) < min_dim or max(width, height) > max_dim or width * height > MAX_PIXELS:
        raise EnvelopeError("bad_dimensions", f"frame size {width}x{height} is outside the accepted range")
    for key, actual in (("w", width), ("h", height)):
        declared = meta.get(key)
        if declared is not None and declared != actual:
            raise EnvelopeError("bad_dimensions",
                                f"header.{key}={declared} does not match the JPEG ({actual})")
    return DecodedFrame(seq=seq, t_ms=None if t_ms is None else float(t_ms), width=width, height=height,
                        jpeg=jpeg, meta=meta)
