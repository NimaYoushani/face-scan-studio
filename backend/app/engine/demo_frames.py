"""Frames for DEMO / test runs: a textured grey frame so image-quality metrics are meaningful.

The synthetic landmark provider ignores the pixels, but the quality analyser (sharpness, exposure, motion) measures
them - so demo frames carry a sharp random texture. They contain NO face and no person.
"""
from __future__ import annotations

import cv2
import numpy as np


def textured_frame(w: int, h: int, points_rel: np.ndarray | None = None, *, luma: float = 128.0,
                   contrast: float = 40.0, blur: float = 0.0, seed: int = 0) -> np.ndarray:
    """BGR frame with mid-gray background + sharp random texture (inside the face bbox, or everywhere)."""
    rng = np.random.default_rng(seed)
    img = np.full((h, w), luma, np.float32)
    if points_rel is None:
        noise = cv2.GaussianBlur(rng.normal(0, contrast, (h, w)).astype(np.float32), (0, 0), 0.8)
        img += noise * 2.5
    else:
        px = points_rel[:468, :2] * np.array([w, h])
        x0, y0 = np.maximum(px.min(axis=0).astype(int) - 5, 0)
        x1, y1 = np.minimum(px.max(axis=0).astype(int) + 5, [w, h])
        noise = rng.normal(0, contrast, (y1 - y0, x1 - x0)).astype(np.float32)
        noise = cv2.GaussianBlur(noise, (0, 0), 0.8)               # texture, not pure pixel noise
        img[y0:y1, x0:x1] += noise * 2.5
    img = np.clip(img, 0, 255).astype(np.uint8)
    if blur > 0:
        img = cv2.GaussianBlur(img, (0, 0), blur)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
