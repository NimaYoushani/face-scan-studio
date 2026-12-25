"""GLB / PLY / PNG writers checked with the INDEPENDENT readers in app.validation.formats (+ corruption tests)."""
from __future__ import annotations

import struct

import numpy as np
import pytest

from app.engine import landmark_map as lm
from app.engine.coordinate_transform import euler_to_rotation
from app.engine.model_export import build_mesh_arrays, confidence_colors, glb_bytes, glb_extras, ply_bytes
from app.engine.previews import make_previews, rotate_for_view
from app.validation.formats import FormatError, parse_glb, parse_ply, parse_png


# ------------------------------------------------------------------------------------------------ GLB
def test_glb_roundtrip_uncalibrated(artifacts_none, fused_model):
    g = parse_glb(artifacts_none.glb)
    n = lm.MESH_VERTEX_COUNT
    assert g["positions"].shape == (n, 3) and g["indices"].shape == (len(lm.TRIANGLES), 3)
    assert np.allclose(g["positions"], fused_model.points[:n].astype(np.float32), atol=1e-6)
    assert np.array_equal(g["indices"], lm.TRIANGLES)
    ex = g["extras"]
    assert ex["metric"] is False and ex["unit"] == "relative_unit" and ex["approximate"] is True
    assert ex["synthetic"] is True and ex["coordinate_space"] == "face_local_3d"
    assert "NOT metric" in ex["unit_note"]
    width = g["positions"][454, 0] - g["positions"][234, 0]
    assert width == pytest.approx(1.0, abs=1e-3), "uncalibrated GLB must be in relative units (face width 1), not metres"


def test_glb_calibrated_is_in_metres(artifacts_iris, artifacts_none):
    g = parse_glb(artifacts_iris.glb)
    ex = g["extras"]
    assert ex["metric"] is True and ex["unit"] == "m" and ex["calibration_profile_id"]
    assert ex["calibration_status"] == "metric_estimated"
    width_m = float(np.linalg.norm(g["positions"][454] - g["positions"][234]))
    assert 0.10 < width_m < 0.17, "face width should be ~0.13 m, i.e. metres, not mm and not 1.0"
    ply = parse_ply(artifacts_iris.ply)
    width_mm = float(np.linalg.norm(ply["positions"][454] - ply["positions"][234]))
    assert width_mm == pytest.approx(width_m * 1000.0, rel=1e-4)


def test_glb_winding_is_counter_clockwise_from_front(artifacts_none):
    g = parse_glb(artifacts_none.glb)
    P, T = g["positions"].astype(np.float64), g["indices"]
    fn = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    assert (fn[:, 2] > 0).mean() > 0.88, "front-facing triangles must have normals toward +Z (CCW winding)"
    assert fn[:, 2].sum() > 0


def test_glb_normals_and_colors(artifacts_none):
    g = parse_glb(artifacts_none.glb)
    assert np.allclose(np.linalg.norm(g["normals"], axis=1), 1.0, atol=1e-3)
    c = g["colors"]
    assert c.shape == (lm.MESH_VERTEX_COUNT, 4) and c.min() >= 0 and c.max() <= 1.0 + 1e-9
    assert np.allclose(c[:, 3], 1.0)


def test_glb_axes_match_documented_convention(artifacts_none):
    """+X = subject's left, +Y up, +Z forward (glTF-native, right-handed)."""
    P = parse_glb(artifacts_none.glb)["positions"]
    assert P[lm.SEMANTIC["left_face_edge"], 0] > P[lm.SEMANTIC["right_face_edge"], 0]
    assert P[lm.SEMANTIC["forehead_top"], 1] > P[lm.SEMANTIC["chin_bottom"], 1]
    assert P[lm.SEMANTIC["nose_tip"], 2] > P[lm.SEMANTIC["right_face_edge"], 2]


@pytest.mark.parametrize("mutate,code", [
    (lambda b: b"glTX" + b[4:], "glb_bad_magic"),
    (lambda b: b[:4] + struct.pack("<I", 1) + b[8:], "glb_bad_version"),
    (lambda b: b[:8] + struct.pack("<I", len(b) + 4) + b[12:], "glb_length_mismatch"),
    (lambda b: b[:-8], "glb_length_mismatch"),
    (lambda b: b[:12] + struct.pack("<I", 7) + b[16:], "glb_chunk_unaligned"),
    (lambda b: b[:16] + struct.pack("<I", 0x004E4942) + b[20:], "glb_first_chunk_not_json"),
    (lambda b: b[:20] + b"#" + b[21:], "glb_bad_json"),
])
def test_glb_corruption_is_detected(artifacts_none, mutate, code):
    with pytest.raises(FormatError) as ei:
        parse_glb(mutate(artifacts_none.glb))
    assert ei.value.code == code


def _rebuild_glb(doc_patch, glb: bytes) -> bytes:
    """Decode the JSON chunk, patch it, re-pack (keeps lengths consistent so only the semantic fault remains)."""
    import json
    jl, _ = struct.unpack_from("<II", glb, 12)
    doc = json.loads(glb[20:20 + jl].decode().rstrip())
    doc_patch(doc)
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    bin_part = glb[20 + jl:]
    return struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + len(bin_part)) + struct.pack("<II", len(js), 0x4E4F534A) + js + bin_part


def test_glb_semantic_faults(artifacts_none):
    g = artifacts_none.glb

    def no_minmax(d):
        del d["accessors"][0]["min"]
    with pytest.raises(FormatError) as e:
        parse_glb(_rebuild_glb(no_minmax, g))
    assert e.value.code == "glb_no_bounds"

    def bad_minmax(d):
        d["accessors"][0]["max"][0] += 5
    with pytest.raises(FormatError) as e:
        parse_glb(_rebuild_glb(bad_minmax, g))
    assert e.value.code == "glb_bounds_mismatch"

    def big_count(d):
        d["accessors"][3]["count"] += 3000
    with pytest.raises(FormatError) as e:
        parse_glb(_rebuild_glb(big_count, g))
    assert e.value.code == "glb_accessor_overrun"

    def bad_asset(d):
        d["asset"]["version"] = "1.0"
    with pytest.raises(FormatError) as e:
        parse_glb(_rebuild_glb(bad_asset, g))
    assert e.value.code == "glb_bad_asset"


def test_glb_index_out_of_range_detected():
    pts = np.zeros((lm.MESH_VERTEX_COUNT + 10, 3)) + np.arange(lm.MESH_VERTEX_COUNT + 10)[:, None] * 0.001
    mesh = build_mesh_arrays(pts, np.full(len(pts), 0.9))
    mesh.indices[0, 0] = lm.MESH_VERTEX_COUNT + 3
    blob = glb_bytes(mesh, extras=glb_extras(scan_id="x", metric=False, calibration_profile_id=None, synthetic=True,
                                             calibration_status="not_calibrated"))
    with pytest.raises(FormatError) as e:
        parse_glb(blob)
    assert e.value.code == "glb_index_out_of_range"


# ------------------------------------------------------------------------------------------------ PLY
def test_ply_roundtrip(artifacts_none, fused_model):
    p = parse_ply(artifacts_none.ply)
    assert p["vertex_count"] == fused_model.n_points and p["face_count"] == len(lm.TRIANGLES)
    assert np.allclose(p["positions"], fused_model.points.astype(np.float32), atol=1e-6)
    c = p["comments"]
    assert c["unit"] == "relative_unit" and c["metric"] == "false" and c["coordinate_space"] == "face_local_3d"
    assert c["approximate"] == "true" and c["synthetic"] == "true"
    conf = p["vertices"]["confidence"]
    known = ~np.isnan(fused_model.confidence)
    assert np.allclose(conf[known], fused_model.confidence[known], atol=1e-6)
    assert np.all(conf[~known] == -1.0), "unknown confidence is encoded as -1, never as 0 or 1"
    assert np.all(p["faces"] < p["vertex_count"])


def test_ply_unit_comment_matches_calibration(artifacts_iris):
    c = parse_ply(artifacts_iris.ply)["comments"]
    assert c["unit"] == "mm" and c["metric"] == "true"


@pytest.mark.parametrize("mutate,code", [
    (lambda b: b"plx" + b[3:], "ply_bad_magic"),
    (lambda b: b.replace(b"binary_little_endian", b"binary_big_endian   "), "ply_bad_format"),
    (lambda b: b + b"\x00", "ply_trailing_bytes"),
    (lambda b: b[:-5], "ply_truncated"),
    (lambda b: b.replace(b"end_header\n", b"end_hdr____\n"), "ply_no_header_end"),
])
def test_ply_corruption_is_detected(artifacts_none, mutate, code):
    with pytest.raises(FormatError) as e:
        parse_ply(mutate(artifacts_none.ply))
    assert e.value.code == code


def test_ply_nan_vertex_detected(artifacts_none):
    data = bytearray(artifacts_none.ply)
    off = data.find(b"end_header\n") + len(b"end_header\n")
    data[off:off + 4] = struct.pack("<f", float("nan"))
    with pytest.raises(FormatError) as e:
        parse_ply(bytes(data))
    assert e.value.code == "ply_nonfinite"


# ------------------------------------------------------------------------------------------------ colours
def test_confidence_colors_unknown_is_grey_and_distinct():
    rgb = confidence_colors(np.array([1.0, 0.0, np.nan, 0.5]))
    assert tuple(rgb[2]) == (160, 160, 160)
    assert tuple(rgb[0]) != tuple(rgb[1]) and tuple(rgb[2]) not in (tuple(rgb[0]), tuple(rgb[1]))


# ------------------------------------------------------------------------------------------------ previews
def test_previews_are_valid_png_and_not_blank(artifacts_none):
    assert set(artifacts_none.previews) == {"front.png", "left.png", "right.png", "landmarks_front.png", "model_3d.png"}
    import cv2
    imgs = {}
    for name, blob in artifacts_none.previews.items():
        info = parse_png(blob)
        assert (info["width"], info["height"]) == (640, 800)
        im = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_COLOR)
        assert im is not None
        imgs[name] = im
        non_bg = (np.abs(im.astype(int) - np.array([245, 245, 243])).sum(axis=2) > 30).mean()
        assert non_bg > 0.05, f"{name} looks blank"
    assert not np.array_equal(imgs["left.png"], imgs["right.png"])
    assert not np.array_equal(imgs["front.png"], imgs["left.png"])


def test_preview_view_names_say_which_side_is_visible(fused_model):
    """left.png must show the subject's LEFT side: the nose swings to the viewer's left and +X edge comes forward."""
    S = lm.SEMANTIC
    Vr = rotate_for_view(fused_model.points, -35.0)
    assert Vr[S["nose_tip"], 0] < Vr[S["right_face_edge"], 0] + 0.5            # sanity: finite
    assert Vr[S["nose_tip"], 0] < 0, "yaw -35: nose moves to the subject's right = viewer's left"
    assert Vr[S["left_face_edge"], 2] > Vr[S["right_face_edge"], 2], "left cheek must come toward the camera"
    Vr2 = rotate_for_view(fused_model.points, +35.0)
    assert Vr2[S["right_face_edge"], 2] > Vr2[S["left_face_edge"], 2]
    R = euler_to_rotation(-35, 0, 0)
    assert np.allclose(R @ np.array([0, 0, 1.0]), [-np.sin(np.deg2rad(35)), 0, np.cos(np.deg2rad(35))], atol=1e-9)


def test_previews_deterministic(fused_model):
    a = make_previews(fused_model.points, fused_model.confidence, synthetic=True)
    b = make_previews(fused_model.points, fused_model.confidence, synthetic=True)
    assert a.keys() == b.keys() and all(a[k] == b[k] for k in a)
