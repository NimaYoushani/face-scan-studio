"""Export package endpoints: build the ZIP, validate it with the INDEPENDENT validator, download it."""
from __future__ import annotations

import asyncio
import shutil

from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from ..export import ConsentRequired, ExportError, export_package
from ..utils.common import new_id
from ..validation import validate_scan_package
from .common import ApiError, ApiJSONResponse, admin, ctx_of, optional_bool, read_json

NO_STORE = {"Cache-Control": "no-store"}


def _public(export: dict) -> dict:
    v = export["validation"]
    issues = v.get("issues", [])
    errors = [i for i in issues if i.get("severity") == "error"]
    warnings = [i for i in issues if i.get("severity") == "warning"]
    return {"id": export["id"], "scan_id": export["scan_id"], "filename": export["filename"], "size": export["size"],
            "sha256": export["sha256"], "created_at": export["created_at"], "contains_frames": export["contains_frames"],
            "contains_training": export["contains_training"], "valid": export["valid"],
            "validation": {"errors": errors, "warnings": warnings,
                           "error_count": v.get("error_count", len(errors)), "warning_count": v.get("warning_count", len(warnings))},
            "download_url": f"/api/exports/{export['id']}"}


@admin
async def create_export(request: Request) -> Response:
    """Build `face_scan_<id>_<date>.zip` from the scan directory, then validate that very file independently.

    The response says whether the package is valid; an invalid package is still returned (never hidden) so the
    operator sees exactly what the validator found.
    """
    ctx = ctx_of(request)
    scan_id = request.path_params["scan_id"]
    row = ctx.storage.get_scan(scan_id)
    if row is None:
        raise ApiError(404, "scan_not_found", "اسکن پیدا نشد.")
    if not row["has_results"]:
        raise ApiError(409, "no_results", "این اسکن نتیجه‌ای برای خروجی گرفتن ندارد.")
    body = await read_json(request, max_bytes=ctx.settings.limits.max_json_body_bytes)
    include_frames = optional_bool(body, "include_frames")
    include_training = optional_bool(body, "include_training")
    export_id = new_id()
    out_dir = ctx.storage.export_dir(export_id)
    scan_dir = ctx.storage.scan_dir(scan_id)
    schemas = ctx.settings.schemas_dir

    def work():
        res = export_package(scan_dir, out_dir, include_frames=include_frames, include_training=include_training)
        return res, validate_scan_package(res.path, schemas_dir=schemas)

    try:
        res, report = await asyncio.to_thread(work)
    except ConsentRequired as exc:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise ApiError(403, "consent_required", "رضایت لازم برای این بخش از خروجی ثبت نشده است.", detail=getattr(exc, "message", str(exc)))
    except ExportError as exc:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise ApiError(409, "export_failed", "ساخت بستهٔ خروجی ناموفق بود.", detail=getattr(exc, "message", str(exc)))
    contains = res.manifest.get("contains", {})
    export = await asyncio.to_thread(
        ctx.storage.add_export, export_id=export_id, scan_id=scan_id, filename=res.filename, size=res.size, sha256=res.sha256,
        contains_frames=bool(contains.get("frames")), contains_training=bool(contains.get("training_data")),
        valid=report.valid, validation=report.as_dict())
    ctx.storage.add_event(scan_id, "exported", {"export_id": export_id, "valid": report.valid, "size": res.size})
    return ApiJSONResponse({"export": _public(export)}, status_code=201, headers=NO_STORE)


@admin
async def list_exports(request: Request) -> Response:
    ctx = ctx_of(request)
    scan_id = request.path_params["scan_id"]
    if ctx.storage.get_scan(scan_id) is None:
        raise ApiError(404, "scan_not_found", "اسکن پیدا نشد.")
    items = await asyncio.to_thread(ctx.storage.list_exports, scan_id)
    return ApiJSONResponse({"items": [_public(e) for e in items]}, headers=NO_STORE)


def _export_or_404(request: Request) -> dict:
    ctx = ctx_of(request)
    export = ctx.storage.get_export(request.path_params["export_id"])
    if export is None:
        raise ApiError(404, "export_not_found", "خروجی پیدا نشد.")
    return export


@admin
async def download_export(request: Request) -> Response:
    ctx = ctx_of(request)
    export = _export_or_404(request)
    path = ctx.storage.export_file(export)
    if not path.is_file():
        raise ApiError(410, "export_missing", "فایل خروجی دیگر روی دیسک نیست.")
    return FileResponse(path, media_type="application/zip", filename=export["filename"], headers=NO_STORE)


@admin
async def export_validation(request: Request) -> Response:
    export = _export_or_404(request)
    return ApiJSONResponse({"export_id": export["id"], "valid": export["valid"], "report": export["validation"]},
                           headers=NO_STORE)


routes = [
    Route("/api/scans/{scan_id}/export", create_export, methods=["POST"]),
    Route("/api/scans/{scan_id}/exports", list_exports, methods=["GET"]),
    Route("/api/exports/{export_id}", download_export, methods=["GET"]),
    Route("/api/exports/{export_id}/validation", export_validation, methods=["GET"]),
]
