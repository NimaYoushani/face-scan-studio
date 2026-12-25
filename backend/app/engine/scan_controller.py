"""Guided-scan state machine (spec §6.3 / §7): prepare -> front -> turn_left -> turn_right -> look_up ->
look_down -> final_check -> done.

* Pure logic, deterministic, no I/O: fed one `FrameObservation` per processed frame.
* "left"/"right" are the USER'S OWN sides (yaw > 0 = head turned toward the subject's left).
* A stage is completed after `hold_frames` consecutive acceptable frames; the best `top_k` frames of the stage
  (documented score below) are kept as candidates for multi-view fusion.
* Optional stages can be skipped (by the user, or automatically after `stage_timeout_s`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..config import GuidedScanConfig, StageTarget
from ..utils.common import clamp
from .pose_estimator import PoseEstimate
from .quality_analyzer import FrameQuality

INSTRUCTION_FA = {
    "prepare": "صورت را در قاب قرار دهید",
    "front": "مستقیم به دوربین نگاه کنید",
    "turn_left": "سر را آرام به سمت چپ خودتان بچرخانید",
    "turn_right": "سر را آرام به سمت راست خودتان بچرخانید",
    "look_up": "کمی سر را بالا ببرید",
    "look_down": "کمی سر را پایین بیاورید",
    "final_check": "دوباره رو به دوربین بنشینید و ثابت بمانید",
    "done": "اسکن کامل شد",
}
HINT_FA = {
    "no_face": "چهره‌ای دیده نمی‌شود",
    "turn_more": "کمی بیشتر بچرخید",
    "turn_less": "کمی کمتر بچرخید",
    "face_forward": "رو به دوربین بنشینید",
    "look_up_more": "کمی بیشتر سر را بالا ببرید",
    "look_up_less": "کمی کمتر سر را بالا ببرید",
    "look_down_more": "کمی بیشتر سر را پایین بیاورید",
    "look_down_less": "کمی کمتر سر را پایین بیاورید",
    "raise_chin": "چانه را کمی بالا بیاورید",
    "lower_chin": "چانه را کمی پایین بیاورید",
    "level_head": "سر را صاف نگه دارید",
    "hold_still": "ثابت بمانید",
    "stage_slow": "اگر مشکلی هست، مرحله را دوباره شروع کنید",
}
ARROW = {"turn_left": "left", "turn_right": "right", "look_up": "up", "look_down": "down"}
TURN_STAGES = {"turn_left", "turn_right"}


@dataclass
class FrameObservation:
    frame_id: int
    face_detected: bool
    pose: Optional[PoseEstimate]
    quality: FrameQuality
    points: Optional[np.ndarray] = None
    image_size: tuple[int, int] = (0, 0)
    presence: Optional[np.ndarray] = None
    jpeg: Optional[bytes] = None             # only kept when the scan has the separate store_frames consent
    received_at: Optional[str] = None
    now: float = 0.0                         # monotonic seconds


@dataclass
class Candidate:
    stage: str
    frame_id: int
    score: float
    points: np.ndarray
    image_size: tuple[int, int]
    pose: PoseEstimate
    quality: FrameQuality
    presence: Optional[np.ndarray] = None
    jpeg: Optional[bytes] = None
    received_at: Optional[str] = None


@dataclass
class StageRuntime:
    target: StageTarget
    status: str = "pending"                  # pending | active | done | skipped
    hold: int = 0
    frames_considered: int = 0
    frames_accepted: int = 0
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    skip_reason: Optional[str] = None
    candidates: list[Candidate] = field(default_factory=list)


@dataclass
class Guidance:
    phase: str
    stage_index: int
    stage_count: int
    instruction: dict
    hint: Optional[dict]
    hold: dict
    acceptable: bool
    stages: list[dict]
    ready_to_finish: bool
    finished: bool

    def as_dict(self) -> dict:
        return {"phase": self.phase, "stage_index": self.stage_index, "stage_count": self.stage_count,
                "instruction": self.instruction, "hint": self.hint, "hold": self.hold,
                "acceptable": self.acceptable, "stages": self.stages,
                "ready_to_finish": self.ready_to_finish, "finished": self.finished}


class GuidedScanController:
    def __init__(self, cfg: GuidedScanConfig, *, now: float = 0.0, top_k: int = 3):
        self.cfg, self.top_k = cfg, top_k
        self.stages = [StageRuntime(t) for t in cfg.stages]
        self.index = -1                       # -1 = prepare
        self.finished = False
        self._prepare_hold = 0
        self.t0 = now
        self._last_hint: Optional[dict] = None

    # ------------------------------------------------------------------ queries
    @property
    def phase(self) -> str:
        if self.finished:
            return "done"
        return "prepare" if self.index < 0 else self.stages[self.index].target.key

    @property
    def required_done(self) -> bool:
        return all(s.status == "done" for s in self.stages if s.target.required)

    def selected(self) -> dict[str, list[Candidate]]:
        return {s.target.key: list(s.candidates) for s in self.stages if s.candidates}

    # ------------------------------------------------------------------ scoring / acceptance
    @staticmethod
    def _targets(t: StageTarget) -> tuple[float, float]:
        ty = t.target_hint_deg if t.key in TURN_STAGES and t.target_hint_deg is not None else sum(t.yaw) / 2.0
        tp = t.target_hint_deg if t.key in ("look_up", "look_down") and t.target_hint_deg is not None else sum(t.pitch) / 2.0
        return ty, tp

    def score(self, t: StageTarget, pose: PoseEstimate, quality: FrameQuality) -> float:
        """0.4*pose_closeness + 0.3*sharpness + 0.2*exposure + 0.1*temporal_stability (missing dims dropped)."""
        ty, tp = self._targets(t)
        half_y = max((t.yaw[1] - t.yaw[0]) / 2.0, 1e-6)
        half_p = max((t.pitch[1] - t.pitch[0]) / 2.0, 1e-6)
        pose_term = 1.0 - clamp(max(abs(pose.yaw - ty) / half_y, abs(pose.pitch - tp) / half_p))
        parts = [(0.4, pose_term), (0.3, quality.dims.get("sharpness")), (0.2, quality.dims.get("exposure")),
                 (0.1, quality.dims.get("temporal_stability"))]
        parts = [(w, v) for w, v in parts if v is not None]
        return float(sum(w * v for w, v in parts) / sum(w for w, _ in parts))

    def _check(self, t: StageTarget, obs: FrameObservation) -> tuple[bool, Optional[str]]:
        if not obs.face_detected or obs.pose is None:
            return False, "no_face"
        q = obs.quality
        if not q.eligible:
            if q.has("motion"):
                return False, "hold_still"
            blocking = next((w.code for w in q.warnings if w.severity == "blocking"), None)
            return False, f"quality:{blocking}" if blocking else None
        p = obs.pose
        lo_y, hi_y = t.yaw
        lo_p, hi_p = t.pitch
        if p.yaw < lo_y or p.yaw > hi_y:
            if t.key in TURN_STAGES:
                toward_positive = t.key == "turn_left"
                short = (p.yaw < lo_y) if toward_positive else (p.yaw > hi_y)
                return False, "turn_more" if short else "turn_less"
            return False, "face_forward"
        if p.pitch < lo_p or p.pitch > hi_p:
            if t.key == "look_up":
                return False, "look_up_more" if p.pitch < lo_p else "look_up_less"
            if t.key == "look_down":
                return False, "look_down_more" if p.pitch > hi_p else "look_down_less"
            return False, "lower_chin" if p.pitch > hi_p else "raise_chin"
        if abs(p.roll) > t.roll_max:
            return False, "level_head"
        return True, None

    # ------------------------------------------------------------------ main entry
    def update(self, obs: FrameObservation) -> Guidance:
        hint_code: Optional[str] = None
        acceptable = False
        if not self.finished:
            if self.index < 0:
                acceptable, hint_code = self._update_prepare(obs)
            else:
                acceptable, hint_code = self._update_stage(obs)
        self._last_hint = self._hint(hint_code)
        return self.guidance(acceptable)

    def _update_prepare(self, obs: FrameObservation) -> tuple[bool, Optional[str]]:
        lim = self.cfg.prepare_max_abs_deg
        ok = (obs.face_detected and obs.pose is not None and obs.quality.eligible
              and abs(obs.pose.yaw) <= lim and abs(obs.pose.pitch) <= lim)
        code = None
        if not ok:
            if not obs.face_detected or obs.pose is None:
                code = "no_face"
            elif not obs.quality.eligible:
                blocking = next((w.code for w in obs.quality.warnings if w.severity == "blocking"), None)
                code = "hold_still" if obs.quality.has("motion") else (f"quality:{blocking}" if blocking else None)
            else:
                code = "face_forward"
        self._prepare_hold = self._prepare_hold + 1 if ok else 0
        if self._prepare_hold >= self.cfg.prepare_frames:
            self._activate(0, obs.now)
        return ok, code

    def _activate(self, index: int, now: float) -> None:
        while index < len(self.stages) and self.stages[index].status in ("done", "skipped"):
            index += 1
        if index >= len(self.stages):
            self.index, self.finished = len(self.stages) - 1, True
            return
        self.index = index
        st = self.stages[index]
        st.status, st.started_at, st.hold = "active", now, 0

    def _update_stage(self, obs: FrameObservation) -> tuple[bool, Optional[str]]:
        st = self.stages[self.index]
        t = st.target
        st.frames_considered += 1
        ok, code = self._check(t, obs)
        if ok:
            st.hold += 1
            st.frames_accepted += 1
            self._offer(st, obs)
        else:
            st.hold = 0
        if st.hold >= t.hold_frames:
            self._complete(st, obs.now)
        elif (not t.required and st.started_at is not None
              and obs.now - st.started_at > self.cfg.stage_timeout_s):
            self._skip(st, obs.now, "timeout")
        elif (t.required and code is None and st.started_at is not None
              and obs.now - st.started_at > self.cfg.stage_timeout_s):
            code = "stage_slow"
        return ok, code

    def _offer(self, st: StageRuntime, obs: FrameObservation) -> None:
        assert obs.pose is not None and obs.points is not None
        cand = Candidate(st.target.key, obs.frame_id, self.score(st.target, obs.pose, obs.quality), obs.points,
                         obs.image_size, obs.pose, obs.quality, obs.presence, obs.jpeg, obs.received_at)
        st.candidates.append(cand)
        st.candidates.sort(key=lambda c: -c.score)
        del st.candidates[self.top_k:]

    def _complete(self, st: StageRuntime, now: float) -> None:
        st.status, st.ended_at = "done", now
        self._activate(self.index + 1, now)

    def _skip(self, st: StageRuntime, now: float, reason: str) -> None:
        st.status, st.ended_at, st.skip_reason = "skipped", now, reason
        self._activate(self.index + 1, now)

    # ------------------------------------------------------------------ operator / user actions
    def skip_current(self, now: float = 0.0) -> bool:
        """Skip the active stage when it is optional. Required stages cannot be skipped."""
        if self.finished or self.index < 0:
            return False
        st = self.stages[self.index]
        if st.target.required:
            return False
        self._skip(st, now, "user_skipped")
        return True

    def restart_stage(self, now: float = 0.0) -> bool:
        if self.finished or self.index < 0:
            return False
        st = self.stages[self.index]
        st.hold, st.candidates, st.frames_considered, st.frames_accepted, st.started_at = 0, [], 0, 0, now
        return True

    # ------------------------------------------------------------------ output
    def _hint(self, code: Optional[str]) -> Optional[dict]:
        if code is None:
            return None
        if code.startswith("quality:"):
            from .quality_analyzer import MESSAGES_FA
            q = code.split(":", 1)[1]
            return {"code": code, "text": MESSAGES_FA.get(q, q)}
        return {"code": code, "text": HINT_FA.get(code, code)}

    def guidance(self, acceptable: bool = False) -> Guidance:
        phase = self.phase
        if phase == "prepare":
            hold = {"current": self._prepare_hold, "required": self.cfg.prepare_frames}
        elif self.finished:
            hold = {"current": 0, "required": 0}
        else:
            st = self.stages[self.index]
            hold = {"current": st.hold, "required": st.target.hold_frames}
        t = None if phase in ("prepare", "done") else self.stages[self.index].target
        instruction = {"code": phase, "text": INSTRUCTION_FA[phase], "arrow": ARROW.get(phase),
                       "target_deg": t.target_hint_deg if t else None}
        stages = [{"key": s.target.key, "status": s.status, "required": s.target.required,
                   "hold_required": s.target.hold_frames} for s in self.stages]
        return Guidance(phase, self.index, len(self.stages), instruction, self._last_hint, hold, acceptable,
                        stages, self.required_done, self.finished)

    def stage_report(self) -> list[dict]:
        out = []
        for s in self.stages:
            t = s.target
            out.append({
                "key": t.key, "required": t.required, "status": s.status, "skip_reason": s.skip_reason,
                "target": {"yaw_range_deg": list(t.yaw), "pitch_range_deg": list(t.pitch),
                           "roll_max_deg": t.roll_max, "hint_deg": t.target_hint_deg},
                "hold_frames_required": t.hold_frames, "frames_considered": s.frames_considered,
                "frames_accepted": s.frames_accepted,
                "duration_s": None if s.started_at is None or s.ended_at is None else round(s.ended_at - s.started_at, 3),
                "selected_frame_ids": [c.frame_id for c in s.candidates],
                "best_score": s.candidates[0].score if s.candidates else None,
                "achieved_pose_deg": None if not s.candidates else {
                    "yaw": float(np.median([c.pose.yaw for c in s.candidates])),
                    "pitch": float(np.median([c.pose.pitch for c in s.candidates])),
                    "roll": float(np.median([c.pose.roll for c in s.candidates]))},
            })
        return out
