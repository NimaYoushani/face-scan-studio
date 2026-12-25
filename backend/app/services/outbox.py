"""Outgoing message buffer of ONE WebSocket peer (phone or dashboard) - a slow peer can never make memory grow.

* reliable messages (state changes, errors, results) keep their order; if a peer falls absurdly far behind the
  buffer overflows and the connection is closed (a dead peer must not pin memory),
* "latest" messages (live frame results, previews, metrics) are coalesced per key: only the newest value of each key
  is kept, so a slow dashboard simply sees fewer live updates instead of an ever-growing delay.

All methods are called from the event-loop thread (the inference thread hops over with call_soon_threadsafe).
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from typing import Any

CLOSED = object()


class Outbox:
    def __init__(self, max_reliable: int = 256):
        self._reliable: deque[Any] = deque()
        self._latest: "OrderedDict[str, Any]" = OrderedDict()
        self._wake = asyncio.Event()
        self._closed = False
        self._max = max_reliable
        self.overflowed = False
        self.coalesced = 0

    @property
    def closed(self) -> bool:
        return self._closed

    def put_reliable(self, msg: Any) -> None:
        if self._closed:
            return
        if len(self._reliable) >= self._max:
            self.overflowed = True
            self.close()
            return
        self._reliable.append(msg)
        self._wake.set()

    def put_latest(self, key: str, msg: Any) -> None:
        if self._closed:
            return
        if key in self._latest:
            self.coalesced += 1
        self._latest[key] = msg
        self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    def pending(self) -> int:
        return len(self._reliable) + len(self._latest)

    async def get(self) -> Any:
        """Next message; reliable first. Returns CLOSED once the box is closed AND drained."""
        while True:
            if self._reliable:
                return self._reliable.popleft()
            if self._latest:
                return self._latest.popitem(last=False)[1]
            if self._closed:
                return CLOSED
            self._wake.clear()
            await self._wake.wait()
