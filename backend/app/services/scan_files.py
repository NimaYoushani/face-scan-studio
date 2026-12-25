"""On-disk layout of one scan (the single source the exporter reads) - written atomically, nothing in-memory shared.

    <scan_dir>/
        scan.json  landmarks.json  measurements.json  calibration.json  quality.json
        face_model.glb  geometry.ply
        preview/*.png
        frames/<stage>_<frame_id>.jpg            only with the separate store_frames consent
        training/training_record.json ...        only with the separate training_export consent
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from ..utils.common import dump_bytes
from .finalizer import ScanArtifacts

JSON_FILES = ("scan.json", "landmarks.json", "measurements.json", "calibration.json", "quality.json")
REQUIRED_FILES = JSON_FILES + ("face_model.glb", "geometry.ply")
PREVIEW_NAMES = ("front.png", "left.png", "right.png", "landmarks_front.png", "model_3d.png")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_artifacts(scan_dir: Path | str, art: ScanArtifacts) -> list[str]:
    """Write every artifact; returns the relative paths written. Frames/training only exist if the artifact has them."""
    d = Path(scan_dir)
    d.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    def put(rel: str, data: bytes) -> None:
        _atomic_write(d / rel, data)
        written.append(rel)

    put("scan.json", dump_bytes(art.scan_json))
    put("landmarks.json", dump_bytes(art.landmarks, indent=None))
    put("measurements.json", dump_bytes(art.measurements))
    put("calibration.json", dump_bytes(art.calibration))
    put("quality.json", dump_bytes(art.quality))
    put("face_model.glb", art.glb)
    put("geometry.ply", art.ply)
    for name, blob in art.previews.items():
        put(f"preview/{name}", blob)
    for name, blob in art.frames.items():
        put(f"frames/{name}", blob)
    if art.training_record is not None:
        put("training/training_record.json", dump_bytes(art.training_record))
        if art.training_landmarks is not None:
            put("training/landmarks_training.json", dump_bytes(art.training_landmarks, indent=None))
    return written


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def delete_scan_dir(scan_dir: Path | str) -> bool:
    d = Path(scan_dir)
    if d.exists():
        shutil.rmtree(d)
        return True
    return False


def list_files(scan_dir: Path | str) -> list[str]:
    d = Path(scan_dir)
    return sorted(str(p.relative_to(d)).replace(os.sep, "/") for p in d.rglob("*") if p.is_file())
