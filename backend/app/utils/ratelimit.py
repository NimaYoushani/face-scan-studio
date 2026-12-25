"""Sliding-window limiter used against brute-forcing of the admin key / camera token (spec §14.14)."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from typing import Callable


class SlidingWindowLimiter:
    """`fail(key)` records a failed attempt; `blocked(key)` is True once max_events fell in window_s."""

    def __init__(self, max_events: int, window_s: float, *, max_keys: int = 4096,
                 clock: Callable[[], float] = time.monotonic):
        self.max_events, self.window_s, self.max_keys, self._clock = max_events, window_s, max_keys, clock
        self._events: "OrderedDict[str, deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    def _prune(self, q: deque, now: float) -> None:
        while q and now - q[0] > self.window_s:
            q.popleft()

    def blocked(self, key: str) -> bool:
        with self._lock:
            q = self._events.get(key)
            if not q:
                return False
            self._prune(q, self._clock())
            return len(q) >= self.max_events

    def fail(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            q = self._events.setdefault(key, deque())
            self._events.move_to_end(key)
            self._prune(q, now)
            q.append(now)
            while len(self._events) > self.max_keys:
                self._events.popitem(last=False)

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def retry_after(self, key: str) -> float:
        with self._lock:
            q = self._events.get(key)
            if not q or len(q) < self.max_events:
                return 0.0
            return max(0.0, self.window_s - (self._clock() - q[0]))
