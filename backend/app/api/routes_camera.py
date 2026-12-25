"""Endpoints the PHONE may call. They accept ONLY the pairing token of that one scan (Authorization: Bearer ...).

The pairing token cannot read results, list scans or touch any other scan: it opens the camera stream of its own
scan and records that scan's consent - nothing else (spec §14.13).
"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from ..utils.security import client_address
from ..version import POLICY_VERSION, PROTOCOL_VERSION
from .common import ApiError, ApiJSONResponse, bearer_token, ctx_of, read_json

NO_STORE = {"Cache-Control": "no-store"}


def _auth(request: Request):
    ctx = ctx_of(request)
    token = bearer_token(request)
    if token is None:
        raise ApiError(401, "bad_token", "کد اتصال ارسال نشده است.")
    return ctx, ctx.manager.authenticate_camera(request.path_params["session_id"], token, client_address(request.scope))


async def camera_config(request: Request) -> Response:
    ctx, scan = _auth(request)
    consent = ctx.manager.describe(scan.id)["consent"]
    return ApiJSONResponse({
        "scan_id": scan.id, "session_id": scan.session_id, "status": scan.status, "protocol": PROTOCOL_VERSION,
        "policy_version": POLICY_VERSION, "capture": ctx.manager.capture_config(), "limits": ctx.manager.limits_for_phone(),
        "synthetic": ctx.manager.provider_status.synthetic, "consent": consent,
        "websocket": f"/ws/camera/{scan.session_id}", "expires_at": scan.pair_expires_at}, headers=NO_STORE)


async def camera_consent(request: Request) -> Response:
    """The person in front of the camera answers the consent screen: processing (required), raw frames (optional),
    training export (optional). Recorded with time and policy version; cloud sync does not exist in this MVP."""
    ctx, scan = _auth(request)
    body = await read_json(request, max_bytes=ctx.settings.limits.max_json_body_bytes, allow_empty=False)
    consent = await ctx.manager.record_consent(
        request.path_params["session_id"], bearer_token(request), client_address(request.scope), body)
    return ApiJSONResponse({"consent": consent}, headers=NO_STORE)


routes = [
    Route("/api/camera/{session_id}/config", camera_config, methods=["GET"]),
    Route("/api/camera/{session_id}/consent", camera_consent, methods=["POST"]),
]
