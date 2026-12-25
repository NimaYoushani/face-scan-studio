"""Software-rendered PNG previews of the approximate model (no GPU, no camera photo).

Previews are rendered from geometry on purpose: a raw camera frame is a face photograph and may only enter a package
with the separate store-frames consent (spec §34). Every preview is watermarked so it cannot be mistaken for a
photograph, a medical scan, or (for demo data) a real person.

View naming: `left.png` shows the subject's LEFT side (model turned 35 deg toward the subject's right),
`right.png` the subject's right side - the name says which side of the face you see.
"""
from __future__ import annotations

from typing import Optional

import cv2
import numpy as np

from . import landmark_map as lm
from .coordinate_transform import euler_to_rotation
from .fusion import vertex_normals
from .model_export import confidence_colors

BG = (245, 245, 243)
LIGHT = np.array([-0.35, 0.45, 0.82]) / np.linalg.norm([-0.35, 0.45, 0.82])
SS = 2                                                    # supersampling factor


def _png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("PNG encoding failed")
    return buf.tobytes()


def _watermark(img: np.ndarray, lines: list[str]) -> None:
    h, w = img.shape[:2]
    y = h - 10 - 18 * (len(lines) - 1)
    for ln in lines:
        cv2.putText(img, ln, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (90, 90, 90), 1, cv2.LINE_AA)
        y += 18


def _labels(synthetic: bool, extra: Optional[str] = None) -> list[str]:
    lines = ["APPROXIMATE LANDMARK MODEL - not a photograph, not a medical scan"]
    if synthetic:
        lines.append("SYNTHETIC DEMO DATA - not a real person")
    if extra:
        lines.append(extra)
    return lines


def rotate_for_view(points: np.ndarray, yaw_deg: float, pitch_deg: float = 0.0) -> np.ndarray:
    """Mesh vertices centred and rotated for a preview. The camera looks along -Z from +Z; screen x = X, y = -Y.

    yaw > 0 turns the head toward the subject's left (+X) - the same convention as the pose estimator - so the
    camera then sees the subject's RIGHT side; `left.png` therefore uses yaw = -35 (shows the LEFT side).
    """
    V = np.asarray(points[:lm.MESH_VERTEX_COUNT], dtype=np.float64)
    return (V - V.mean(axis=0)) @ euler_to_rotation(yaw_deg, pitch_deg, 0.0).T


def render_mesh_png(points: np.ndarray, confidence: Optional[np.ndarray], *, yaw_deg: float = 0.0,
                    pitch_deg: float = 0.0, size: tuple[int, int] = (640, 800), wireframe: bool = False,
                    synthetic: bool = False, caption: Optional[str] = None) -> bytes:
    W, H = size
    V = np.asarray(points[:lm.MESH_VERTEX_COUNT], dtype=np.float64)
    center = V.mean(axis=0)
    radius = float(np.linalg.norm(V - center, axis=1).max())
    s = 0.46 * min(W, H) * SS / radius
    Vr = rotate_for_view(points, yaw_deg, pitch_deg)
    T = lm.TRIANGLES
    a, b, c = Vr[T[:, 0]], Vr[T[:, 1]], Vr[T[:, 2]]
    fn = np.cross(b - a, c - a)
    norm = np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    fn = fn / norm
    visible = np.where(fn[:, 2] > 0.0)[0]
    order = visible[np.argsort(((a + b + c)[visible, 2]) / 3.0)]            # far -> near (painter's algorithm)
    sx = W * SS / 2.0 + Vr[:, 0] * s
    sy = H * SS / 2.0 - Vr[:, 1] * s
    rgb = confidence_colors(confidence[:lm.MESH_VERTEX_COUNT] if confidence is not None
                            else np.ones(lm.MESH_VERTEX_COUNT))
    img = np.full((H * SS, W * SS, 3), BG, np.uint8)
    for t in order:
        i, j, k = T[t]
        col = rgb[[i, j, k]].mean(axis=0)
        shade = 0.38 + 0.62 * max(0.0, float(fn[t] @ LIGHT))
        bgr = tuple(int(x) for x in (col[::-1] * shade))
        poly = np.array([[sx[i], sy[i]], [sx[j], sy[j]], [sx[k], sy[k]]], np.float64)
        pts = np.round(poly * 16).astype(np.int32)
        cv2.fillConvexPoly(img, pts, bgr, lineType=cv2.LINE_AA, shift=4)
        if wireframe:
            cv2.polylines(img, [pts], True, (110, 110, 110), 1, cv2.LINE_AA, shift=4)
    img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
    _watermark(img, _labels(synthetic, caption))
    return _png(img)


def render_landmarks_png(points: np.ndarray, *, size: tuple[int, int] = (640, 800), synthetic: bool = False,
                         caption: Optional[str] = None) -> bytes:
    W, H = size
    P = np.asarray(points, dtype=np.float64)
    V = P[:lm.MESH_VERTEX_COUNT]
    center = V.mean(axis=0)
    radius = float(np.linalg.norm(V - center, axis=1).max())
    s = 0.46 * min(W, H) * SS / radius
    img = np.full((H * SS, W * SS, 3), (255, 255, 255), np.uint8)

    def xy(i):
        return (int(round(W * SS / 2.0 + (P[i, 0] - center[0]) * s)), int(round(H * SS / 2.0 - (P[i, 1] - center[1]) * s)))

    for e in lm.unique_edges():
        cv2.line(img, xy(e[0]), xy(e[1]), (226, 226, 226), 1, cv2.LINE_AA)
    palette = {"face_oval": (60, 60, 200), "lips": (80, 80, 220), "right_eye": (200, 120, 30), "left_eye": (200, 120, 30),
               "right_eyebrow": (60, 140, 60), "left_eyebrow": (60, 140, 60), "right_iris": (190, 60, 150),
               "left_iris": (190, 60, 150), "nose": (30, 150, 200)}
    for group, conns in lm.drawing_groups().items():
        for a_, b_ in conns:
            if a_ < len(P) and b_ < len(P):
                cv2.line(img, xy(a_), xy(b_), palette.get(group, (0, 0, 0)), 2, cv2.LINE_AA)
    for name, idx in lm.SEMANTIC.items():
        if idx < len(P):
            cv2.circle(img, xy(idx), 5, (0, 110, 255), -1, cv2.LINE_AA)
    img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
    _watermark(img, ["LANDMARKS (front view of the fused model); orange dots = named semantic landmarks"]
               + _labels(synthetic, caption))
    return _png(img)


def make_previews(points: np.ndarray, confidence: Optional[np.ndarray], *, synthetic: bool,
                  caption: Optional[str] = None) -> dict[str, bytes]:
    """File name (inside preview/) -> PNG bytes."""
    return {
        "front.png": render_mesh_png(points, confidence, yaw_deg=0, synthetic=synthetic, caption=caption),
        "left.png": render_mesh_png(points, confidence, yaw_deg=-35, synthetic=synthetic, caption=caption),
        "right.png": render_mesh_png(points, confidence, yaw_deg=35, synthetic=synthetic, caption=caption),
        "landmarks_front.png": render_landmarks_png(points, synthetic=synthetic, caption=caption),
        "model_3d.png": render_mesh_png(points, confidence, yaw_deg=24, pitch_deg=8, wireframe=True,
                                        synthetic=synthetic, caption=caption),
    }
