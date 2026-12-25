"""Access control helpers for the local server (standard library only).

Who may do what (spec §14.13/14.14, §29 "a random id alone is not access control"):

* dashboard / REST  : the operator of the PC. Proves it with the ADMIN KEY (random, stored in data/admin_key, printed in
                      the server banner) -> HttpOnly SameSite=Strict session cookie, or the `X-Admin-Key` header for scripts.
* phone / camera    : a per-scan PAIRING TOKEN (random, 192 bit, valid for one scan, expires, only its SHA-256 is stored).
                      It can only start THAT scan's camera stream and answer its consent screen - nothing else.
* both              : failed attempts are rate limited per client address; browsers must be same-origin
                      (Origin header == Host header); the Host header must be an IP address / localhost / the machine's
                      own name (blocks DNS-rebinding pages that point an attacker's domain at this PC).
"""
from __future__ import annotations

import ipaddress
import socket
import time
from typing import Callable, Mapping, Optional
from urllib.parse import urlsplit

from .common import hash_token, new_token, secrets_equal
from .ratelimit import SlidingWindowLimiter

COOKIE_NAME = "fs_session"
ADMIN_HEADER = "x-admin-key"


class RateLimited(Exception):
    def __init__(self, retry_after: float):
        super().__init__("too many failed attempts")
        self.retry_after = retry_after


class AdminAuth:
    def __init__(self, admin_key: str, *, session_ttl_s: float, attempts_per_minute: int,
                 clock: Callable[[], float] = time.monotonic):
        if len(admin_key) < 16:
            raise ValueError("admin key must be at least 16 characters")
        self._key = admin_key
        self._ttl, self._clock = float(session_ttl_s), clock
        self._sessions: dict[str, float] = {}                 # sha256(session token) -> expiry (monotonic)
        self.limiter = SlidingWindowLimiter(attempts_per_minute, 60.0, clock=clock)

    # ------------------------------------------------------------------------------------------------
    def _check_key(self, key: Optional[str], client: str) -> bool:
        if self.limiter.blocked(client):
            raise RateLimited(self.limiter.retry_after(client))
        ok = bool(key) and secrets_equal(key, self._key)      # type: ignore[arg-type]
        if ok:
            self.limiter.reset(client)
        else:
            self.limiter.fail(client)
        return ok

    def login(self, key: Optional[str], client: str) -> Optional[str]:
        """Return a new session token for a correct key, None for a wrong one (raises RateLimited when blocked)."""
        if not self._check_key(key, client):
            return None
        self._purge()
        token = new_token(32)
        self._sessions[hash_token(token)] = self._clock() + self._ttl
        return token

    def logout(self, token: Optional[str]) -> None:
        if token:
            self._sessions.pop(hash_token(token), None)

    def session_valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        h = hash_token(token)
        expiry = self._sessions.get(h)
        if expiry is None:
            return False
        if expiry < self._clock():
            self._sessions.pop(h, None)
            return False
        return True

    def authenticate(self, headers: Mapping[str, str], cookies: Mapping[str, str], client: str) -> bool:
        """Cookie session first; otherwise the admin-key header (counts toward the failure limiter)."""
        if self.session_valid(cookies.get(COOKIE_NAME)):
            return True
        key = headers.get(ADMIN_HEADER)
        if key is None:
            return False
        return self._check_key(key, client)

    def _purge(self) -> None:
        now = self._clock()
        for h in [h for h, exp in self._sessions.items() if exp < now]:
            self._sessions.pop(h, None)

    @property
    def active_sessions(self) -> int:
        self._purge()
        return len(self._sessions)


# ------------------------------------------------------------------------------------------------ host / origin
def hostname_of(host_header: str) -> str:
    """'192.168.1.5:8000' -> '192.168.1.5';  '[::1]:8000' -> '::1';  'Example.com' -> 'example.com'."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end > 0 else ""
    if h.count(":") == 1:
        h = h.split(":", 1)[0]
    return h


def host_allowed(host_header: str, extra: tuple[str, ...] = ()) -> bool:
    """IP literal, localhost, `*.local`, this machine's own name, or an explicitly configured public host."""
    h = hostname_of(host_header)
    if not h:
        return False
    if h == "localhost" or h in {e.lower() for e in extra if e}:
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    if h.endswith(".local"):
        return True
    try:
        machine = socket.gethostname().lower()
    except OSError:                                              # pragma: no cover
        machine = ""
    return bool(machine) and (h == machine or h == machine.split(".")[0])


def origin_allowed(origin: Optional[str], host_header: str) -> bool:
    """Browsers send Origin on WebSocket handshakes and on cross-origin requests; it must equal our own Host.

    No Origin header = not a browser cross-site request (curl, scripts, the camera simulator): allowed here, they
    still need the admin key / pairing token.
    """
    if origin is None:
        return True
    if origin == "null":
        return False
    try:
        netloc = urlsplit(origin).netloc.lower()
    except ValueError:
        return False
    return bool(netloc) and netloc == (host_header or "").strip().lower()


def client_address(scope: Mapping) -> str:
    client = scope.get("client")
    return client[0] if client else "unknown"
