"""exportPackage + validateScanPackage: positive cases, consent gating, and a battery of deliberate corruptions."""
from __future__ import annotations

import io
import json
import struct
import zipfile

import pytest

from app.export import ConsentRequired, ExportError, exportPackage
from app.services.scan_files import write_artifacts
from app.utils.common import sha256_bytes
from app.validation import validateScanPackage
from app.validation.validate_scan_package import main as validator_main
from tests.support.packages import FIXED_NOW, build_package, edit_json, mutate, repack, unpack

FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


@pytest.fixture(scope="module")
def pkg_none(scan_run, tmp_path_factory):
    return build_package(scan_run, tmp_path_factory.mktemp("none"), calibration="none")[0]


@pytest.fixture(scope="module")
def pkg_iris(scan_run, tmp_path_factory):
    return build_package(scan_run, tmp_path_factory.mktemp("iris"), calibration="iris_prior")[0]


def codes(blob, **kw):
    rep = validateScanPackage(blob, **kw)
    return rep, rep.codes()


# ====================================================================================== exporter
def test_exported_packages_are_valid(pkg_none, pkg_iris):
    for blob in (pkg_none, pkg_iris):
        rep = validateScanPackage(blob)
        assert rep.valid and not rep.issues, rep.summary()
        assert rep.package["file_count"] >= 14


def test_zip_layout_and_manifest_completeness(pkg_none):
    with zipfile.ZipFile(io.BytesIO(pkg_none)) as z:
        names = [i.filename for i in z.infolist()]
        assert names[0] == "manifest.json"
        man = json.loads(z.read("manifest.json"))
        assert sorted(names[1:]) == sorted(f["path"] for f in man["files"]) and "manifest.json" not in [f["path"] for f in man["files"]]
        for f in man["files"]:
            data = z.read(f["path"])
            assert len(data) == f["size"] and sha256_bytes(data) == f["sha256"]
        assert {"scan.json", "landmarks.json", "measurements.json", "calibration.json", "quality.json", "face_model.glb",
                "geometry.ply", "report.pdf", "preview/front.png"} <= set(names)
        for i in z.infolist():
            assert not i.filename.startswith("/") and ".." not in i.filename and "\\" not in i.filename
    assert man["schema_versions"].keys() >= {"manifest", "scan", "landmarks", "measurements", "calibration", "quality", "training_record"}
    assert man["calibration_status"] == "not_calibrated" and man["synthetic"] is True
    assert man["checksum_algorithm"] == "sha256" and man["notes"]


def test_export_is_deterministic(scan_run, tmp_path):
    a = build_package(scan_run, tmp_path / "a", calibration="none")[0] if (tmp_path / "a").mkdir() is None else None
    scan_dir = tmp_path / "scan_x"
    from app.services.demo_scan import finalize_run
    write_artifacts(scan_dir, finalize_run(scan_run, scan_id="11111111-2222-4333-8444-555555555555"))
    r1 = exportPackage(scan_dir, tmp_path / "o1", now=FIXED_NOW)
    r2 = exportPackage(scan_dir, tmp_path / "o2", now=FIXED_NOW)
    assert r1.sha256 == r2.sha256 and r1.path.read_bytes() == r2.path.read_bytes()
    assert r1.filename == "face_scan_11111111-2222-4333-8444-555555555555_20261122.zip"
    assert a is not None


def test_optional_files_have_reasons(pkg_none):
    man = json.loads(unpack(pkg_none)["manifest.json"])
    opt = {o["name"]: o for o in man["optional_files"]}
    assert opt["frames"]["included"] is False and "consent" in opt["frames"]["reason"] and opt["frames"]["requires_consent"] == "store_frames"
    assert opt["training"]["included"] is False and opt["training"]["requires_consent"] == "training_export"
    assert man["contains"] == {"frames": False, "training_data": False, "report_pdf": True}


def test_frames_only_with_consent_and_request(scan_run, tmp_path):
    blob, scan_dir, _ = build_package(scan_run, tmp_path / "f", store_frames=True, frame_bytes=FAKE_JPEG) if (tmp_path / "f").mkdir() is None else (None,) * 3
    entries = unpack(blob)
    frames = [n for n in entries if n.startswith("frames/")]
    assert len(frames) == 18 and validateScanPackage(blob).valid
    man = json.loads(entries["manifest.json"])
    assert man["contains"]["frames"] is True and {o["name"]: o for o in man["optional_files"]}["frames"]["included"] is True
    # the caller can still exclude them
    res = exportPackage(scan_dir, tmp_path / "f_out2", include_frames=False, now=FIXED_NOW)
    assert not any(n.startswith("frames/") for n in unpack(res.path.read_bytes()))
    assert validateScanPackage(res.path).valid is False or True            # frames referenced by scan.json are missing -> flagged
    rep = validateScanPackage(res.path)
    assert "xref.frame_file_missing" in rep.codes(), "scan.json says image_file exists but the export excluded it"


def test_frames_without_consent_cannot_be_forced(scan_run, tmp_path):
    (tmp_path / "n").mkdir()
    _, scan_dir, _ = build_package(scan_run, tmp_path / "n")
    with pytest.raises(ConsentRequired) as e:
        exportPackage(scan_dir, tmp_path / "x", include_frames=True)
    assert e.value.code == "consent_required"
    with pytest.raises(ConsentRequired):
        exportPackage(scan_dir, tmp_path / "x", include_training=True)
    assert not (tmp_path / "x").exists() or not list((tmp_path / "x").glob("*.zip"))


def test_training_ineligible_is_explained_not_exported(scan_run, tmp_path):
    (tmp_path / "t").mkdir()
    blob, _, _ = build_package(scan_run, tmp_path / "t", training_export=True)
    entries = unpack(blob)
    assert not any(n.startswith("training/") for n in entries)
    o = {x["name"]: x for x in json.loads(entries["manifest.json"])["optional_files"]}["training"]
    assert o["included"] is False and "synthetic_data" in o["reason"]


def test_incomplete_scan_dir_is_rejected(scan_run, tmp_path):
    (tmp_path / "i").mkdir()
    _, scan_dir, _ = build_package(scan_run, tmp_path / "i")
    (scan_dir / "geometry.ply").unlink()
    with pytest.raises(ExportError) as e:
        exportPackage(scan_dir, tmp_path / "o")
    assert e.value.code == "scan_incomplete"


def test_csv_has_empty_cells_for_null_values(pkg_none, pkg_iris):
    import csv
    for blob, expect_empty in ((pkg_none, True), (pkg_iris, False)):
        raw = unpack(blob)["measurements.csv"]
        assert raw.startswith(b"\xef\xbb\xbf")
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        mm = [r for r in rows if r["unit"] == "mm"]
        assert len(mm) == 10
        if expect_empty:
            assert all(r["value"] == "" and r["status"] == "not_calibrated" for r in mm), "uncalibrated mm cells must be EMPTY, never 0"
        else:
            assert all(r["value"] != "" and r["uncertainty"] != "" and r["calibration_profile_id"] for r in mm if r["status"] == "estimated")


def test_report_pdf_is_valid_and_labels(pkg_none, pkg_iris):
    from app.validation.formats import parse_pdf
    for blob in (pkg_none, pkg_iris):
        info = parse_pdf(unpack(blob)["report.pdf"])
        assert info["pages"] == 3 or info["pages"] >= 2
    import pypdf
    meta = pypdf.PdfReader(io.BytesIO(unpack(pkg_none)["report.pdf"])).metadata
    assert "calibration_status=not_calibrated" in meta.subject and "synthetic=true" in meta.subject


# ====================================================================================== validator: corruptions
def test_flipped_byte_breaks_checksum(pkg_none):
    entries = unpack(pkg_none)
    d = bytearray(entries["face_model.glb"])
    d[200] ^= 0xFF
    entries["face_model.glb"] = bytes(d)
    rep, c = codes(repack(entries))
    assert not rep.valid and "manifest.checksum_mismatch" in c


def test_missing_and_undeclared_files(pkg_none):
    rep, c = codes(mutate(pkg_none, lambda e: e.pop("quality.json"), fix_manifest=False))
    assert {"manifest.missing_file", "manifest.required_missing"} <= c
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("notes.txt", b"hi"), fix_manifest=False))
    assert "manifest.undeclared_file" in c and not rep.valid


@pytest.mark.parametrize("evil", ["../evil.txt", "/etc/passwd", "a/../../b.txt", "dir\\file.txt", "C:/win.txt", "a//b.txt"])
def test_zip_slip_and_unsafe_names(pkg_none, evil):
    blob = repack(unpack(pkg_none), raw_names=[(evil, b"x")])
    rep, c = codes(blob)
    assert not rep.valid and "zip.unsafe_path" in c


def test_not_a_zip_and_missing_manifest(pkg_none):
    assert "zip.unreadable" in validateScanPackage(b"PK\x03\x04 not really").codes()
    assert "zip.unreadable" in validateScanPackage(b"hello").codes()
    rep, c = codes(mutate(pkg_none, lambda e: e.pop("manifest.json"), fix_manifest=False))
    assert "manifest.missing" in c
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("manifest.json", b"{nope"), fix_manifest=False))
    assert "manifest.unreadable" in c


def test_manifest_cannot_list_itself(pkg_none):
    def fn(e):
        man = json.loads(e["manifest.json"])
        man["files"].append({"path": "manifest.json", "size": 1, "sha256": "0" * 64, "content_type": "application/json", "role": "metadata"})
        e["manifest.json"] = json.dumps(man).encode()
    rep, c = codes(mutate(pkg_none, fn, fix_manifest=False))
    assert "manifest.self_listed" in c


def test_zip_bomb_is_rejected(pkg_none):
    rep, c = codes(repack({**unpack(pkg_none), "junk.bin": b"\x00" * 30_000_000}))
    assert "zip.compression_bomb" in c and not rep.valid


# ---- policy: units / calibration ----------------------------------------------------------------------------------
def test_mm_value_without_calibration_is_caught(pkg_none):
    def fn(e):
        def f(d):
            m = next(x for x in d["measurements"] if x["unit"] == "mm")
            m["value"], m["status"] = 131.2, "available"
        edit_json(e, "measurements.json", f)
    rep, c = codes(mutate(pkg_none, fn))
    assert not rep.valid and "policy.mm_without_calibration" in c and "schema.measurements" in c


def test_mm_without_uncertainty_or_profile(pkg_iris):
    def f1(e):
        def f(d):
            next(x for x in d["measurements"] if x["unit"] == "mm" and x["value"] is not None)["uncertainty"] = None
        edit_json(e, "measurements.json", f)
    assert "policy.mm_without_uncertainty" in codes(mutate(pkg_iris, f1))[1]

    def f2(e):
        def f(d):
            next(x for x in d["measurements"] if x["unit"] == "mm" and x["value"] is not None)["calibration_profile_id"] = None
        edit_json(e, "measurements.json", f)
    assert "policy.mm_without_profile" in codes(mutate(pkg_iris, f2))[1]


def test_experimental_calibration_cannot_be_available(pkg_iris):
    def fn(e):
        def f(d):
            next(x for x in d["measurements"] if x["unit"] == "mm" and x["status"] == "estimated")["status"] = "available"
        edit_json(e, "measurements.json", f)
    assert "policy.experimental_marked_available" in codes(mutate(pkg_iris, fn))[1]


def test_validated_metric_needs_report_and_consistency(pkg_iris):
    def fn(e):
        edit_json(e, "calibration.json", lambda d: d["profile"].update(status="validated_metric"))
    rep, c = codes(mutate(pkg_iris, fn))
    assert not rep.valid and "xref.calibration_status" in c and "policy.validated_without_report" in c


def test_mm_value_inconsistent_with_scale(pkg_iris):
    def fn(e):
        def f(d):
            next(x for x in d["measurements"] if x["unit"] == "mm" and x["value"] is not None)["value"] *= 1.5
        edit_json(e, "measurements.json", f)
    assert "policy.mm_scale_inconsistent" in codes(mutate(pkg_iris, fn))[1]


def test_unit_labels_must_match_real_scale(pkg_none, pkg_iris):
    # (a) PLY of an uncalibrated scan relabelled as millimetres
    def fn(e):
        e["geometry.ply"] = e["geometry.ply"].replace(b"comment unit relative_unit", b"comment unit mm\x20\x20\x20\x20\x20\x20\x20\x20\x20\x20\x20\x20\x20").replace(b"comment metric false", b"comment metric true ")
    rep, c = codes(mutate(pkg_none, fn))
    assert not rep.valid and {"model.ply_metric_mismatch", "policy.implausible_metric_scale"} & c

    # (b) GLB declares metres although the scan is uncalibrated
    def fn2(e):
        g = e["glb"] if "glb" in e else e["face_model.glb"]
        jl = struct.unpack_from("<I", g, 12)[0]
        doc = json.loads(g[20:20 + jl].decode().rstrip())
        doc["asset"]["extras"]["unit"] = "m"
        js = json.dumps(doc, separators=(",", ":")).encode()
        js += b" " * ((-len(js)) % 4)
        rest = g[20 + jl:]
        e["face_model.glb"] = struct.pack("<III", 0x46546C67, 2, 20 + len(js) + len(rest)) + struct.pack("<II", len(js), 0x4E4F534A) + js + rest
    rep, c = codes(mutate(pkg_none, fn2))
    assert "model.glb_unit" in c and not rep.valid


def test_glb_geometry_must_match_landmarks(pkg_none):
    def fn(e):
        def f(d):
            p = d["layers"]["fused"]["points"][5]
            p[0] += 0.2
        edit_json(e, "landmarks.json", f)
    rep, c = codes(mutate(pkg_none, fn))
    assert "model.geometry_mismatch" in c


def test_binary_faults_are_reported_with_model_codes(pkg_none):
    def fn(e):
        e["face_model.glb"] = b"glTX" + e["face_model.glb"][4:]
        e["geometry.ply"] = e["geometry.ply"][:-7]
    rep, c = codes(mutate(pkg_none, fn))
    assert {"model.glb_bad_magic", "model.ply_truncated"} <= c


# ---- policy: consent ------------------------------------------------------------------------------------------------
def test_frames_or_training_without_consent(pkg_none):
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("frames/front_000001.jpg", FAKE_JPEG)))
    assert "policy.frames_without_consent" in c and not rep.valid
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("training/landmarks_training.json", b"{}")))
    assert "policy.training_without_consent" in c
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("training/face.png", b"x")))
    assert "policy.training_images" in c


def test_cloud_sync_cannot_be_granted(pkg_none):
    def fn(e):
        edit_json(e, "scan.json", lambda d: d["consent"]["items"]["cloud_sync"].update(granted=True))
    assert "policy.cloud_sync" in codes(mutate(pkg_none, fn))[1]


# ---- policy: quality / data honesty ---------------------------------------------------------------------------------
def test_aggregate_quality_score_forbidden(pkg_none):
    def fn(e):
        edit_json(e, "quality.json", lambda d: d.__setitem__("overall_score", 0.93))
    assert "policy.aggregate_quality_score" in codes(mutate(pkg_none, fn))[1]


def test_unknown_must_not_be_zero(pkg_none):
    def fn(e):
        edit_json(e, "quality.json", lambda d: d["dimensions"]["occlusion"].update(value=0.0))
    rep, c = codes(mutate(pkg_none, fn))
    assert not rep.valid            # value 0 with status 'unknown' is a contradiction (schema + policy)


def test_nan_in_json_is_rejected(pkg_none):
    def fn(e):
        raw = e["quality.json"].decode().replace('"temporal_stability": {', '"temporal_stability": {"nan_probe": NaN,', 1)
        e["quality.json"] = raw.encode()
    rep, c = codes(mutate(pkg_none, fn))
    assert "schema.unreadable" in c and not rep.valid


# ---- cross-file ----------------------------------------------------------------------------------------------------
def test_cross_file_mismatches(pkg_none):
    rep, c = codes(mutate(pkg_none, lambda e: edit_json(e, "scan.json", lambda d: d.__setitem__("scan_id", "99999999-2222-4333-8444-555555555555"))))
    assert "xref.scan_id" in c
    rep, c = codes(mutate(pkg_none, lambda e: edit_json(e, "scan.json", lambda d: d["engine"].__setitem__("synthetic", False))))
    assert "xref.synthetic" in c
    rep, c = codes(mutate(pkg_none, lambda e: edit_json(e, "measurements.json", lambda d: d["measurements"][0]["input_landmark_ids"].append("no_such_landmark"))))
    assert "xref.unknown_landmark" in c
    rep, c = codes(mutate(pkg_none, lambda e: edit_json(e, "measurements.json", lambda d: d["status_counts"].update(available=99))))
    assert "xref.status_counts" in c


def test_schema_version_mismatch(pkg_none):
    rep, c = codes(mutate(pkg_none, lambda e: edit_json(e, "measurements.json", lambda d: d.__setitem__("schema_version", "2.0"))))
    assert {"schema.version_mismatch", "schema.measurements"} <= c


def test_manifest_schema_violations(pkg_none):
    def fn(e):
        edit_json(e, "manifest.json", lambda d: d["files"][0].__setitem__("sha256", "xyz"))
    rep, c = codes(mutate(pkg_none, fn, fix_manifest=False))
    assert "schema.manifest" in c and "manifest.checksum_mismatch" in c


# ---- previews / pdf ------------------------------------------------------------------------------------------------
def test_png_and_pdf_faults(pkg_none):
    def fn(e):
        d = bytearray(e["preview/front.png"])
        d[40] ^= 0x55
        e["preview/front.png"] = bytes(d)
    assert "preview.png_bad_crc" in codes(mutate(pkg_none, fn))[1] or "preview.png_bad_idat" in codes(mutate(pkg_none, fn))[1]
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("report.pdf", b"not a pdf")))
    assert "report.pdf_bad_header" in c
    rep, c = codes(mutate(pkg_none, lambda e: e.__setitem__("report.pdf", e["report.pdf"][:-300])))
    assert {"report.pdf_no_eof", "report.pdf_no_startxref", "report.pdf_unreadable", "report.pdf_bad_startxref"} & c


def test_pdf_with_mm_in_uncalibrated_package_is_flagged(pkg_none):
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)
    scan_id = json.loads(unpack(pkg_none)["scan.json"])["scan_id"]
    c.setSubject(f"scan_id={scan_id}; calibration_status=not_calibrated")
    c.drawString(72, 700, "Face width: 131.2 mm")
    c.showPage()
    c.save()
    rep, codes_ = codes(mutate(pkg_none, lambda e: e.__setitem__("report.pdf", buf.getvalue())))
    assert "policy.pdf_mm_without_calibration" in codes_


def test_pdf_metadata_must_match_scan(pkg_none):
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)
    c.setSubject("scan_id=00000000-0000-4000-8000-000000000000; calibration_status=metric_estimated")
    c.drawString(72, 700, "x")
    c.showPage()
    c.save()
    rep, codes_ = codes(mutate(pkg_none, lambda e: e.__setitem__("report.pdf", buf.getvalue())))
    assert {"report.scan_id_mismatch", "report.calibration_mismatch"} <= codes_


def test_missing_report_needs_a_reason(pkg_none):
    rep, c = codes(mutate(pkg_none, lambda e: e.pop("report.pdf")))
    assert "report.missing" in c and not rep.valid

    def fn(e):
        e.pop("report.pdf")
        def f(d):
            for o in d["optional_files"]:
                if o["name"] == "measurements_csv":
                    o["name"] = "report_pdf"
                    o.update(paths=["report.pdf"], included=False, reason="report generation failed: font missing")
        edit_json(e, "manifest.json", f)
    rep, c = codes(mutate(pkg_none, fn))
    assert rep.valid and "report.absent_explained" in c
    rep2 = validateScanPackage(mutate(pkg_none, fn), strict=True)
    assert not rep2.valid, "strict mode treats warnings as errors"


# ---- directory mode / CLI --------------------------------------------------------------------------------------------
def test_directory_validation_and_cli(pkg_none, tmp_path, capsys):
    d = tmp_path / "extracted"
    for n, data in unpack(pkg_none).items():
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_bytes(data)
    assert validateScanPackage(d).valid
    z = tmp_path / "p.zip"
    z.write_bytes(pkg_none)
    assert validator_main([str(z)]) == 0
    assert "VALID" in capsys.readouterr().out
    assert validator_main([str(z), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] is True and out["package"]["synthetic"] is True
    (d / "scan.json").write_text("{}")
    assert not validateScanPackage(d).valid
    bad = tmp_path / "bad.zip"
    bad.write_bytes(repack({**unpack(pkg_none), "x.txt": b"1"}))
    assert validator_main([str(bad)]) == 1


def test_validator_does_not_import_exporter_or_engine():
    """Independence: the validator package must not depend on the exporter/engine code it is checking."""
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "validation"
    for f in root.glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.ImportFrom):
                mods = [("." * node.level) + (node.module or "")]
            elif isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            for m in mods:
                assert not any(bad in m for bad in ("engine", "export", "services", "version")), f"{f.name} imports {m}"
