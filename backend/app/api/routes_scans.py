"""Scan endpoints (spec §29) - all of them operator-only (session cookie / X-Admin-Key)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import cv2
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from ..services.scan_files import PREVIEW_NAMES
from ..services.scan_manager import ScanError
from ..services.storage_service import NotFound
from .common import (ApiError, ApiJSONResponse, admin, ctx_of, mobile_url, read_json)

JSON_RESULTS = {"landmarks": "landmarks.json", "measurements": "measurements.json", "quality": "quality.json",
                "calibration": "calibration.json"}
NO_STORE = {"Cache-Control": "no-store"}


def _scan_or_404(request: Request) -> tuple[dict, Path]:
    ctx = ctx_of(request)
    scan_id = request.path_params["scan_id"]
    row = ctx.storage.get_scan(scan_id)
    if row is None:
        raise ApiError(404, "scan_not_found", "اسکن پیدا نشد.")
    return row, ctx.storage.scan_dir(scan_id)


def _results_dir(request: Request) -> tuple[dict, Path]:
    row, d = _scan_or_404(request)
    if not row["has_results"] or not d.is_dir():
        raise ApiError(409, "no_results", "این اسکن نتیجه‌ای ندارد (نیمه‌کاره ماند یا داده کافی نبود).",
                       detail=row.get("error_code"))
    return row, d


def _pairing_payload(request: Request, scan_id: str, pairing: dict | None) -> dict | None:
    if pairing is None:
        return None
    s = ctx_of(request).settings
    return {**pairing, "url": mobile_url(request, s, pairing), "qr_png": f"/api/scans/{scan_id}/qr.png"}


# ------------------------------------------------------------------------------------------------ lifecycle
@admin
async def list_scans(request: Request) -> Response:
    ctx = ctx_of(request)
    q = request.query_params
    try:
        limit, offset = int(q.get("limit", 50)), int(q.get("offset", 0))
    except ValueError:
        raise ApiError(400, "bad_request", "limit و offset باید عدد باشند.")
    try:
        rows, total = await asyncio.to_thread(ctx.storage.list_scans, limit=limit, offset=offset, status=q.get("status") or None)
    except ValueError as exc:
        raise ApiError(400, "bad_request", str(exc))
    items = [ctx.manager.describe(r["id"], r) for r in rows]
    return ApiJSONResponse({"items": items, "total": total, "limit": max(1, min(limit, ctx.settings.limits.max_scans_listed)),
                            "offset": max(0, offset)}, headers=NO_STORE)


@admin
async def create_scan(request: Request) -> Response:
    ctx = ctx_of(request)
    body = await read_json(request, max_bytes=ctx.settings.limits.max_json_body_bytes)
    calibration, demo = body.get("calibration"), body.get("demo", False)
    if calibration is not None and not isinstance(calibration, str):
        raise ApiError(400, "bad_request", "calibration باید رشته باشد.")
    if not isinstance(demo, bool):
        raise ApiError(400, "bad_request", "demo باید true یا false باشد.")
    scan, pairing = await ctx.manager.create_scan(calibration=calibration, demo=demo)
    return ApiJSONResponse({"scan": scan, "pairing": _pairing_payload(request, scan["id"], pairing)},
                           status_code=201, headers=NO_STORE)


@admin
async def get_scan(request: Request) -> Response:
    row, _ = _scan_or_404(request)
    return ApiJSONResponse({"scan": ctx_of(request).manager.describe(row["id"], row)}, headers=NO_STORE)


@admin
async def rotate_pairing(request: Request) -> Response:
    """New pairing link (the previous one stops working). The dashboard calls this after a page reload."""
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    pairing = await ctx.manager.rotate_pairing(row["id"])
    return ApiJSONResponse({"scan": ctx.manager.describe(row["id"]), "pairing": _pairing_payload(request, row["id"], pairing)},
                           headers=NO_STORE)


@admin
async def qr_png(request: Request) -> Response:
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    pairing = ctx.manager.pairing(row["id"])
    if pairing is None:
        raise ApiError(404, "no_active_pairing", "کد اتصال فعالی وجود ندارد؛ کد تازه بسازید.")
    url = mobile_url(request, ctx.settings, pairing)
    img = cv2.QRCodeEncoder.create().encode(url)
    big = cv2.resize(img, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)
    big = cv2.copyMakeBorder(big, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    ok, png = cv2.imencode(".png", big)
    if not ok:                                                   # pragma: no cover
        raise ApiError(500, "qr_failed", "ساخت QR ناموفق بود.")
    return Response(png.tobytes(), media_type="image/png", headers=NO_STORE)


@admin
async def stop_scan(request: Request) -> Response:
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    return ApiJSONResponse({"scan": await ctx.manager.stop_scan(row["id"], source="dashboard")}, headers=NO_STORE)


@admin
async def cancel_scan(request: Request) -> Response:
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    return ApiJSONResponse({"scan": await ctx.manager.cancel_scan(row["id"], source="dashboard")}, headers=NO_STORE)


@admin
async def delete_scan(request: Request) -> Response:
    """Delete the scan and EVERYTHING derived from it (files, exports, consent log, events)."""
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    if row["status"] in ("waiting_for_camera", "scanning", "processing"):
        raise ApiError(409, "scan_active", "اسکن در حال اجراست؛ ابتدا آن را متوقف یا لغو کنید.")
    report = await asyncio.to_thread(ctx.storage.delete_scan, row["id"])
    ctx.manager.scans.pop(row["id"], None)
    ctx.manager._by_session.pop(row["session_id"], None)
    return ApiJSONResponse({"deleted": True, **report}, headers=NO_STORE)


# ------------------------------------------------------------------------------------------------ results
def _json_file(request: Request, name: str) -> Response:
    row, d = _results_dir(request)
    path = d / JSON_RESULTS[name]
    if not path.is_file():
        raise ApiError(404, "file_missing", "فایل نتیجه روی دیسک پیدا نشد.")
    return FileResponse(path, media_type="application/json", headers=NO_STORE)


@admin
async def landmarks(request: Request) -> Response:
    layer = request.query_params.get("layer")
    if not layer:
        return _json_file(request, "landmarks")
    row, d = _results_dir(request)
    doc = json.loads((d / "landmarks.json").read_text(encoding="utf-8"))
    if layer not in doc.get("layers", {}):
        raise ApiError(400, "bad_request", f"لایهٔ «{layer}» وجود ندارد.", detail=", ".join(doc.get("layers", {})))
    doc["layers"] = {layer: doc["layers"][layer]}
    return ApiJSONResponse(doc, headers=NO_STORE)


@admin
async def measurements(request: Request) -> Response:
    return _json_file(request, "measurements")


@admin
async def quality(request: Request) -> Response:
    return _json_file(request, "quality")


@admin
async def calibration(request: Request) -> Response:
    return _json_file(request, "calibration")


@admin
async def model(request: Request) -> Response:
    """GLB (?format=glb or Accept: model/gltf-binary) or the model description."""
    row, d = _results_dir(request)
    wants_glb = request.query_params.get("format") == "glb" or "model/gltf-binary" in request.headers.get("accept", "")
    if wants_glb:
        return await model_glb(request)
    scan = json.loads((d / "scan.json").read_text(encoding="utf-8"))
    mesh = scan["mesh"]
    base = f"/api/scans/{row['id']}"
    return ApiJSONResponse({"scan_id": row["id"], "mesh": mesh, "calibration_status": scan["calibration"]["status"],
                            "approximate": True,
                            "note": "مدل سه‌بعدی تقریبی است و برای هیچ کار پزشکی یا تشخیصی قابل استفاده نیست.",
                            "formats": {"glb": f"{base}/model.glb", "ply": f"{base}/geometry.ply"}}, headers=NO_STORE)


@admin
async def model_glb(request: Request) -> Response:
    _, d = _results_dir(request)
    return FileResponse(d / "face_model.glb", media_type="model/gltf-binary", filename="face_model.glb", headers=NO_STORE)


@admin
async def geometry_ply(request: Request) -> Response:
    _, d = _results_dir(request)
    return FileResponse(d / "geometry.ply", media_type="application/octet-stream", filename="geometry.ply", headers=NO_STORE)


@admin
async def preview(request: Request) -> Response:
    _, d = _results_dir(request)
    name = request.path_params["name"]
    if name not in PREVIEW_NAMES:                                  # whitelist: no user-controlled path pieces
        raise ApiError(404, "preview_not_found", "پیش‌نمایش پیدا نشد.")
    path = d / "preview" / name
    if not path.is_file():
        raise ApiError(404, "preview_not_found", "پیش‌نمایش پیدا نشد.")
    return FileResponse(path, media_type="image/png", headers=NO_STORE)


@admin
async def files(request: Request) -> Response:
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    return ApiJSONResponse({"scan_id": row["id"], "files": await asyncio.to_thread(ctx.storage.files, row["id"])}, headers=NO_STORE)


@admin
async def consent_log(request: Request) -> Response:
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    return ApiJSONResponse({"scan_id": row["id"], "consent": ctx.manager.describe(row["id"], row)["consent"],
                            "log": await asyncio.to_thread(ctx.storage.consent_log, row["id"])}, headers=NO_STORE)


@admin
async def events(request: Request) -> Response:
    ctx = ctx_of(request)
    row, _ = _scan_or_404(request)
    return ApiJSONResponse({"scan_id": row["id"], "events": await asyncio.to_thread(ctx.storage.events, row["id"])}, headers=NO_STORE)


routes = [
    Route("/api/scans", list_scans, methods=["GET"]),
    Route("/api/scans", create_scan, methods=["POST"]),
    Route("/api/scans/{scan_id}", get_scan, methods=["GET"]),
    Route("/api/scans/{scan_id}", delete_scan, methods=["DELETE"]),
    Route("/api/scans/{scan_id}/pairing", rotate_pairing, methods=["POST"]),
    Route("/api/scans/{scan_id}/qr.png", qr_png, methods=["GET"]),
    Route("/api/scans/{scan_id}/stop", stop_scan, methods=["POST"]),
    Route("/api/scans/{scan_id}/cancel", cancel_scan, methods=["POST"]),
    Route("/api/scans/{scan_id}/landmarks", landmarks, methods=["GET"]),
    Route("/api/scans/{scan_id}/measurements", measurements, methods=["GET"]),
    Route("/api/scans/{scan_id}/quality", quality, methods=["GET"]),
    Route("/api/scans/{scan_id}/calibration", calibration, methods=["GET"]),
    Route("/api/scans/{scan_id}/model", model, methods=["GET"]),
    Route("/api/scans/{scan_id}/model.glb", model_glb, methods=["GET"]),
    Route("/api/scans/{scan_id}/geometry.ply", geometry_ply, methods=["GET"]),
    Route("/api/scans/{scan_id}/preview/{name}", preview, methods=["GET"]),
    Route("/api/scans/{scan_id}/files", files, methods=["GET"]),
    Route("/api/scans/{scan_id}/consent", consent_log, methods=["GET"]),
    Route("/api/scans/{scan_id}/events", events, methods=["GET"]),
]
