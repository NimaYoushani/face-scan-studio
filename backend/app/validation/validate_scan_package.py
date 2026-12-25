"""validateScanPackage - INDEPENDENT validator for a scan package (spec §30.2, §35).

Independent = it does not import the exporter, the engine or the app version module; it only knows the written
package format (docs/DATA_DICTIONARY.md, schemas/*.json, validation/formats.py). It can therefore disagree with the
exporter, which is the point.

    from app.validation import validateScanPackage
    report = validateScanPackage("face_scan_<id>_<date>.zip")
    report.valid, report.errors, report.warnings
    python -m app.validation package.zip [--json] [--strict] [--schemas DIR]       (run from backend/)

Check groups (every issue has a stable `code`):
  zip.*        archive safety: zip-slip / absolute / backslash paths, symlinks, duplicate names, bombs, CRC
  manifest.*   manifest.json present, schema-valid, lists exactly the files that exist, sizes + SHA-256 match
  schema.*     each JSON file against its JSON Schema, schema_version equals the manifest's
  xref.*       cross-file consistency (scan id, calibration status/profile, synthetic flag, mesh counts, ids)
  policy.*     the data-honesty rules: no mm without calibration, mm needs uncertainty + profile, labelled units,
               consent-gated content, no aggregate quality score, unknown != 0
  model.*      GLB / PLY structure and agreement with landmarks.json (+ unit labels vs real scale)
  preview.*    PNG structure;  report.* PDF structure and metadata
"""
from __future__ import annotations

import io
import json
import posixpath
import re
import stat
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

import numpy as np

from ..utils.common import sha256_bytes
from .formats import FormatError, parse_glb, parse_pdf, parse_ply, parse_png
from .schemas import FILE_SCHEMAS, SchemaSet, load_schemas

MAX_ENTRIES, MAX_TOTAL_BYTES, MAX_ENTRY_BYTES, MAX_RATIO = 2000, 512 * 2 ** 20, 256 * 2 ** 20, 200
REQUIRED_JSON = ("scan.json", "landmarks.json", "measurements.json", "calibration.json", "quality.json")
REQUIRED_BINARY = ("face_model.glb", "geometry.ply", "preview/front.png")
EXPECTED_PREVIEWS = ("preview/left.png", "preview/right.png", "preview/landmarks_front.png", "preview/model_3d.png")
FACE_WIDTH_MM = (90.0, 220.0)
ANCHORS = (234, 454)                                   # face-width landmark indices (documented in DATA_DICTIONARY)
EXT_TYPES = {".json": "application/json", ".glb": "model/gltf-binary", ".png": "image/png", ".jpg": "image/jpeg",
             ".pdf": "application/pdf", ".csv": "text/csv"}


@dataclass
class Issue:
    severity: str                       # error | warning
    code: str
    message: str
    file: Optional[str] = None
    path: Optional[str] = None

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class ValidationReport:
    issues: list[Issue] = field(default_factory=list)
    checked: dict[str, Any] = field(default_factory=dict)
    package: dict[str, Any] = field(default_factory=dict)
    strict: bool = False

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error" or (self.strict and i.severity == "warning")]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning" and not self.strict]

    @property
    def valid(self) -> bool:
        return not self.errors

    def codes(self) -> set[str]:
        return {i.code for i in self.issues}

    def add(self, severity: str, code: str, message: str, file: Optional[str] = None, path: Optional[str] = None) -> None:
        self.issues.append(Issue(severity, code, message, file, path))

    def as_dict(self) -> dict:
        return {"valid": self.valid, "error_count": len(self.errors), "warning_count": len(self.warnings),
                "issues": [i.as_dict() for i in self.issues], "checked": self.checked, "package": self.package}

    def summary(self) -> str:
        lines = [f"{'VALID' if self.valid else 'INVALID'} - {len(self.errors)} error(s), {len(self.warnings)} warning(s)"]
        for i in self.issues:
            where = f" [{i.file}{i.path or ''}]" if i.file else ""
            lines.append(f"  {i.severity.upper():7s} {i.code}{where}: {i.message}")
        return "\n".join(lines)


# ======================================================================================== package sources
class _Source:
    """Read-only access to the package's files, from a ZIP (bytes/path) or an extracted directory."""

    def names(self) -> list[str]: ...
    def read(self, name: str) -> bytes: ...


class _ZipSource(_Source):
    def __init__(self, zf: zipfile.ZipFile):
        self.zf = zf
        self._files = [i for i in zf.infolist() if not i.is_dir()]

    def names(self) -> list[str]:
        return [i.filename for i in self._files]

    def read(self, name: str) -> bytes:
        return self.zf.read(name)


class _DirSource(_Source):
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._names = sorted(str(p.relative_to(self.root)).replace("\\", "/") for p in self.root.rglob("*") if p.is_file())

    def names(self) -> list[str]:
        return self._names

    def read(self, name: str) -> bytes:
        return (self.root / name).read_bytes()


def _unsafe_name(name: str) -> Optional[str]:
    if not name or name.startswith("/") or name.startswith("\\") or re.match(r"^[A-Za-z]:", name):
        return "absolute path"
    if "\\" in name:
        return "backslash in path"
    if "\x00" in name:
        return "NUL in path"
    parts = name.split("/")
    if any(p in ("..", "") for p in parts[:-1]) or parts[-1] in ("..", "."):
        return "path traversal ('..' or empty segment)"
    if posixpath.normpath(name) != name:
        return "non-normalised path"
    return None


def _strict_json(data: bytes) -> Any:
    def bad(c):
        raise ValueError(f"non-standard JSON constant {c}")
    return json.loads(data.decode("utf-8"), parse_constant=bad)


# ======================================================================================== main entry
def validate_scan_package(source: Union[str, Path, bytes, bytearray], *, schemas_dir: Optional[Union[str, Path]] = None,
                          strict: bool = False) -> ValidationReport:
    rep = ValidationReport(strict=strict)
    try:
        schemas = load_schemas(str(schemas_dir) if schemas_dir else None)
    except Exception as exc:                                         # pragma: no cover - environment problem
        rep.add("error", "schema.unavailable", f"JSON schemas could not be loaded: {exc}")
        return rep

    zf: Optional[zipfile.ZipFile] = None
    try:
        if isinstance(source, (bytes, bytearray)):
            zf = zipfile.ZipFile(io.BytesIO(bytes(source)))
        else:
            p = Path(source)
            if p.is_dir():
                return _validate(_DirSource(p), rep, schemas, is_zip=False)
            zf = zipfile.ZipFile(p)
    except (zipfile.BadZipFile, OSError) as exc:
        rep.add("error", "zip.unreadable", f"not a readable ZIP archive: {exc}")
        return rep
    try:
        if not _check_zip(zf, rep):
            return rep
        return _validate(_ZipSource(zf), rep, schemas, is_zip=True)
    finally:
        zf.close()


def _check_zip(zf: zipfile.ZipFile, rep: ValidationReport) -> bool:
    infos = zf.infolist()
    rep.checked["zip_entries"] = len(infos)
    ok = True
    if len(infos) > MAX_ENTRIES:
        rep.add("error", "zip.too_many_entries", f"{len(infos)} entries (limit {MAX_ENTRIES})")
        return False
    total, seen = 0, set()
    for i in infos:
        name = i.filename
        why = _unsafe_name(name.rstrip("/") if i.is_dir() else name)
        if why:
            rep.add("error", "zip.unsafe_path", f"entry {name!r}: {why}", name)
            ok = False
        if name in seen:
            rep.add("error", "zip.duplicate_entry", f"duplicate entry {name!r}", name)
            ok = False
        seen.add(name)
        mode = (i.external_attr >> 16) & 0xFFFF
        if mode and stat.S_ISLNK(mode):
            rep.add("error", "zip.symlink", f"entry {name!r} is a symbolic link", name)
            ok = False
        if i.flag_bits & 0x1:
            rep.add("error", "zip.encrypted", f"entry {name!r} is encrypted", name)
            ok = False
        if i.file_size > MAX_ENTRY_BYTES:
            rep.add("error", "zip.entry_too_large", f"entry {name!r} is {i.file_size} bytes", name)
            ok = False
        if i.compress_size and i.file_size / max(i.compress_size, 1) > MAX_RATIO and i.file_size > 1_000_000:
            rep.add("error", "zip.compression_bomb", f"entry {name!r}: ratio {i.file_size // max(i.compress_size, 1)}:1", name)
            ok = False
        total += i.file_size
    if total > MAX_TOTAL_BYTES:
        rep.add("error", "zip.too_large", f"{total} bytes uncompressed (limit {MAX_TOTAL_BYTES})")
        ok = False
    if ok:
        bad = zf.testzip()
        if bad:
            rep.add("error", "zip.crc_error", f"CRC mismatch in {bad!r}", bad)
            ok = False
    rep.checked["uncompressed_bytes"] = total
    return ok


# ======================================================================================== the checks
def _validate(src: _Source, rep: ValidationReport, schemas: SchemaSet, *, is_zip: bool) -> ValidationReport:
    names = src.names()
    nameset = set(names)
    if not is_zip:
        for n in names:
            why = _unsafe_name(n)
            if why:
                rep.add("error", "zip.unsafe_path", f"{n!r}: {why}", n)
    cache: dict[str, bytes] = {}

    def get(n: str) -> bytes:
        if n not in cache:
            cache[n] = src.read(n)
        return cache[n]

    # ------------------------------------------------------------------------------ manifest
    if "manifest.json" not in nameset:
        rep.add("error", "manifest.missing", "manifest.json is missing")
        return rep
    try:
        manifest = _strict_json(get("manifest.json"))
    except Exception as exc:
        rep.add("error", "manifest.unreadable", f"manifest.json is not valid JSON: {exc}", "manifest.json")
        return rep
    for e in schemas.errors("manifest", manifest):
        rep.add("error", "schema.manifest", e["message"], "manifest.json", e["path"])
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        rep.add("error", "manifest.malformed", "manifest.files is not a list", "manifest.json")
        return rep

    listed: dict[str, dict] = {}
    for f in manifest["files"]:
        p = f.get("path") if isinstance(f, dict) else None
        if not isinstance(p, str):
            rep.add("error", "manifest.malformed", f"file entry without a path: {f!r}", "manifest.json")
            continue
        if p in listed:
            rep.add("error", "manifest.duplicate_path", f"{p!r} is listed twice", "manifest.json")
        why = _unsafe_name(p)
        if why:
            rep.add("error", "manifest.unsafe_path", f"{p!r}: {why}", "manifest.json")
        listed[p] = f
    if "manifest.json" in listed:
        rep.add("error", "manifest.self_listed", "manifest.json must not list itself", "manifest.json")
    for p in names:
        if p != "manifest.json" and p not in listed:
            rep.add("error", "manifest.undeclared_file", f"{p!r} is in the package but not in manifest.files", p)
    for p, f in listed.items():
        if p not in nameset:
            rep.add("error", "manifest.missing_file", f"{p!r} is listed in the manifest but not in the package", p)
            continue
        data = get(p)
        if len(data) != f.get("size"):
            rep.add("error", "manifest.size_mismatch", f"{p!r}: manifest says {f.get('size')} bytes, file has {len(data)}", p)
        if sha256_bytes(data) != f.get("sha256"):
            rep.add("error", "manifest.checksum_mismatch", f"{p!r}: SHA-256 does not match the manifest", p)
        want = EXT_TYPES.get(Path(p).suffix.lower())
        if want and f.get("content_type") != want:
            rep.add("warning", "manifest.content_type", f"{p!r}: content_type {f.get('content_type')!r}, expected {want!r}", p)
    rep.checked["files_hashed"] = len([p for p in listed if p in nameset])
    sv = manifest.get("schema_versions", {}) if isinstance(manifest.get("schema_versions"), dict) else {}
    supported = schemas.docs["common"]["$defs"]["schema_version"]["const"]
    for k, v in sv.items():
        if v != supported:
            rep.add("error", "schema.unsupported_version", f"schema_versions.{k} = {v!r}; this validator supports {supported!r}", "manifest.json")
    if manifest.get("schema_version") != supported:
        rep.add("error", "schema.unsupported_version", f"manifest schema_version {manifest.get('schema_version')!r}", "manifest.json")

    # ------------------------------------------------------------------------------ required files
    for p in REQUIRED_JSON + REQUIRED_BINARY:
        if p not in nameset:
            rep.add("error", "manifest.required_missing", f"required file {p!r} is missing", p)
    for p in EXPECTED_PREVIEWS:
        if p not in nameset:
            rep.add("warning", "preview.missing", f"{p!r} is missing", p)
    optional = {o.get("name"): o for o in manifest.get("optional_files", []) if isinstance(o, dict)}
    if "report.pdf" not in nameset:
        o = optional.get("report_pdf")
        if o and o.get("included") is False and o.get("reason"):
            rep.add("warning", "report.absent_explained", f"report.pdf absent: {o['reason']}", "report.pdf")
        else:
            rep.add("error", "report.missing", "report.pdf is missing and the manifest does not explain why", "report.pdf")

    # ------------------------------------------------------------------------------ JSON documents + schemas
    docs: dict[str, Any] = {}
    json_names = [p for p in names if p in FILE_SCHEMAS]
    for p in json_names:
        try:
            docs[p] = _strict_json(get(p))
        except Exception as exc:
            rep.add("error", "schema.unreadable", f"{p}: not strict JSON ({exc}) - NaN/Infinity are forbidden", p)
            continue
        for e in schemas.errors(FILE_SCHEMAS[p], docs[p]):
            rep.add("error", f"schema.{FILE_SCHEMAS[p]}", e["message"], p, e["path"])
        key = FILE_SCHEMAS[p]
        if isinstance(docs[p], dict) and key in sv and docs[p].get("schema_version") != sv[key]:
            rep.add("error", "schema.version_mismatch", f"{p}: schema_version {docs[p].get('schema_version')!r} != manifest {sv[key]!r}", p)
    for p in names:
        if p.endswith(".json") and p not in FILE_SCHEMAS and p != "manifest.json" and not p.startswith("training/"):
            rep.add("warning", "schema.unknown_json", f"{p!r} has no schema", p)
    scan, lmk = docs.get("scan.json"), docs.get("landmarks.json")
    meas, cal, qual = docs.get("measurements.json"), docs.get("calibration.json"), docs.get("quality.json")
    train = docs.get("training/training_record.json")

    _xref(rep, manifest, scan, lmk, meas, cal, qual, train)
    _policy(rep, manifest, scan, lmk, meas, cal, qual, train, names)

    # ------------------------------------------------------------------------------ binary files
    glb = ply = None
    if "face_model.glb" in nameset:
        try:
            glb = parse_glb(get("face_model.glb"))
        except FormatError as e:
            rep.add("error", f"model.{e.code}", e.message, "face_model.glb")
    if "geometry.ply" in nameset:
        try:
            ply = parse_ply(get("geometry.ply"))
        except FormatError as e:
            rep.add("error", f"model.{e.code}", e.message, "geometry.ply")
    _model(rep, scan, lmk, cal, glb, ply)
    for p in names:
        if p.startswith("preview/") and p.endswith(".png"):
            try:
                info = parse_png(get(p))
                if info["width"] < 64 or info["height"] < 64:
                    rep.add("error", "preview.too_small", f"{p}: {info['width']}x{info['height']}", p)
            except FormatError as e:
                rep.add("error", f"preview.{e.code}", e.message, p)
        elif p.startswith("preview/"):
            rep.add("error", "preview.not_png", f"{p!r} is not a .png preview", p)
    if "report.pdf" in nameset:
        _pdf(rep, get("report.pdf"), scan, cal)

    # ------------------------------------------------------------------------------ summary
    rep.package = {"scan_id": manifest.get("scan_id"), "package_version": manifest.get("package_version"),
                   "created_at": manifest.get("created_at"), "calibration_status": manifest.get("calibration_status"),
                   "synthetic": manifest.get("synthetic"), "file_count": len(names),
                   "generator": manifest.get("generator")}
    return rep


# ---------------------------------------------------------------------------------------------- xref
def _xref(rep, manifest, scan, lmk, meas, cal, qual, train) -> None:
    ids = {"manifest": manifest.get("scan_id")}
    for n, d in (("scan", scan), ("landmarks", lmk), ("quality", qual), ("training_record", train)):
        if isinstance(d, dict):
            ids[n] = d.get("scan_id")
    if len({str(v) for v in ids.values()}) > 1:
        rep.add("error", "xref.scan_id", f"scan_id differs between files: {ids}")
    statuses = {"manifest": manifest.get("calibration_status")}
    if isinstance(scan, dict):
        statuses["scan"] = (scan.get("calibration") or {}).get("status")
    if isinstance(meas, dict):
        statuses["measurements"] = meas.get("calibration_status")
    if isinstance(cal, dict):
        statuses["calibration"] = (cal.get("profile") or {}).get("status")
    if len({str(v) for v in statuses.values()}) > 1:
        rep.add("error", "xref.calibration_status", f"calibration status differs between files: {statuses}")
    pid = {}
    if isinstance(scan, dict):
        pid["scan"] = (scan.get("calibration") or {}).get("profile_id")
    if isinstance(meas, dict):
        pid["measurements"] = meas.get("calibration_profile_id")
    if isinstance(cal, dict):
        pid["calibration"] = (cal.get("profile") or {}).get("id")
    if len({str(v) for v in pid.values()}) > 1:
        rep.add("error", "xref.calibration_profile_id", f"calibration profile id differs between files: {pid}")
    if isinstance(scan, dict) and manifest.get("synthetic") is not (scan.get("engine") or {}).get("synthetic"):
        rep.add("error", "xref.synthetic", "manifest.synthetic differs from scan.json engine.synthetic")
    # ids referenced by measurements / derived landmarks must exist
    if isinstance(lmk, dict) and isinstance(meas, dict):
        try:
            layers = lmk["layers"]
            known = {e["id"] for e in layers["semantic"]} | {e["id"] for e in layers["derived"]}
            for m in meas["measurements"]:
                for ref in m.get("input_landmark_ids", []):
                    if ref not in known:
                        rep.add("error", "xref.unknown_landmark", f"measurement {m['key']!r} refers to unknown landmark {ref!r}", "measurements.json")
            sem = {e["id"] for e in layers["semantic"]}
            for e in layers["derived"]:
                for ref in e.get("input_landmark_ids", []):
                    if ref not in sem and ref not in known:
                        rep.add("error", "xref.unknown_landmark", f"derived landmark {e['id']!r} refers to unknown {ref!r}", "landmarks.json")
        except (KeyError, TypeError):
            pass
    if isinstance(meas, dict):
        try:
            counts: dict = {}
            for m in meas["measurements"]:
                counts[m["status"]] = counts.get(m["status"], 0) + 1
            if counts != meas.get("status_counts"):
                rep.add("error", "xref.status_counts", f"status_counts {meas.get('status_counts')} != counted {counts}", "measurements.json")
        except (KeyError, TypeError):
            pass
    if isinstance(scan, dict) and isinstance(lmk, dict):
        try:
            if len(lmk["layers"]["raw"]["frames"]) != len(scan["selected_frames"]):
                rep.add("error", "xref.frame_count", "landmarks.raw frame count != scan.selected_frames", "landmarks.json")
            if len(lmk["layers"]["fused"]["points"]) != scan["mesh"]["landmark_count"]:
                rep.add("error", "xref.landmark_count", "fused point count != scan.mesh.landmark_count", "landmarks.json")
        except (KeyError, TypeError):
            pass


# ---------------------------------------------------------------------------------------------- policy
def _policy(rep, manifest, scan, lmk, meas, cal, qual, train, names) -> None:
    status = (cal or {}).get("profile", {}).get("status") if isinstance(cal, dict) else manifest.get("calibration_status")
    metric = status not in (None, "not_calibrated")
    prof = (cal or {}).get("profile", {}) if isinstance(cal, dict) else {}
    scale = (prof.get("scale") or {}).get("mm_per_relative_unit") if prof else None

    if isinstance(meas, dict):
        for m in meas.get("measurements", []):
            k = m.get("key")
            if m.get("unit") == "mm":
                v = m.get("value")
                if v is not None and not metric:
                    rep.add("error", "policy.mm_without_calibration", f"{k}: millimetre value {v} in a scan without metric calibration", "measurements.json")
                if v is not None:
                    if not m.get("uncertainty"):
                        rep.add("error", "policy.mm_without_uncertainty", f"{k}: millimetre value without uncertainty", "measurements.json")
                    if not m.get("calibration_profile_id"):
                        rep.add("error", "policy.mm_without_profile", f"{k}: millimetre value without calibration_profile_id", "measurements.json")
                    if prof.get("experimental") and m.get("status") == "available":
                        rep.add("error", "policy.experimental_marked_available", f"{k}: experimental calibration cannot give status 'available'", "measurements.json")
                    rel = (m.get("relative") or {}).get("value")
                    if scale and rel is not None and abs(v - rel * scale) > 1e-3 * max(1.0, abs(v)):
                        rep.add("error", "policy.mm_scale_inconsistent", f"{k}: value {v} != relative {rel} x scale {scale}", "measurements.json")
            if m.get("status") in ("not_calibrated", "not_visible", "not_available", "failed_validation") and m.get("value") is not None:
                rep.add("error", "policy.value_with_empty_status", f"{k}: status {m['status']!r} but value {m['value']}", "measurements.json")
            conf = m.get("confidence")
            if conf is not None and not 0.0 <= conf <= 1.0:
                rep.add("error", "policy.confidence_range", f"{k}: confidence {conf} outside 0..1", "measurements.json")
    if isinstance(cal, dict) and prof.get("status") == "validated_metric" and not prof.get("validation_report_id"):
        rep.add("error", "policy.validated_without_report", "validated_metric requires validation_report_id", "calibration.json")
    if isinstance(qual, dict):
        def keys(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    yield k
                    yield from keys(v)
            elif isinstance(o, list):
                for v in o:
                    yield from keys(v)
        for k in set(keys(qual)):
            if any(b in k.lower() for b in ("overall", "aggregate", "total_score", "quality_score")):
                rep.add("error", "policy.aggregate_quality_score", f"quality.json contains an aggregate score key {k!r}", "quality.json")
        for k, d in (qual.get("dimensions") or {}).items():
            if isinstance(d, dict) and d.get("value") == 0 and d.get("status") == "unknown":
                rep.add("error", "policy.unknown_is_zero", f"dimension {k}: unknown must be null, not 0", "quality.json")
    if isinstance(lmk, dict):
        try:
            sig = lmk["layers"]["fused"]["sigma"]
            if any(s is not None and s < 0 for s in sig):
                rep.add("error", "policy.negative_sigma", "negative sigma in fused landmarks", "landmarks.json")
        except (KeyError, TypeError):
            pass
    # --- consent-gated content -----------------------------------------------------------------------------------
    items = ((scan or {}).get("consent") or {}).get("items") if isinstance(scan, dict) else None
    if items:
        frames = [n for n in names if n.startswith("frames/")]
        if frames and not items["store_frames"]["granted"]:
            rep.add("error", "policy.frames_without_consent", f"{len(frames)} raw frame(s) in the package but store_frames consent is not granted", "frames/")
        training = [n for n in names if n.startswith("training/")]
        if training and not items["training_export"]["granted"]:
            rep.add("error", "policy.training_without_consent", "training data present without training_export consent", "training/")
        if items["cloud_sync"]["granted"]:
            rep.add("error", "policy.cloud_sync", "cloud_sync cannot be granted in the local MVP", "scan.json")
        referenced = {f["image_file"] for f in scan.get("selected_frames", []) if f.get("image_file")}
        for r in referenced:
            if r not in names:
                rep.add("error", "xref.frame_file_missing", f"scan.json references {r!r} which is not in the package", "scan.json")
        for n in frames:
            if n not in referenced:
                rep.add("warning", "xref.frame_unreferenced", f"{n!r} is not referenced by scan.json", n)
        for n in names:
            if n.startswith("frames/") and not n.lower().endswith((".jpg", ".jpeg", ".png")):
                rep.add("error", "policy.frames_not_images", f"{n!r} in frames/ is not an image", n)
    training_files = [n for n in names if n.startswith("training/")]
    if any(n.lower().endswith((".jpg", ".jpeg", ".png")) for n in training_files):
        rep.add("error", "policy.training_images", "training/ must not contain images", "training/")
    if training_files and "training/training_record.json" not in names:
        rep.add("error", "policy.training_record_missing", "training data without training/training_record.json (provenance + consent record)", "training/")
    if isinstance(train, dict):
        if train.get("eligible") and isinstance(scan, dict) and (scan.get("engine") or {}).get("synthetic"):
            rep.add("error", "policy.synthetic_training", "synthetic data marked eligible for training", "training/training_record.json")


# ---------------------------------------------------------------------------------------------- models
def _model(rep, scan, lmk, cal, glb, ply) -> None:
    prof = (cal or {}).get("profile", {}) if isinstance(cal, dict) else {}
    metric = prof.get("status") not in (None, "not_calibrated")
    scale = (prof.get("scale") or {}).get("mm_per_relative_unit") if metric else None
    mesh = (scan or {}).get("mesh") if isinstance(scan, dict) else None
    fused = None
    if isinstance(lmk, dict):
        try:
            fused = np.asarray(lmk["layers"]["fused"]["points"], dtype=np.float64)
        except (KeyError, TypeError, ValueError):
            fused = None
    if glb is not None:
        ex = glb.get("extras") or {}
        for key in ("unit", "metric", "approximate", "coordinate_space"):
            if key not in ex:
                rep.add("error", "model.glb_extras_missing", f"asset.extras.{key} missing - the unit/scale must be declared", "face_model.glb")
        if ex.get("metric") is True and ex.get("unit") != "m":
            rep.add("error", "model.glb_unit", "GLB claims metric but its unit is not 'm'", "face_model.glb")
        if ex.get("metric") is False and ex.get("unit") != "relative_unit":
            rep.add("error", "model.glb_unit", "GLB is not metric but its unit is not 'relative_unit'", "face_model.glb")
        if bool(ex.get("metric")) != metric:
            rep.add("error", "model.glb_metric_mismatch", f"GLB extras.metric={ex.get('metric')} but calibration status is {prof.get('status')!r}", "face_model.glb")
        if ex.get("metric") and ex.get("calibration_profile_id") != prof.get("id"):
            rep.add("error", "model.glb_profile_mismatch", "GLB calibration_profile_id differs from calibration.json", "face_model.glb")
        pos = glb["positions"]
        if mesh and len(pos) != mesh["vertex_count"]:
            rep.add("error", "model.glb_vertex_count", f"GLB has {len(pos)} vertices, scan.json says {mesh['vertex_count']}", "face_model.glb")
        if mesh and len(glb["indices"]) != mesh["triangle_count"]:
            rep.add("error", "model.glb_triangle_count", f"GLB has {len(glb['indices'])} triangles, scan.json says {mesh['triangle_count']}", "face_model.glb")
        _scale_check(rep, "face_model.glb", pos, metric, 0.001 if metric else 1.0, scale)
        if fused is not None and len(fused) >= len(pos):
            k = (scale or 1.0) * (0.001 if metric else 1.0)
            _geom_match(rep, "face_model.glb", pos, fused[:len(pos)] * k, fused)
    if ply is not None:
        c = ply["comments"]
        for key in ("unit", "coordinate_space", "metric"):
            if key not in c:
                rep.add("error", "model.ply_comment_missing", f"PLY header comment '{key}' missing - unit/scale must be declared", "geometry.ply")
        if c.get("metric") == "true" and c.get("unit") != "mm":
            rep.add("error", "model.ply_unit", "PLY claims metric but unit is not 'mm'", "geometry.ply")
        if c.get("metric") == "false" and c.get("unit") != "relative_unit":
            rep.add("error", "model.ply_unit", "PLY is not metric but unit is not 'relative_unit'", "geometry.ply")
        if (c.get("metric") == "true") != metric:
            rep.add("error", "model.ply_metric_mismatch", f"PLY metric={c.get('metric')} but calibration status is {prof.get('status')!r}", "geometry.ply")
        if mesh and ply["vertex_count"] != mesh["landmark_count"]:
            rep.add("error", "model.ply_vertex_count", f"PLY has {ply['vertex_count']} vertices, scan.json landmark_count {mesh['landmark_count']}", "geometry.ply")
        if mesh and ply["face_count"] != mesh["triangle_count"]:
            rep.add("error", "model.ply_face_count", f"PLY has {ply['face_count']} faces, scan.json {mesh['triangle_count']}", "geometry.ply")
        _scale_check(rep, "geometry.ply", ply["positions"], metric, 1.0, scale)
        if fused is not None and len(fused) == ply["vertex_count"]:
            _geom_match(rep, "geometry.ply", ply["positions"], fused * (scale or 1.0), fused)
        conf = ply["vertices"]["confidence"] if "confidence" in ply["properties"] else None
        if conf is not None and not np.all((conf == -1.0) | ((conf >= 0) & (conf <= 1))):
            rep.add("error", "model.ply_confidence", "PLY confidence must be 0..1 or -1 (unknown)", "geometry.ply")
    if glb is not None and ply is not None:
        n = len(glb["positions"])
        k = 1000.0 if metric else 1.0
        if ply["vertex_count"] >= n and np.abs(glb["positions"] * k - ply["positions"][:n]).max() > 1e-3 * max(1.0, np.abs(ply["positions"][:n]).max()):
            rep.add("error", "model.glb_ply_mismatch", "GLB and PLY describe different geometry", "face_model.glb")


def _scale_check(rep, file, pos, metric, unit_to_mm, scale) -> None:
    """The unit label must agree with the real size: mm/m models need a human face width, relative models width 1."""
    if len(pos) <= max(ANCHORS):
        return
    width = float(np.linalg.norm(pos[ANCHORS[0]] - pos[ANCHORS[1]]))
    if metric:
        mm = width * (1000.0 if unit_to_mm == 0.001 else 1.0)
        if not FACE_WIDTH_MM[0] <= mm <= FACE_WIDTH_MM[1]:
            rep.add("error", "policy.implausible_metric_scale", f"labelled metric but face width is {mm:.1f} mm (plausible {FACE_WIDTH_MM[0]:.0f}-{FACE_WIDTH_MM[1]:.0f})", file)
    elif not 0.95 <= width <= 1.05:
        rep.add("error", "policy.relative_scale_inconsistent", f"labelled relative_unit but the face width is {width:.3f}, not 1.0", file)


def _geom_match(rep, file, got, want, fused) -> None:
    width = float(np.linalg.norm(fused[ANCHORS[0]] - fused[ANCHORS[1]])) if len(fused) > max(ANCHORS) else 1.0
    scale = max(float(np.linalg.norm(want[ANCHORS[0]] - want[ANCHORS[1]])), 1e-9) if len(want) > max(ANCHORS) else 1.0
    err = float(np.abs(got - want).max()) / scale
    if err > 1e-3:
        rep.add("error", "model.geometry_mismatch", f"{file} differs from landmarks.json fused geometry (max error {err:.4f} face widths)", file)


# ---------------------------------------------------------------------------------------------- pdf
def _pdf(rep, data: bytes, scan, cal) -> None:
    try:
        info = parse_pdf(data)
    except FormatError as e:
        rep.add("error", f"report.{e.code}", e.message, "report.pdf")
        return
    text = info.get("text")
    status = ((cal or {}).get("profile") or {}).get("status") if isinstance(cal, dict) else None
    if text is not None and status == "not_calibrated" and re.search(r"\d\s*mm\b", text):
        rep.add("error", "policy.pdf_mm_without_calibration", "report.pdf prints a millimetre value although the scan is not calibrated", "report.pdf")
    try:
        import pypdf
        meta = pypdf.PdfReader(io.BytesIO(data)).metadata
        subject = str(getattr(meta, "subject", "") or "")
        sid = (scan or {}).get("scan_id") if isinstance(scan, dict) else None
        if subject and sid and f"scan_id={sid}" not in subject:
            rep.add("error", "report.scan_id_mismatch", "report.pdf metadata refers to a different scan", "report.pdf")
        if subject and status and f"calibration_status={status}" not in subject:
            rep.add("error", "report.calibration_mismatch", "report.pdf metadata calibration status differs from calibration.json", "report.pdf")
    except ImportError:
        pass


validateScanPackage = validate_scan_package         # camelCase alias named in the deliverables list (§35.3)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="validateScanPackage", description="Validate a FaceScan Studio scan package (.zip or extracted folder).")
    ap.add_argument("package")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    ap.add_argument("--strict", action="store_true", help="treat warnings as errors")
    ap.add_argument("--schemas", help="directory with *.schema.json (default: the project's schemas/)")
    a = ap.parse_args(argv)
    rep = validate_scan_package(a.package, schemas_dir=a.schemas, strict=a.strict)
    print(json.dumps(rep.as_dict(), indent=2, ensure_ascii=False) if a.json else rep.summary())
    return 0 if rep.valid else 1


if __name__ == "__main__":
    sys.exit(main())
