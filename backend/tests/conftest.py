from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.engine.synthetic_face import CameraModel, SyntheticFace  # noqa: E402


@pytest.fixture(scope="session")
def face() -> SyntheticFace:
    return SyntheticFace()


@pytest.fixture(scope="session")
def camera() -> CameraModel:
    return CameraModel(width=720, height=1280)


@pytest.fixture()
def rng() -> np.random.Generator:
    return np.random.default_rng(12345)


# --- shared, expensive-to-build synthetic scan (ground truth: iris 12.0 mm) -------------------------------------
@pytest.fixture(scope="session")
def scan_run():
    from app.services.demo_scan import run_synthetic_scan
    return run_synthetic_scan(iris_diameter_mm=12.0)


@pytest.fixture(scope="session")
def candidates(scan_run):
    return [c for stage in scan_run.controller.selected().values() for c in stage]


@pytest.fixture(scope="session")
def fused_model(candidates):
    from app.engine.fusion import fuse
    return fuse(candidates)


@pytest.fixture(scope="session")
def artifacts_none(scan_run):
    from app.services.demo_scan import finalize_run
    return finalize_run(scan_run, calibration="none", training_export=True)


@pytest.fixture(scope="session")
def artifacts_iris(scan_run):
    from app.services.demo_scan import finalize_run
    return finalize_run(scan_run, calibration="iris_prior", store_frames=False)
