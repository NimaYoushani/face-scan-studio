"""Load the project's command-line scripts (scripts/*.py, not a package) as modules for the tests."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
SAMPLES = ROOT / "samples"
BACKEND = ROOT / "backend"


def load_script(name: str) -> ModuleType:
    """Import scripts/<name>.py under a private module name (sibling modules of scripts/ are importable meanwhile)."""
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_facescan_script_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module                  # dataclasses and typing look the module up by name
    added = str(SCRIPTS) not in sys.path
    if added:
        sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        if added:
            sys.path.remove(str(SCRIPTS))
    return module
