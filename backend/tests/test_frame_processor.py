"""Frame queue + inference thread: the queue never grows, newest replaces older, timestamps strictly increase."""
from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from app.config import Settings
from app.engine.face_landmarker import InferenceError, SyntheticProvider
from app.engine.scan_controller import GuidedScanController
from app.services.frame_processor import FrameProcessor, LatestFrameSlot, Metrics, QueuedFrame
from tests.support.frames import decoded, jpeg_bytes

W, H = 360, 640


@pytest.fixture(scope="module")
def jpeg() -> bytes:
    return jpeg_bytes(W, H)


class SlowProvider(SyntheticProvider):
    """Synthetic provider that takes `delay` seconds per frame and records the timestamps it was given."""

    def __init__(self, delay: float = 0.02, **kw):
        super().__init__(**kw)
        self.delay, self.timestamps = delay, []

    def detect(self, frame_bgr, timestamp_ms):
        self.timestamps.append(timestamp_ms)
        time.sleep(self.delay)
        return super().detect(frame_bgr, timestamp_ms)


class FailingProvider(SyntheticProvider):
    def detect(self, frame_bgr, timestamp_ms):
        raise InferenceError("boom")


def make(provider, **kw):
    s = Settings()
    ctrl = GuidedScanController(s.guided)
    got, fatal = [], []
    proc = FrameProcessor(s, provider, ctrl, scan_id="11111111-1111-4111-8111-111111111111", store_frames=kw.pop("store_frames", False),
                          on_processed=got.append, on_fatal=fatal.append, **kw)
    return proc, got, fatal


def wait_for(cond, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ------------------------------------------------------------------------------------------------ the slot itself
def _qf(i):
    return QueuedFrame(decoded(i, b"", 1, 1), i, "t", 0.0)


def test_slot_holds_one_and_newest_wins():
    slot = LatestFrameSlot()
    assert slot.put(_qf(1)) is None
    old = slot.put(_qf(2))
    assert old is not None and old.frame_id == 1, "the older waiting frame is returned (dropped)"
    assert slot.waiting == 1
    assert slot.get(0.01).frame_id == 2
    assert slot.get(0.01) is None and slot.waiting == 0


def test_slot_wakes_a_waiting_consumer():
    slot, got = LatestFrameSlot(), []
    t = threading.Thread(target=lambda: got.append(slot.get(2.0)))
    t.start()
    time.sleep(0.05)
    slot.put(_qf(7))
    t.join(2)
    assert got and got[0].frame_id == 7


def test_closed_slot_refuses_new_items():
    slot = LatestFrameSlot()
    slot.put(_qf(1))
    leftover = slot.close()
    assert leftover.frame_id == 1
    assert slot.put(_qf(2)).frame_id == 2, "after close nothing is queued"
    assert slot.get(0.01) is None


# ------------------------------------------------------------------------------------------------ back-pressure
def test_slow_inference_never_accumulates_the_queue(jpeg):
    prov = SlowProvider(delay=0.03)
    proc, got, _ = make(prov)
    proc.start()
    try:
        results = [proc.submit(decoded(i, jpeg, W, H)) for i in range(60)]     # ~instant burst, inference is 30 ms/frame
        assert wait_for(lambda: proc.slot.waiting == 0 and len(got) >= 1)
    finally:
        assert proc.stop(5)
    m = proc.metrics
    assert m.max_waiting_observed <= 1, "at most ONE frame may ever wait for inference (spec §26.5)"
    assert m.received == 60
    assert m.dropped >= 30, "most of a burst has to be dropped, not queued"
    assert m.processed + m.dropped + m.rejected == m.received, "every received frame is accounted for"
    assert any(r.replaced for r in results)
    ids = [p.frame_id for p in got]
    assert ids == sorted(ids) and len(set(ids)) == len(ids), "processed frames come in increasing id order, newest wins"
    assert ids[-1] == 60, "the newest frame of the burst is the one that gets processed"


def test_timestamps_strictly_increase_even_when_the_clock_stalls(jpeg):
    prov = SlowProvider(delay=0.0)
    s = Settings()
    ctrl = GuidedScanController(s.guided)
    got = []
    proc = FrameProcessor(s, prov, ctrl, scan_id="22222222-2222-4222-8222-222222222222", store_frames=False,
                          on_processed=got.append, clock=lambda: 5.0)          # frozen clock -> identical receive times
    proc.start()
    try:
        for i in range(5):
            proc.submit(decoded(i, jpeg, W, H))
            assert wait_for(lambda n=i + 1: len(got) >= n)
    finally:
        proc.stop(5)
    ts = prov.timestamps
    assert len(ts) == 5 and all(b > a for a, b in zip(ts, ts[1:])), ts


def test_frame_ids_and_received_at_are_assigned_by_the_server(jpeg):
    proc, got, _ = make(SlowProvider(delay=0.0))
    proc.start()
    try:
        r1 = proc.submit(decoded(900, jpeg, W, H))        # the phone's seq is irrelevant for the server's ids
        assert wait_for(lambda: len(got) == 1)
        r2 = proc.submit(decoded(5, jpeg, W, H))
        assert wait_for(lambda: len(got) == 2)
    finally:
        proc.stop(5)
    assert (r1.frame_id, r2.frame_id) == (1, 2)
    assert got[0].seq == 900 and got[0].received_at.endswith("Z") and got[0].frame_id == 1


# ------------------------------------------------------------------------------------------------ bad input / failures
def test_undecodable_jpeg_is_rejected_not_fatal(jpeg):
    proc, got, fatal = make(SlowProvider(delay=0.0))
    proc.start()
    try:
        broken = jpeg[:200] + b"\x00" * 400 + b"\xff\xd9"
        proc.submit(decoded(1, broken, W, H))
        assert wait_for(lambda: len(got) == 1)
        proc.submit(decoded(2, jpeg, W, H))
        assert wait_for(lambda: len(got) == 2)
    finally:
        proc.stop(5)
    assert got[0].error and got[0].error["code"] in ("bad_jpeg", "bad_dimensions")
    assert got[1].error is None and got[1].outcome is not None
    assert proc.metrics.rejected == 1 and not fatal


def test_dimension_mismatch_is_rejected(jpeg):
    proc, got, _ = make(SlowProvider(delay=0.0))
    proc.start()
    try:
        proc.submit(decoded(1, jpeg, W + 10, H))
        assert wait_for(lambda: len(got) == 1)
    finally:
        proc.stop(5)
    assert got[0].error["code"] == "bad_dimensions"


def test_repeated_inference_failure_becomes_fatal(jpeg):
    proc, got, fatal = make(FailingProvider())
    proc.start()
    try:
        for i in range(40):
            proc.submit(decoded(i, jpeg, W, H))
            time.sleep(0.003)
            if fatal:
                break
        assert wait_for(lambda: bool(fatal), 5.0)
    finally:
        proc.stop(5)
    assert all(p.error["code"] == "inference_failed" for p in got)
    assert "in a row" in fatal[0]


# ------------------------------------------------------------------------------------------------ consent / preview
def test_frames_are_only_kept_with_the_store_frames_consent(jpeg):
    outcomes = {}
    for flag in (False, True):
        prov = SyntheticProvider(pose_fn=lambda t: (0.0, 0.0, 0.0), noise_px=0.0)
        proc, got, _ = make(prov, store_frames=flag)
        proc.start()
        try:
            for i in range(30):
                proc.submit(decoded(i, jpeg, W, H))
                assert wait_for(lambda n=i + 1: len(got) >= n)
        finally:
            proc.stop(5)
        cands = [c for stage in proc.controller.selected().values() for c in stage]
        outcomes[flag] = cands
    assert outcomes[False], "the synthetic head looks frontal, so the front stage must have candidates"
    assert all(c.jpeg is None for c in outcomes[False])
    assert all(c.jpeg == jpeg for c in outcomes[True])


def test_thumbnail_only_when_a_dashboard_wants_it(jpeg):
    proc, got, _ = make(SlowProvider(delay=0.0))
    proc.start()
    try:
        proc.submit(decoded(1, jpeg, W, H))
        assert wait_for(lambda: len(got) == 1)
        assert got[0].thumbnail is None
        proc.want_preview = True
        proc.submit(decoded(2, jpeg, W, H))
        assert wait_for(lambda: len(got) == 2)
    finally:
        proc.stop(5)
    assert got[1].thumbnail and got[1].thumbnail[:3] == b"\xff\xd8\xff"


def test_commands_are_applied_on_the_inference_thread(jpeg):
    s = Settings()
    ctrl = GuidedScanController(s.guided)
    calls = []
    proc = FrameProcessor(s, SlowProvider(delay=0.0, pose_fn=lambda t: (0.0, 0.0, 0.0)), ctrl, scan_id="33333333-3333-4333-8333-333333333333",
                          store_frames=False, on_processed=lambda p: None, on_guidance=calls.append)
    proc.start()
    try:
        # drive to an optional stage (look_up): required stages cannot be skipped
        proc.post_command("restart_stage")                      # prepare phase: nothing to restart -> no guidance push
        time.sleep(0.5)
        assert calls == []
        with pytest.raises(ValueError):
            proc.post_command("rm -rf")
    finally:
        proc.stop(5)


# ------------------------------------------------------------------------------------------------ metrics
def test_metrics_counters_shape_matches_the_finalizer():
    m = Metrics(clock=lambda: 10.0)
    m.on_received(1000)
    m.on_processed(latency_ms=40, inference_ms=25, face=True, quality_status="acceptable", warnings=["motion"])
    c = m.counters()
    for k in ("frames_received", "frames_processed", "frames_dropped", "frames_rejected_protocol", "frames_face_detected",
              "frames_eligible", "quality_status_histogram", "warning_histogram", "rates"):
        assert k in c
    snap = m.snapshot()
    assert snap["queue"]["max_waiting_allowed"] == 1
    assert snap["totals"]["frames_received"] == 1 and snap["latency_ms"]["p50"] == 40
    import json
    json.dumps(snap, allow_nan=False)
    json.dumps(c, allow_nan=False)
