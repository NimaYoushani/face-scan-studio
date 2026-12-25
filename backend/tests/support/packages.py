"""Helpers to build/modify scan packages for exporter and validator tests."""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from app.export import exportPackage
from app.services.demo_scan import finalize_run
from app.services.scan_files import write_artifacts
from app.utils.common import sha256_bytes

FIXED_NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=timezone.utc)


def build_package(run, tmp: Path, *, calibration="none", store_frames=False, training_export=False, frame_bytes=None,
                  include_frames=None, include_training=None, name="scan") -> tuple[bytes, Path, object]:
    """Finalize `run`, write the scan dir, export; returns (zip bytes, scan_dir, artifacts)."""
    if frame_bytes is not None:
        for stage in run.controller.selected().values():
            for c in stage:
                c.jpeg = frame_bytes
    try:
        art = finalize_run(run, calibration=calibration, store_frames=store_frames, training_export=training_export)
    finally:
        if frame_bytes is not None:
            for stage in run.controller.selected().values():
                for c in stage:
                    c.jpeg = None
    scan_dir = tmp / name
    write_artifacts(scan_dir, art)
    res = exportPackage(scan_dir, tmp / f"{name}_out", include_frames=include_frames, include_training=include_training, now=FIXED_NOW)
    return res.path.read_bytes(), scan_dir, art


def unpack(blob: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return {i.filename: z.read(i.filename) for i in z.infolist() if not i.is_dir()}


def repack(entries: dict[str, bytes], *, raw_names: list[tuple[str, bytes]] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in entries.items():
            z.writestr(n, d)
        for n, d in raw_names or []:
            z.writestr(zipfile.ZipInfo(n, date_time=(2026, 11, 22, 0, 0, 0)), d)
    return buf.getvalue()


def mutate(blob: bytes, fn: Callable[[dict[str, bytes]], None], *, fix_manifest: bool = True) -> bytes:
    """Apply `fn` to the {name: bytes} dict and rebuild; with fix_manifest the manifest hashes/sizes are recomputed so
    that ONLY the content-level fault remains for the validator to find."""
    entries = unpack(blob)
    before = dict(entries)
    fn(entries)
    if fix_manifest and "manifest.json" in entries:
        man = json.loads(entries["manifest.json"])
        by_path = {f["path"]: f for f in man["files"]}
        for n, d in entries.items():
            if n == "manifest.json":
                continue
            if n in by_path:
                by_path[n]["size"], by_path[n]["sha256"] = len(d), sha256_bytes(d)
            elif n not in before:
                ctype = "image/jpeg" if n.endswith(".jpg") else "application/json" if n.endswith(".json") else "application/octet-stream"
                man["files"].append({"path": n, "size": len(d), "sha256": sha256_bytes(d), "content_type": ctype, "role": "frame" if n.startswith("frames/") else "training"})
        man["files"] = [f for f in man["files"] if f["path"] in entries]
        entries["manifest.json"] = json.dumps(man, indent=2).encode()
    return repack(entries)


def edit_json(entries: dict[str, bytes], name: str, fn: Callable[[dict], None], *, allow_nan: bool = False) -> None:
    doc = json.loads(entries[name])
    fn(doc)
    entries[name] = json.dumps(doc, allow_nan=allow_nan).encode()
