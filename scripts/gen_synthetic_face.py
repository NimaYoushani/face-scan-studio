#!/usr/bin/env python3
"""Generate backend/app/data/synthetic_face_v1.json  (SYNTHETIC test geometry, not a real person).

The real MediaPipe canonical face model is not available offline, so for tests, demo mode and the
sample packages we build a plausible *parametric* head:

  1. Pin the mesh boundary loops (face oval, eye holes, inner lips) and a few semantic points on
     hand-written anthropometric-ish 2D positions (mm).
  2. Solve a harmonic (uniform-Laplacian) embedding for all other mesh vertices, using the REAL
     MediaPipe tessellation topology, so every index keeps sensible neighbours.
  3. Lift (u, v) to 3D with a smooth height field (dome + nose + lips + chin + eye sockets ...).

Output frame = `face_local_3d` of the data dictionary:
  right-handed, +X = subject's anatomical LEFT (= viewer's right), +Y = up, +Z = forward (out of the face).
Units: millimetres (synthetic ground truth - only meaningful inside the synthetic fixture).

Usage: python scripts/gen_synthetic_face.py [--png out.png]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TOPO = ROOT / "backend" / "app" / "data" / "face_topology.json"
OUT = ROOT / "backend" / "app" / "data" / "synthetic_face_v1.json"

EYE_CU = 31.5      # half inter-pupillary distance
EYE_V = 20.0
MOUTH_V = -57.0


def build_uv(topo) -> tuple[np.ndarray, np.ndarray]:
    N = 468
    uv = np.full((N, 2), np.nan)
    pinned = np.zeros(N, bool)

    def pin(i, u, v):
        uv[i] = (u, v)
        pinned[i] = True

    loops, chains = topo["loops"], topo["chains"]

    # --- face oval ---------------------------------------------------------------------------
    oval = loops["face_oval"]            # pos0=10 (top), pos8=454 (viewer right), pos18=152, pos28=234
    n = len(oval)
    anchors = [(0, 90.0), (8, 0.0), (18, -90.0), (28, -180.0), (36, -270.0)]
    for k in range(n):
        for (k0, a0), (k1, a1) in zip(anchors[:-1], anchors[1:]):
            if k0 <= k <= k1:
                theta = np.deg2rad(a0 + (a1 - a0) * (k - k0) / (k1 - k0))
                break
        s, c = np.sin(theta), np.cos(theta)
        if s >= 0:
            u, v = 68.0 * c * (1 - 0.05 * s), 90.0 * s
        else:
            taper = 1 - 0.52 * (abs(s) ** 1.6)
            u, v = 70.0 * c * taper, 100.0 * s
        pin(oval[k], u, v)

    # --- eyes (loop: corner, 7 upper-lid pts, corner, 7 lower-lid pts) -----------------------------
    for side, sign in (("right_eye", -1), ("left_eye", +1)):
        loop = loops[side]
        cu = sign * EYE_CU
        outer_u, inner_u = cu + sign * 15.0, cu - sign * 15.0
        pin(loop[0], outer_u, EYE_V)
        pin(loop[8], inner_u, EYE_V)
        for j in range(1, 8):
            t = j / 8.0
            u = outer_u + (inner_u - outer_u) * t
            pin(loop[j], u, EYE_V + 6.0 * np.sin(np.pi * t))          # upper lid
            pin(loop[8 + j], inner_u + (outer_u - inner_u) * t,
                EYE_V - 3.5 * np.sin(np.pi * t))                      # lower lid

    # --- eyebrows ----------------------------------------------------------------------------------
    for side, sign in (("right", -1), ("left", +1)):
        up, low = chains[f"{side}_brow_upper"], chains[f"{side}_brow_lower"]
        for j in range(5):
            t = j / 4.0
            v_up = 36.0 + 10.0 * np.sin(np.pi * (0.15 + 0.75 * t))
            pin(up[j], sign * (55.0 - 47.0 * t), v_up)
            pin(low[j], sign * (52.0 - 42.0 * t), v_up - 6.5)

    # --- lips ---------------------------------------------------------------------------------------
    for name, half_w, a_up, a_low in (("lips_outer", 25.0, 8.0, 12.0), ("lips_inner", 22.0, 1.8, 2.2)):
        loop = loops[name]
        for k in range(20):
            if k <= 10:
                t = k / 10.0
                pin(loop[k], -half_w + 2 * half_w * t, MOUTH_V + a_up * np.sin(np.pi * t))
            else:
                t = (k - 10) / 10.0           # 0 at left corner -> 1 back at right corner
                pin(loop[k], half_w - 2 * half_w * t, MOUTH_V - a_low * np.sin(np.pi * t))

    # --- nose midline and alae ---------------------------------------------------------------------
    for idx, v in ((168, 27), (6, 17), (197, 6), (195, -4), (5, -13), (4, -20), (1, -25), (2, -34)):
        pin(idx, 0.0, float(v))
    pin(129, -17.5, -28.0); pin(358, 17.5, -28.0)
    pin(98, -13.0, -33.0);  pin(327, 13.0, -33.0)

    return uv, pinned


def harmonic(uv: np.ndarray, pinned: np.ndarray, tris: np.ndarray) -> np.ndarray:
    N = len(uv)
    A = np.zeros((N, N))
    for a, b, c in tris:
        for x, y in ((a, b), (b, c), (c, a)):
            A[x, y] = A[y, x] = -1.0
    A[np.diag_indices(N)] = -A.sum(axis=1)
    free = ~pinned
    out = uv.copy()
    rhs = -A[np.ix_(free, pinned)] @ uv[pinned]
    out[free] = np.linalg.solve(A[np.ix_(free, free)], rhs)
    return out


def unfold(uv_h: np.ndarray, pinned: np.ndarray, tris: np.ndarray,
           delta: float = 2.0, lam: float = 0.02) -> np.ndarray:
    """Remove folded triangles left by the harmonic map (corners of eyes/mouth/brows/alae).

    Minimises  sum_t max(0, delta - 2A_t)^2 + lam * |v - v_harmonic|^2  over the free vertices
    (L-BFGS, needs scipy: dev-time only, the committed JSON is what the runtime uses).
    """
    from scipy.optimize import minimize

    free = np.where(~pinned)[0]

    def fun(x):
        uv = uv_h.copy()
        uv[free] = x.reshape(-1, 2)
        a, b, c = (uv[tris[:, i]] for i in range(3))
        s = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
        viol = np.maximum(0.0, delta - s)
        energy = (viol ** 2).sum() + lam * ((uv[free] - uv_h[free]) ** 2).sum()
        grad = np.zeros_like(uv)
        w = -2.0 * viol
        np.add.at(grad, tris[:, 0], np.column_stack([b[:, 1] - c[:, 1], c[:, 0] - b[:, 0]]) * w[:, None])
        np.add.at(grad, tris[:, 1], np.column_stack([c[:, 1] - a[:, 1], -(c[:, 0] - a[:, 0])]) * w[:, None])
        np.add.at(grad, tris[:, 2], np.column_stack([-(b[:, 1] - a[:, 1]), b[:, 0] - a[:, 0]]) * w[:, None])
        grad[free] += 2.0 * lam * (uv[free] - uv_h[free])
        return energy, grad[free].ravel()

    res = minimize(fun, uv_h[free].ravel(), jac=True, method="L-BFGS-B",
                   options={"maxiter": 3000, "maxfun": 6000})
    out = uv_h.copy()
    out[free] = res.x.reshape(-1, 2)
    return out


def height(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    au = np.abs(u)
    r2 = (u / 84.0) ** 2 + (v / 118.0) ** 2
    z = 70.0 * np.sqrt(np.clip(1 - r2, 0, None))
    prof_v = [-40, -34, -30, -25, -20, -13, -4, 6, 17, 27, 40]
    prof_a = [0, 11, 20, 27, 25, 22, 18, 14, 9, 5, 0]
    nose_a = np.interp(v, prof_v, prof_a)
    nose_w = np.interp(v, [-40, -34, -28, -20, 0, 17, 30], [20, 19, 17, 11, 8, 7, 10])
    z += nose_a * np.exp(-((u / nose_w) ** 2))
    z -= 5.0 * np.exp(-(((au - EYE_CU) / 18.0) ** 2 + ((v - EYE_V) / 12.0) ** 2))      # eye sockets
    z += 4.0 * np.exp(-(((au - 30.0) / 28.0) ** 2 + ((v - 38.0) / 7.0) ** 2))           # brow ridge
    z += 3.0 * np.exp(-(((au - 48.0) / 14.0) ** 2 + ((v + 5.0) / 16.0) ** 2))           # cheekbones
    z += 7.0 * np.exp(-((u / 24.0) ** 2 + ((v - MOUTH_V - 1.0) / 10.0) ** 2))           # lips
    z += 6.0 * np.exp(-((u / 20.0) ** 2 + ((v + 90.0) / 12.0) ** 2))                    # chin
    return z


def signed_area2(uv: np.ndarray, tris: np.ndarray) -> np.ndarray:
    a, b, c = (uv[tris[:, i]] for i in range(3))
    return (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--png", help="optional preview image")
    args = ap.parse_args()

    topo = json.loads(TOPO.read_text())
    tris = np.array(topo["triangles"], dtype=int)
    uv, pinned = build_uv(topo)
    uv_h = harmonic(uv, pinned, tris)
    print("harmonic map: folded triangles =", int((signed_area2(uv_h, tris) <= 0).sum()))
    uv = unfold(uv_h, pinned, tris)

    area = signed_area2(uv, tris)
    pos, neg = int((area > 0).sum()), int((area <= 0).sum())
    print(f"triangles: +{pos} / -{neg}   (positive = counter-clockwise seen from +Z)")
    assert neg == 0, "unfolding failed: synthetic mesh still has folded triangles"

    z = height(uv[:, 0], uv[:, 1])
    pts = np.column_stack([uv, z])
    pts -= np.array([0.0, 0.0, z.mean()])
    pts = np.round(pts, 3)

    # Orientation of the published triangle list: make every triangle CCW seen from +Z
    flip = neg > pos
    if flip:
        tris_out = tris[:, [0, 2, 1]]
    else:
        tris_out = tris
    area_out = signed_area2(uv, tris_out)
    print("flipped triangle list:", flip, "-> remaining non-CCW triangles:", int((area_out <= 0).sum()))

    data = {
        "name": "synthetic_face_v1",
        "synthetic": True,
        "coordinate_space": "face_local_3d",
        "axes": "X=subject_left(viewer_right) Y=up Z=forward, right-handed",
        "unit": "mm",
        "note": "Parametric synthetic geometry for tests/demo. Not a real person, not MediaPipe's canonical model.",
        "points_mm": pts.tolist(),
        "triangles_ccw_from_front": tris_out.tolist(),
    }
    OUT.write_text(json.dumps(data, separators=(",", ":")))
    print("wrote", OUT.relative_to(ROOT), OUT.stat().st_size, "B")

    # quick anthropometry report
    def d(a, b): return float(np.linalg.norm(pts[a] - pts[b]))
    print("face_width 234-454:", round(d(234, 454), 1), "| face_height 10-152:", round(d(10, 152), 1),
          "| mouth 61-291:", round(d(61, 291), 1), "| nose alar 129-358:", round(d(129, 358), 1),
          "| intercanthal 133-362:", round(d(133, 362), 1), "| outer canthal 33-263:", round(d(33, 263), 1))
    print("z range:", float(pts[:, 2].min()), float(pts[:, 2].max()), "| nose tip z:", float(pts[1, 2]))

    if args.png:
        import cv2
        S = 4.0
        W, H = 760, 900
        img = np.full((H, W, 3), 245, np.uint8)
        cx, cy = W // 2, int(H * 0.52)
        for t, ar in zip(tris_out, area_out):
            p = np.array([[cx + uv[i, 0] * S, cy - uv[i, 1] * S] for i in t], np.int32)
            shade = int(np.clip(150 + (pts[t, 2].mean()) * 1.1, 60, 235))
            col = (shade, shade, shade) if ar > 0 else (60, 60, 255)
            cv2.fillConvexPoly(img, p, col)
            cv2.polylines(img, [p], True, (120, 120, 120), 1, cv2.LINE_AA)
        for idx, name in ((1, "1"), (33, "33"), (263, "263"), (61, "61"), (291, "291"), (234, "234"),
                          (454, "454"), (10, "10"), (152, "152"), (129, "129"), (358, "358"), (168, "168")):
            cv2.circle(img, (int(cx + uv[idx, 0] * S), int(cy - uv[idx, 1] * S)), 4, (0, 120, 255), -1)
            cv2.putText(img, name, (int(cx + uv[idx, 0] * S) + 5, int(cy - uv[idx, 1] * S) - 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 0, 0), 1, cv2.LINE_AA)
        cv2.imwrite(args.png, img)
        print("preview:", args.png)


if __name__ == "__main__":
    main()
