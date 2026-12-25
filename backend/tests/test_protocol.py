from __future__ import annotations

import json
import struct
from pathlib import Path

import cv2
import numpy as np
import pytest

from app import protocol as P
from app.utils.ratelimit import SlidingWindowLimiter

GOLDEN = Path(__file__).resolve().parents[2] / "tests" / "golden"


def make_jpeg(w=320, h=240, quality=75) -> bytes:
    img = np.zeros((h, w, 3), np.uint8)
    img[:, :, 1] = np.linspace(0, 255, w, dtype=np.uint8)[None, :]
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return buf.tobytes()


def test_roundtrip_and_dimensions():
    jpeg = make_jpeg(320, 240)
    data = P.encode_frame(jpeg, seq=7, t_ms=1234.5, width=320, height=240)
    f = P.decode_frame(data, max_bytes=1 << 20)
    assert (f.seq, f.t_ms, f.width, f.height) == (7, 1234.5, 320, 240)
    assert f.jpeg == jpeg
    assert P.jpeg_dimensions(jpeg) == (320, 240)


@pytest.mark.parametrize("w,h", [(160, 90), (1280, 720), (721, 1283)])
def test_jpeg_dimensions_parser_matches_opencv(w, h):
    jpeg = make_jpeg(w, h)
    assert P.jpeg_dimensions(jpeg) == (w, h)
    assert cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).shape[:2] == (h, w)


def test_golden_vector_is_stable():
    """The TypeScript side builds the same bytes (see frontend tests); this pins the wire format."""
    golden = (GOLDEN / "frame_envelope_v1.bin").read_bytes()
    meta = json.loads((GOLDEN / "frame_envelope_v1.json").read_text())
    f = P.decode_frame(golden, max_bytes=1 << 20)
    assert f.seq == meta["seq"] and (f.width, f.height) == (meta["w"], meta["h"])
    rebuilt = P.encode_frame(f.jpeg, seq=meta["seq"], t_ms=meta["t_ms"], width=meta["w"], height=meta["h"])
    assert rebuilt == golden


@pytest.mark.parametrize("mutate,code", [
    (lambda d: d[:5], "bad_envelope"),
    (lambda d: b"XX" + d[2:], "bad_envelope"),
    (lambda d: d[:2] + bytes([9]) + d[3:], "unsupported_version"),
    (lambda d: d[:3] + bytes([2]) + d[4:], "bad_envelope"),
    (lambda d: d[:4] + struct.pack("<I", 0) + d[8:], "bad_header"),
    (lambda d: d[:4] + struct.pack("<I", 99999) + d[8:], "bad_header"),
    (lambda d: d[:-2], "bad_jpeg"),
])
def test_malformed_envelopes_are_rejected_with_codes(mutate, code):
    data = P.encode_frame(make_jpeg(), seq=1, t_ms=0, width=320, height=240)
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(mutate(data), max_bytes=1 << 20)
    assert e.value.code == code


def test_size_limit_mirror_and_mismatch_rules():
    jpeg = make_jpeg()
    big = P.encode_frame(jpeg, seq=1, t_ms=0, width=320, height=240)
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(big, max_bytes=len(big) - 1)
    assert e.value.code == "frame_too_large"
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(P.encode_frame(jpeg, seq=1, t_ms=0, width=320, height=240, mirrored=True), max_bytes=1 << 20)
    assert e.value.code == "mirrored_frame"
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(P.encode_frame(jpeg, seq=1, t_ms=0, width=640, height=240), max_bytes=1 << 20)
    assert e.value.code == "bad_dimensions"
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(P.encode_frame(make_jpeg(40, 30), seq=1, t_ms=0, width=40, height=30),
                       max_bytes=1 << 20, min_dim=160)
    assert e.value.code == "bad_dimensions"


def test_non_jpeg_payload_and_bad_header_json():
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(P.encode_frame(b"\x89PNG\r\n\x1a\n" + b"x" * 40 + b"\xff\xd9", seq=1, t_ms=0, width=1, height=1),
                       max_bytes=1 << 20)
    assert e.value.code == "bad_jpeg"
    hdr = b"not json"
    data = P.FIXED_HEADER.pack(P.MAGIC, 1, 1, len(hdr)) + hdr + make_jpeg()
    with pytest.raises(P.EnvelopeError) as e:
        P.decode_frame(data, max_bytes=1 << 20)
    assert e.value.code == "bad_header"
    bad_seq = P.FIXED_HEADER.pack(P.MAGIC, 1, 1, 10) + b'{"seq":"a"}'[:10] + make_jpeg()
    with pytest.raises(P.EnvelopeError):
        P.decode_frame(bad_seq, max_bytes=1 << 20)


def test_rate_limiter_blocks_and_recovers():
    now = [0.0]
    lim = SlidingWindowLimiter(3, 10.0, clock=lambda: now[0])
    assert not lim.blocked("ip")
    for _ in range(3):
        lim.fail("ip")
    assert lim.blocked("ip") and not lim.blocked("other")
    assert 0 < lim.retry_after("ip") <= 10
    now[0] = 11.0
    assert not lim.blocked("ip")
    lim.fail("ip"); lim.reset("ip")
    assert not lim.blocked("ip")
