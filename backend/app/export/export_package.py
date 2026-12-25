"""exportPackage - build the scan package ZIP (spec §30.1) from a scan directory.

    package.zip
      manifest.json                inventory: size + SHA-256 + content type + role of EVERY other file,
                                   schema versions, presence/absence + reason of each optional file
      scan.json landmarks.json measurements.json calibration.json quality.json
      face_model.glb geometry.ply report.pdf measurements.csv(optional table)
      preview/*.png
      frames/*.jpg                 only with the separate store_frames consent (+ the caller asking for them)
      training/*.json              only with the separate training_export consent, only if the scan is eligible

Only files that were really produced are inside the ZIP; every optional file that is absent has a reason in the
manifest. The function is deterministic for the same inputs and the same `now`.

    from app.export import exportPackage      # camelCase alias required by the spec's deliverable list
    result = exportPackage(scan_dir, out_dir)
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..services.scan_files import PREVIEW_NAMES, REQUIRED_FILES, read_json
from ..utils.common import dump_bytes, iso, sha256_bytes
from ..version import APP_NAME, APP_VERSION, PACKAGE_VERSION, SCHEMA_VERSIONS
from .report_pdf import ReportError, build_report_pdf

CONTENT_TYPES = {".json": "application/json", ".glb": "model/gltf-binary", ".ply": "application/x-ply", ".pdf": "application/pdf",
                 ".png": "image/png", ".jpg": "image/jpeg", ".csv": "text/csv"}
SCHEMA_OF = {"scan.json": "scan.schema.json", "landmarks.json": "landmarks.schema.json", "measurements.json": "measurements.schema.json",
             "calibration.json": "calibration.schema.json", "quality.json": "quality.schema.json",
             "training/training_record.json": "training_record.schema.json"}
ROLE_OF = {"scan.json": "metadata", "landmarks.json": "landmarks", "measurements.json": "measurements", "calibration.json": "calibration",
           "quality.json": "quality", "face_model.glb": "model_glb", "geometry.ply": "geometry_ply", "report.pdf": "report",
           "measurements.csv": "table"}
DESCRIPTION = {
    "scan.json": "Scan metadata, engine, guided-scan stages, selected frames, consent, thresholds",
    "landmarks.json": "Landmark layers: raw / fused / semantic / derived (coordinate_space + unit on every layer)",
    "measurements.json": "Measurements with unit, status, confidence, uncertainty and definition",
    "calibration.json": "Calibration profile (default: not_calibrated)",
    "quality.json": "Session quality dimensions, limitations, frame counters, thresholds",
    "face_model.glb": "Approximate face mesh (glTF 2.0 binary); metres only when calibrated, else relative_unit",
    "geometry.ply": "Approximate face geometry (binary PLY) incl. iris landmarks and per-vertex confidence",
    "report.pdf": "Human-readable Persian report",
    "measurements.csv": "Optional flat table of measurements.json (UTF-8 with BOM)",
}


class ExportError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class ConsentRequired(ExportError):
    pass


@dataclass
class ExportResult:
    path: Path
    filename: str
    size: int
    sha256: str
    manifest: dict
    files: list[str] = field(default_factory=list)


def _ctype(path: str) -> str:
    return CONTENT_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


def measurements_csv(doc: dict) -> bytes:
    """Flat table of measurements.json. null stays an EMPTY cell (never 0)."""
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["key", "name_fa", "kind", "group", "value", "unit", "status", "uncertainty", "uncertainty_unit", "relative_value",
                "relative_uncertainty", "confidence", "calibration_profile_id", "definition_version"])

    def cell(v):
        return "" if v is None else repr(float(v)) if isinstance(v, float) else v

    for m in doc["measurements"]:
        rel, unc = m.get("relative") or {}, m.get("uncertainty") or {}
        w.writerow([m["key"], m["name_fa"], m["kind"], m.get("group") or "", cell(m["value"]), m["unit"], m["status"],
                    cell(unc.get("value")), unc.get("unit") or "", cell(rel.get("value")), cell((rel.get("uncertainty") or {}).get("value")),
                    cell(m["confidence"]), m.get("calibration_profile_id") or "", m["definition_version"]])
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def export_package(scan_dir: Path | str, out_dir: Path | str, *, include_frames: Optional[bool] = None,
                   include_training: Optional[bool] = None, now: Optional[datetime] = None,
                   with_report: bool = True, with_csv: bool = True) -> ExportResult:
    """Build `<out_dir>/face_scan_<scan_id>_<yyyymmdd>.zip`. Raises ExportError / ConsentRequired (nothing is written)."""
    scan_dir, out_dir = Path(scan_dir), Path(out_dir)
    for rel in REQUIRED_FILES:
        if not (scan_dir / rel).is_file():
            raise ExportError("scan_incomplete", f"required file missing from the scan directory: {rel}")
    scan = read_json(scan_dir / "scan.json")
    measurements, calibration, quality = (read_json(scan_dir / n) for n in ("measurements.json", "calibration.json", "quality.json"))
    scan_id = scan["scan_id"]
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    consent = scan["consent"]["items"]

    entries: dict[str, bytes] = {}
    for rel in REQUIRED_FILES:
        entries[rel] = (scan_dir / rel).read_bytes()
    previews = {}
    for name in PREVIEW_NAMES:
        p = scan_dir / "preview" / name
        if p.is_file():
            previews[name] = p.read_bytes()
            entries[f"preview/{name}"] = previews[name]
    if not previews:
        raise ExportError("scan_incomplete", "no preview images in the scan directory")

    optional: list[dict] = []

    # ---- report.pdf (part of the standard package; absence must be explained) ----------------------------------
    if with_report:
        try:
            entries["report.pdf"] = build_report_pdf(scan=scan, measurements=measurements, quality=quality,
                                                     calibration=calibration, previews=previews)
        except (ReportError, OSError) as exc:
            optional.append({"name": "report_pdf", "paths": ["report.pdf"], "included": False,
                             "reason": f"report generation failed: {exc}", "requires_consent": None})
    else:
        optional.append({"name": "report_pdf", "paths": ["report.pdf"], "included": False,
                         "reason": "not requested by the caller", "requires_consent": None})

    # ---- measurements.csv ---------------------------------------------------------------------------------------
    if with_csv:
        entries["measurements.csv"] = measurements_csv(measurements)
        optional.append({"name": "measurements_csv", "paths": ["measurements.csv"], "included": True,
                         "reason": "supplementary flat table of measurements.json", "requires_consent": None})
    else:
        optional.append({"name": "measurements_csv", "paths": ["measurements.csv"], "included": False,
                         "reason": "not requested by the caller", "requires_consent": None})

    # ---- frames (separate consent: raw camera frames are face photographs) ---------------------------------------
    frame_files = sorted(p for p in (scan_dir / "frames").glob("*") if p.is_file()) if (scan_dir / "frames").is_dir() else []
    granted = bool(consent["store_frames"]["granted"])
    if include_frames and not granted:
        raise ConsentRequired("consent_required", "raw frames can only be exported with the separate store_frames consent")
    want = granted if include_frames is None else include_frames
    if want and frame_files:
        for p in frame_files:
            entries[f"frames/{p.name}"] = p.read_bytes()
        optional.append({"name": "frames", "paths": [f"frames/{p.name}" for p in frame_files], "included": True,
                         "reason": "store_frames consent granted and frames requested", "requires_consent": "store_frames"})
    else:
        why = ("store_frames consent not granted" if not granted else
               "no frames were stored for this scan" if not frame_files else "excluded by the caller")
        optional.append({"name": "frames", "paths": [], "included": False, "reason": why, "requires_consent": "store_frames"})

    # ---- training export (separate consent; only eligible records ship landmarks) --------------------------------------
    t_granted = bool(consent["training_export"]["granted"])
    if include_training and not t_granted:
        raise ConsentRequired("consent_required", "training data can only be exported with the separate training_export consent")
    t_want = t_granted if include_training is None else include_training
    rec_path = scan_dir / "training" / "training_record.json"
    if t_want and rec_path.is_file():
        rec = read_json(rec_path)
        if rec.get("eligible"):
            for rel in ("training/training_record.json", "training/landmarks_training.json"):
                if (scan_dir / rel).is_file():
                    entries[rel] = (scan_dir / rel).read_bytes()
            optional.append({"name": "training", "paths": [r for r in entries if r.startswith("training/")], "included": True,
                             "reason": "training_export consent granted; scan eligible", "requires_consent": "training_export"})
        else:
            optional.append({"name": "training", "paths": [], "included": False, "requires_consent": "training_export",
                             "reason": "training_export consent granted but the scan is not eligible: " + ", ".join(rec.get("ineligible_reasons", []))})
    else:
        why = ("training_export consent not granted" if not t_granted else "no training record for this scan"
               if not rec_path.is_file() else "excluded by the caller")
        optional.append({"name": "training", "paths": [], "included": False, "reason": why, "requires_consent": "training_export"})

    # ---- manifest -----------------------------------------------------------------------------------------------------
    files = []
    for rel in sorted(entries):
        role = ROLE_OF.get(rel) or ("preview" if rel.startswith("preview/") else "frame" if rel.startswith("frames/") else "training")
        files.append({"path": rel, "size": len(entries[rel]), "sha256": sha256_bytes(entries[rel]), "content_type": _ctype(rel),
                      "role": role, "schema": SCHEMA_OF.get(rel), "description": DESCRIPTION.get(rel, "")})
    manifest = {
        "schema_version": SCHEMA_VERSIONS["manifest"], "package_version": PACKAGE_VERSION, "scan_id": scan_id, "created_at": iso(now),
        "generator": {"name": APP_NAME, "version": APP_VERSION}, "checksum_algorithm": "sha256",
        "schema_versions": dict(SCHEMA_VERSIONS), "files": files, "optional_files": optional,
        "calibration_status": calibration["profile"]["status"], "synthetic": bool(scan["engine"]["synthetic"]),
        "contains": {"frames": any(r.startswith("frames/") for r in entries), "training_data": any(r.startswith("training/") for r in entries),
                     "report_pdf": "report.pdf" in entries},
        "notes": [
            "manifest.json is not listed in files[]: a file cannot contain its own SHA-256.",
            "Every coordinate carries coordinate_space and unit; see DATA_DICTIONARY.md.",
            "Millimetre values exist only when calibration_status is not 'not_calibrated'; relative values are ratios of face width.",
            "The mesh is an approximate landmark-based surface, not a photograph or a medical scan.",
            "Check integrity with validateScanPackage (independent of the exporter).",
        ],
    }
    manifest_bytes = dump_bytes(manifest)

    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"face_scan_{scan_id}_{now.strftime('%Y%m%d')}.zip"
    target = out_dir / name
    tmp = target.with_name(name + ".tmp")
    date_time = now.timetuple()[:6]
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel, data in [("manifest.json", manifest_bytes)] + [(f["path"], entries[f["path"]]) for f in files]:
            zi = zipfile.ZipInfo(rel, date_time=date_time)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zi.create_system = 3
            zf.writestr(zi, data)
    os.replace(tmp, target)
    blob = target.read_bytes()
    return ExportResult(path=target, filename=name, size=len(blob), sha256=hashlib.sha256(blob).hexdigest(),
                        manifest=manifest, files=["manifest.json"] + [f["path"] for f in files])


exportPackage = export_package            # camelCase alias named in the deliverables list (§35.3)


if __name__ == "__main__":                 # python -m app.export.export_package <scan_dir> <out_dir>
    import sys
    if len(sys.argv) != 3:
        sys.exit("usage: python -m app.export.export_package <scan_dir> <out_dir>")
    res = export_package(sys.argv[1], sys.argv[2])
    print(json.dumps({"path": str(res.path), "size": res.size, "sha256": res.sha256, "files": res.files}, indent=2))
