"""ASGI application: REST + two WebSockets + the built dashboard, all on ONE origin (spec §28.2).

    uvicorn app.main:app                      (run_server.py adds TLS, the port and the banner)
    uvicorn app.main:create_app --factory

`app` is created lazily on first access so that importing this module (tests, tooling) has no side effects.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Callable, Optional

from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from .api import routes_camera, routes_exports, routes_scans, routes_system
from .api.common import ApiError, AppContext, error_response
from .config import Settings
from .db.database import Database
from .engine.face_landmarker import LandmarkProvider, ProviderStatus, make_provider_factory
from .services.scan_manager import ScanError, ScanManager
from .services.storage_service import NotFound, StorageService
from .utils.security import AdminAuth, host_allowed, origin_allowed
from .version import APP_NAME, APP_VERSION
from .websocket.camera_stream import camera_endpoint
from .websocket.dashboard_stream import dashboard_endpoint

log = logging.getLogger("facescan")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self' ws: wss:; font-src 'self' data:; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    # the phone page needs the camera; nothing else on the page may ask for a sensor
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=(), payment=(), usb=(), serial=()",
}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class SecurityMiddleware:
    """Pure-ASGI middleware: Host allow-list (DNS rebinding), same-origin check for browsers, security headers."""

    def __init__(self, app: ASGIApp, *, extra_hosts: tuple[str, ...] = ()):
        self.app, self.extra_hosts = app, extra_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host, origin = headers.get("host", ""), headers.get("origin")
        if not host_allowed(host, self.extra_hosts):
            await self._deny(scope, receive, send, 400, "bad_host", "Host header is not allowed", 4400)
            return
        if scope["type"] == "websocket":
            if not origin_allowed(origin, host):
                await self._deny(scope, receive, send, 403, "bad_origin", "cross-origin WebSocket refused", 4403)
                return
            await self.app(scope, receive, send)
            return
        if scope["method"] in UNSAFE_METHODS and not origin_allowed(origin, host):
            await self._deny(scope, receive, send, 403, "bad_origin", "cross-origin request refused", 4403)
            return
        path = scope.get("path", "")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                for k, v in SECURITY_HEADERS.items():
                    h.setdefault(k, v)
                if path.startswith("/assets/") and message.get("status") == 200:
                    h.setdefault("Cache-Control", "public, max-age=31536000, immutable")      # content-hashed file names
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    async def _deny(scope: Scope, receive: Receive, send: Send, status: int, code: str, message: str, ws_code: int) -> None:
        if scope["type"] == "websocket":
            await WebSocket(scope, receive, send).close(code=ws_code)
            return
        await error_response(status, code, message)(scope, receive, send)


# ------------------------------------------------------------------------------------------------ static frontend
NOT_BUILT_HTML = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>FaceScan Studio</title>
<style>body{font-family:system-ui,Tahoma,sans-serif;max-width:40rem;margin:3rem auto;padding:0 1rem;line-height:1.9}
code{background:#eee;padding:.1rem .4rem;border-radius:4px;direction:ltr;display:inline-block}</style></head><body>
<h1>رابط کاربری هنوز ساخته نشده است</h1>
<p>سرور (API و WebSocket) در حال اجراست، اما پوشهٔ <code>frontend/dist</code> وجود ندارد.</p>
<p>برای ساخت: <code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code> و سپس سرور را دوباره بالا بیاورید.
جزئیات در <code>README.md</code> آمده است.</p></body></html>"""


def _spa_handler(dist: Path) -> Callable:
    dist_root = dist.resolve()

    async def spa(request: Request) -> Response:
        rel = request.path_params.get("path", "")
        if rel.startswith(("api/", "ws/")) or rel in ("api", "ws"):
            return error_response(404, "not_found", "مسیر پیدا نشد.")
        index = dist_root / "index.html"
        if not index.is_file():
            return HTMLResponse(NOT_BUILT_HTML, status_code=503, headers={"Cache-Control": "no-store"})
        if rel:                                                # real top-level file (favicon, manifest...) or SPA route
            candidate = (dist_root / rel).resolve()
            try:
                candidate.relative_to(dist_root)
            except ValueError:
                return error_response(404, "not_found", "مسیر پیدا نشد.")
            if candidate.is_file() and candidate.name != "index.html":
                return FileResponse(candidate)
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})

    return spa


# ------------------------------------------------------------------------------------------------ factory
def create_app(settings: Optional[Settings] = None, *, provider_factory: Optional[Callable[[], LandmarkProvider]] = None,
               provider_status: Optional[ProviderStatus] = None) -> Starlette:
    settings = settings or Settings.from_env()

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        settings.ensure_dirs()
        db = Database(settings.db_path)
        storage = StorageService(settings, db)
        if provider_factory is None:
            factory, status = await asyncio.to_thread(make_provider_factory, settings.provider, settings.model_path)
        else:
            factory, status = provider_factory, provider_status
            assert status is not None, "provider_status is required together with provider_factory"
        manager = ScanManager(settings, storage, factory, status)
        auth = AdminAuth(settings.admin_key, session_ttl_s=settings.limits.session_ttl_s,
                         attempts_per_minute=settings.limits.login_attempts_per_minute)
        app.state.ctx = AppContext(settings=settings, storage=storage, manager=manager, auth=auth, db=db)
        await manager.start()
        if manager.recovered:
            log.warning("%d scan(s) were interrupted by the previous shutdown", len(manager.recovered))
        log.info("%s %s ready (provider=%s ready=%s)", APP_NAME, APP_VERSION, status.name, status.ready)
        try:
            yield
        finally:
            await manager.shutdown()
            db.close()

    async def on_api_error(request: Request, exc: ApiError) -> Response:
        return error_response(exc.status, exc.code, exc.message, detail=exc.detail, headers=exc.headers)

    async def on_scan_error(request: Request, exc: ScanError) -> Response:
        return error_response(exc.http, exc.code, exc.message, detail=exc.detail,
                              headers={"Retry-After": "60"} if exc.http == 429 else None)

    async def on_not_found(request: Request, exc: NotFound) -> Response:
        return error_response(404, "not_found", "مورد پیدا نشد.")

    async def on_http_exception(request: Request, exc: HTTPException) -> Response:
        codes = {404: "not_found", 405: "method_not_allowed", 400: "bad_request"}
        return error_response(exc.status_code, codes.get(exc.status_code, "http_error"), str(exc.detail),
                              headers=getattr(exc, "headers", None))

    routes = [
        *routes_system.routes, *routes_scans.routes, *routes_exports.routes, *routes_camera.routes,
        WebSocketRoute("/ws/camera/{session_id}", camera_endpoint),
        WebSocketRoute("/ws/dashboard/{session_id}", dashboard_endpoint),
        Mount("/assets", StaticFiles(directory=str(settings.frontend_dist / "assets"), check_dir=False), name="assets"),
        Route("/{path:path}", _spa_handler(settings.frontend_dist), methods=["GET", "HEAD"]),
    ]
    extra_hosts = (settings.public_host,) if settings.public_host else ()
    return Starlette(
        debug=False, routes=routes, lifespan=lifespan,
        middleware=[Middleware(SecurityMiddleware, extra_hosts=extra_hosts)],
        exception_handlers={ApiError: on_api_error, ScanError: on_scan_error, NotFound: on_not_found,
                            HTTPException: on_http_exception})


# ------------------------------------------------------------------------------------------------ lazy module-level app
_app: Optional[Starlette] = None


def __getattr__(name: str):
    """`uvicorn app.main:app` - build the application on first access, not at import time."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
