"""Health, server info and operator sign-in."""
from __future__ import annotations

import importlib.metadata
import platform
import sys

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from ..utils.common import iso
from ..utils.security import COOKIE_NAME, RateLimited, client_address
from ..version import APP_NAME, APP_VERSION, PACKAGE_VERSION, POLICY_VERSION, PROTOCOL_VERSION
from .common import (ApiError, ApiJSONResponse, admin, ctx_of, lan_ips, origin_for_phone, read_json)


async def health(request: Request) -> Response:
    """Public liveness probe - nothing sensitive (no paths, no addresses)."""
    st = ctx_of(request).manager.provider_status
    return ApiJSONResponse({"status": "ok", "app": APP_NAME, "version": APP_VERSION,
                            "provider": {"name": st.name, "ready": st.ready, "synthetic": st.synthetic},
                            "time": iso()})


def _version(pkg: str):
    try:
        return importlib.metadata.version(pkg)
    except importlib.metadata.PackageNotFoundError:
        return None


@admin
async def info(request: Request) -> Response:
    ctx = ctx_of(request)
    s, st = ctx.settings, ctx.manager.provider_status
    scheme = request.url.scheme
    warnings = []
    if scheme != "https":
        warnings.append({"code": "insecure_origin", "severity": "error",
                         "message": "مرورگر موبایل روی HTTP ساده اجازهٔ دوربین نمی‌دهد. سرور را با HTTPS (mkcert) اجرا کنید؛ "
                                    "راهنما در README.md."})
    if not st.ready:
        warnings.append({"code": "model_unavailable", "severity": "error",
                         "message": f"مدل MediaPipe Face Landmarker آماده نیست: {st.error}"})
    if st.synthetic:
        warnings.append({"code": "synthetic_provider", "severity": "warning",
                         "message": "ارائه‌دهندهٔ synthetic فعال است: اسکن‌ها فقط نمایشی‌اند و داده‌ای از چهرهٔ واقعی ندارند."})
    if s.calibration_provider == "iris_prior":
        warnings.append({"code": "experimental_calibration", "severity": "warning",
                         "message": "کالیبراسیون پیش‌فرض «iris_prior» آزمایشی است؛ خروجی میلی‌متری فقط «تخمینی» است."})
    if not s.frontend_dist.joinpath("index.html").exists():
        warnings.append({"code": "frontend_not_built", "severity": "error",
                         "message": "رابط کاربری ساخته نشده است (frontend/dist). دستور ساخت در README.md آمده است."})
    return ApiJSONResponse({
        "app": APP_NAME, "version": APP_VERSION, "package_version": PACKAGE_VERSION, "protocol_version": PROTOCOL_VERSION,
        "policy_version": POLICY_VERSION, "time": iso(),
        "provider": {"name": st.name, "ready": st.ready, "synthetic": st.synthetic, "error": st.error,
                     "model": None if st.info is None else {"name": st.info.name, "sha256": st.info.sha256,
                                                             "mediapipe_version": st.info.mediapipe_version}},
        "network": {"scheme": scheme, "tls": scheme == "https", "port": s.port, "lan_addresses": lan_ips(),
                    "phone_origin": origin_for_phone(request, s)},
        "defaults": {"calibration": s.calibration_provider, "preview_to_dashboard": s.preview_to_dashboard,
                     "capture": ctx.manager.capture_config(), "limits": ctx.manager.limits_for_phone(),
                     "pairing_ttl_s": s.limits.pair_code_ttl_s, "frame_timeout_s": s.limits.frame_timeout_s,
                     "max_scan_s": s.limits.max_scan_s},
        "runtime": {"python": sys.version.split()[0], "platform": platform.platform(),
                    "mediapipe": _version("mediapipe"), "opencv": _version("opencv-python") or _version("opencv-python-headless"),
                    "numpy": _version("numpy"), "starlette": _version("starlette"), "uvicorn": _version("uvicorn"),
                    "schema_version": ctx.db.schema_version},
        "warnings": warnings})


# ------------------------------------------------------------------------------------------------ operator sign-in
async def login(request: Request) -> Response:
    ctx = ctx_of(request)
    body = await read_json(request, max_bytes=2048, allow_empty=False)
    key = body.get("key")
    if not isinstance(key, str) or not key:
        raise ApiError(400, "bad_request", "کلید مدیر را وارد کنید.")
    try:
        token = ctx.auth.login(key, client_address(request.scope))
    except RateLimited as exc:
        raise ApiError(429, "rate_limited", "تلاش‌های ناموفق زیاد بود؛ کمی بعد دوباره امتحان کنید.",
                       headers={"Retry-After": str(int(exc.retry_after) + 1)})
    if token is None:
        raise ApiError(401, "bad_key", "کلید مدیر درست نیست.")
    resp = ApiJSONResponse({"ok": True})
    resp.set_cookie(COOKIE_NAME, token, max_age=int(ctx.settings.limits.session_ttl_s), httponly=True,
                    samesite="strict", secure=request.url.scheme == "https", path="/")
    return resp


async def logout(request: Request) -> Response:
    ctx_of(request).auth.logout(request.cookies.get(COOKIE_NAME))
    resp = ApiJSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


async def session(request: Request) -> Response:
    ctx = ctx_of(request)
    return ApiJSONResponse({"authenticated": ctx.auth.session_valid(request.cookies.get(COOKIE_NAME))})


routes = [
    Route("/api/health", health, methods=["GET"]),
    Route("/api/info", info, methods=["GET"]),
    Route("/api/auth/login", login, methods=["POST"]),
    Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/auth/session", session, methods=["GET"]),
]
