"""Shared helpers for the REST layer: fixed error shape, JSON bodies with a size limit, admin guard, LAN addresses."""
from __future__ import annotations

import functools
import json
import socket
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..config import Settings
from ..services.scan_manager import ScanManager
from ..services.storage_service import StorageService
from ..utils.common import dumps
from ..utils.security import AdminAuth, RateLimited, client_address, hostname_of


@dataclass
class AppContext:
    settings: Settings
    storage: StorageService
    manager: ScanManager
    auth: AdminAuth
    db: Any


class ApiError(Exception):
    """Every API error has the same shape: {"error": {"code", "message", "detail"?}} (spec §12)."""

    def __init__(self, status: int, code: str, message: str, *, detail: Optional[str] = None,
                 headers: Optional[dict] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail, self.headers = status, code, message, detail, headers or {}


class ApiJSONResponse(JSONResponse):
    """JSON without NaN/Infinity (a strict JSON parser must accept every response) and without ASCII escaping."""

    def render(self, content: Any) -> bytes:
        return dumps(content).encode("utf-8")


def ctx_of(request: Request) -> AppContext:
    return request.app.state.ctx


def error_response(status: int, code: str, message: str, *, detail: Optional[str] = None,
                   headers: Optional[dict] = None) -> Response:
    body: dict = {"error": {"code": code, "message": message}}
    if detail:
        body["error"]["detail"] = detail
    return ApiJSONResponse(body, status_code=status, headers=headers)


# ------------------------------------------------------------------------------------------------ request bodies
async def read_json(request: Request, *, max_bytes: int, allow_empty: bool = True) -> dict:
    """JSON object body with a hard size limit (checked from Content-Length and while streaming)."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > max_bytes:
                raise ApiError(413, "payload_too_large", "حجم درخواست بیش از حد مجاز است.")
        except ValueError:
            raise ApiError(400, "bad_request", "هدر Content-Length نامعتبر است.")
    size, chunks = 0, []
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise ApiError(413, "payload_too_large", "حجم درخواست بیش از حد مجاز است.")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw.strip():
        if allow_empty:
            return {}
        raise ApiError(400, "bad_request", "بدنهٔ درخواست خالی است.")
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise ApiError(415, "unsupported_media_type", "Content-Type باید application/json باشد.")
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_json", "بدنهٔ درخواست JSON معتبر نیست.")
    if not isinstance(data, dict):
        raise ApiError(400, "bad_json", "بدنهٔ درخواست باید یک شیء JSON باشد.")
    return data


def optional_bool(body: dict, key: str) -> Optional[bool]:
    v = body.get(key)
    if v is None or isinstance(v, bool):
        return v
    raise ApiError(400, "bad_request", f"مقدار «{key}» باید true یا false باشد.")


# ------------------------------------------------------------------------------------------------ admin guard
def admin(handler: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
    """Dashboard / operator endpoints: session cookie or X-Admin-Key header."""

    @functools.wraps(handler)
    async def wrapper(request: Request) -> Response:
        ctx = ctx_of(request)
        try:
            ok = ctx.auth.authenticate(request.headers, request.cookies, client_address(request.scope))
        except RateLimited as exc:
            raise ApiError(429, "rate_limited", "تلاش‌های ناموفق زیاد بود؛ کمی بعد دوباره امتحان کنید.",
                           headers={"Retry-After": str(int(exc.retry_after) + 1)})
        if not ok:
            raise ApiError(401, "unauthorized", "ابتدا با کلید مدیر وارد شوید.")
        return await handler(request)

    return wrapper


def bearer_token(request: Request) -> Optional[str]:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip() or None
    return None


# ------------------------------------------------------------------------------------------------ network helpers
def lan_ips() -> list[str]:
    """Non-loopback IPv4 addresses of this PC (best first). No packets are sent: connecting a UDP socket only
    asks the OS which interface it would use."""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.2)
            s.connect(("192.0.2.1", 9))                        # TEST-NET-1: never routed, nothing is sent
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    return [ip for ip in found if not ip.startswith("127.") and not ip.startswith("169.254.") and ip != "0.0.0.0"]


def advertised_host(request: Request, settings: Settings) -> str:
    """Host the PHONE should use: configured public host, else the host the operator reached us on (if it is not
    loopback), else the first LAN address."""
    if settings.public_host:
        return settings.public_host
    h = hostname_of(request.headers.get("host", ""))
    if h and h not in ("localhost", "127.0.0.1", "::1"):
        return h
    ips = lan_ips()
    return ips[0] if ips else (h or "localhost")


def origin_for_phone(request: Request, settings: Settings) -> str:
    scheme = request.url.scheme
    host = advertised_host(request, settings)
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    server = request.scope.get("server")
    port = server[1] if server and server[1] else settings.port
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + ("" if port == default else f":{port}")


def mobile_url(request: Request, settings: Settings, pairing: dict) -> str:
    """Pairing link for the phone. The token sits in the URL FRAGMENT: it is never sent to the server in the HTTP
    request line, never appears in access logs or in Referer headers."""
    return f"{origin_for_phone(request, settings)}/mobile#s={pairing['session_id']}&t={pairing['token']}"
