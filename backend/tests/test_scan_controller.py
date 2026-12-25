from __future__ import annotations

import numpy as np
import pytest

from app.config import GuidedScanConfig, StageTarget
from app.engine.pose_estimator import PoseEstimate
from app.engine.quality_analyzer import FrameQuality, QualityWarning
from app.engine.scan_controller import FrameObservation, GuidedScanController

PTS = np.zeros((478, 3))


def obs(i, yaw=0.0, pitch=0.0, roll=0.0, *, detected=True, status="acceptable", codes=(), t=0.0, sharp=0.8):
    q = FrameQuality(status, [QualityWarning(c, "blocking", c) for c in codes], {},
                     {"sharpness": sharp, "exposure": 0.9, "temporal_stability": 0.9})
    pose = PoseEstimate(yaw, pitch, roll, 0.0) if detected else None
    return FrameObservation(i, detected, pose, q, PTS if detected else None, (720, 1280), now=t)


class Driver:
    def __init__(self, cfg=None):
        self.c = GuidedScanController(cfg or GuidedScanConfig())
        self.i, self.t = 0, 0.0

    def feed(self, n, **kw):
        g = None
        for _ in range(n):
            self.i += 1; self.t += 0.1
            g = self.c.update(obs(self.i, t=self.t, **kw))
        return g


def test_full_happy_path_completes_every_stage_in_order():
    d = Driver()
    assert d.c.phase == "prepare"
    d.feed(6); assert d.c.phase == "front"
    d.feed(12); assert d.c.phase == "turn_left"
    d.feed(6, yaw=35); assert d.c.phase == "turn_right"
    d.feed(6, yaw=-35); assert d.c.phase == "look_up"
    d.feed(6, pitch=17); assert d.c.phase == "look_down"
    d.feed(6, pitch=-17); assert d.c.phase == "final_check"
    assert d.c.required_done
    g = d.feed(8); assert g.finished and g.phase == "done" and g.ready_to_finish
    assert [s["status"] for s in g.stages] == ["done"] * 6
    sel = d.c.selected()
    assert set(sel) == {"front", "turn_left", "turn_right", "look_up", "look_down", "final_check"}
    assert all(1 <= len(v) <= 3 for v in sel.values())


def test_hold_counter_resets_on_unacceptable_frames_and_reports_hints():
    d = Driver(); d.feed(6)
    d.feed(5); assert d.c.guidance().hold == {"current": 5, "required": 12}
    g = d.feed(1, detected=False); assert g.hint["code"] == "no_face" and g.hold["current"] == 0
    g = d.feed(3); assert g.hold["current"] == 3
    g = d.feed(1, status="rejected", codes=("motion",)); assert g.hint["code"] == "hold_still" and g.hold["current"] == 0
    g = d.feed(1, status="rejected", codes=("blurry",)); assert g.hint["code"] == "quality:blurry"
    g = d.feed(1, yaw=20); assert g.hint["code"] == "face_forward" and not g.acceptable
    g = d.feed(1, pitch=15); assert g.hint["code"] == "lower_chin"
    g = d.feed(1, roll=15); assert g.hint["code"] == "level_head"


@pytest.mark.parametrize("stage,yaw,pitch,expected", [
    ("turn_left", 10, 0, "turn_more"), ("turn_left", 70, 0, "turn_less"),
    ("turn_right", -10, 0, "turn_more"), ("turn_right", -70, 0, "turn_less"),
    ("look_up", 0, 2, "look_up_more"), ("look_up", 0, 40, "look_up_less"),
    ("look_down", 0, -2, "look_down_more"), ("look_down", 0, -40, "look_down_less"),
])
def test_direction_hints_use_the_users_own_left_and_right(stage, yaw, pitch, expected):
    d = Driver(); d.feed(6)
    d.c.index = [s.target.key for s in d.c.stages].index(stage); d.c.stages[d.c.index].status = "active"
    g = d.feed(1, yaw=yaw, pitch=pitch)
    assert g.hint["code"] == expected and g.instruction["code"] == stage
    assert g.instruction["arrow"] == {"turn_left": "left", "turn_right": "right", "look_up": "up", "look_down": "down"}[stage]


def test_required_stage_cannot_be_skipped_optional_can():
    d = Driver(); d.feed(6)
    assert not d.c.skip_current()
    d.feed(12); d.feed(6, yaw=35); d.feed(6, yaw=-35)
    assert d.c.phase == "look_up" and d.c.skip_current(d.t)
    assert d.c.phase == "look_down" and d.c.stages[3].status == "skipped"
    assert d.c.stages[3].skip_reason == "user_skipped"
    assert d.c.required_done


def test_optional_stage_times_out_and_required_stage_only_warns():
    cfg = GuidedScanConfig(stage_timeout_s=5.0)
    d = Driver(cfg); d.feed(6)
    g = d.feed(60, yaw=30)                      # required 'front' never satisfied: only a hint after the timeout
    assert d.c.phase == "front" and g.hint["code"] in ("face_forward", "stage_slow")
    d2 = Driver(cfg); d2.feed(6); d2.feed(12); d2.feed(6, yaw=35); d2.feed(6, yaw=-35)
    assert d2.c.phase == "look_up"
    d2.feed(60, pitch=0)
    assert d2.c.stages[3].skip_reason == "timeout" and d2.c.phase in ("look_down", "final_check")


def test_best_frames_are_kept_by_documented_score():
    d = Driver(); d.feed(6)
    for k, yaw in enumerate((6, 0, 3, -2, 7, 1, 5, 0.5, -4, 2, 6, 3)):
        d.i += 1; d.t += 0.1
        d.c.update(obs(d.i, yaw=yaw, t=d.t, sharp=0.5 + 0.04 * k))
    sel = d.c.selected()["front"]
    assert len(sel) == 3 and sel == sorted(sel, key=lambda c: -c.score)
    assert d.c.stage_report()[0]["selected_frame_ids"] == [c.frame_id for c in sel]


def test_restart_stage_clears_candidates():
    d = Driver(); d.feed(6); d.feed(5)
    assert d.c.selected()["front"] and d.c.restart_stage(d.t)
    assert "front" not in d.c.selected() and d.c.guidance().hold["current"] == 0


def test_prepare_requires_roughly_frontal_acceptable_frames():
    d = Driver()
    d.feed(10, yaw=45); assert d.c.phase == "prepare"
    d.feed(10, status="rejected", codes=("blurry",)); assert d.c.phase == "prepare"
    d.feed(6); assert d.c.phase == "front"


def test_custom_stage_config_is_respected():
    cfg = GuidedScanConfig(stages=(StageTarget("front", (-8, 8), (-10, 10), 8, True, 2),), prepare_frames=1)
    d = Driver(cfg); d.feed(1); assert d.c.phase == "front"
    g = d.feed(2); assert g.finished and g.ready_to_finish
