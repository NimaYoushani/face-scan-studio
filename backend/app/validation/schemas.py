"""JSON-Schema loading/validation for package files (draft 2020-12, cross-file $ref via a registry)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

DEFAULT_SCHEMAS_DIR = Path(__file__).resolve().parents[3] / "schemas"
FILE_SCHEMAS = {
    "manifest.json": "manifest", "scan.json": "scan", "landmarks.json": "landmarks",
    "measurements.json": "measurements", "calibration.json": "calibration", "quality.json": "quality",
    "training/training_record.json": "training_record",
}


class SchemaSet:
    def __init__(self, schemas_dir: Path):
        self.dir = Path(schemas_dir)
        self.docs: dict[str, dict] = {}
        for p in sorted(self.dir.glob("*.schema.json")):
            self.docs[p.name.removesuffix(".schema.json")] = json.loads(p.read_text(encoding="utf-8"))
        if "common" not in self.docs:
            raise FileNotFoundError(f"schemas not found in {self.dir}")
        self.registry = Registry().with_resources(
            [(d["$id"], Resource.from_contents(d, default_specification=DRAFT202012)) for d in self.docs.values()])
        self._validators: dict[str, Draft202012Validator] = {}
        for name, d in self.docs.items():
            Draft202012Validator.check_schema(d)

    def validator(self, name: str) -> Draft202012Validator:
        if name not in self._validators:
            self._validators[name] = Draft202012Validator(self.docs[name], registry=self.registry)
        return self._validators[name]

    def errors(self, name: str, instance: Any, limit: int = 25) -> list[dict]:
        out = []
        for e in sorted(self.validator(name).iter_errors(instance), key=lambda e: list(map(str, e.absolute_path))):
            path = "/" + "/".join(str(p) for p in e.absolute_path)
            out.append({"path": path, "message": e.message[:300], "validator": e.validator})
            if len(out) >= limit:
                break
        return out

    def version_of(self, name: str) -> Optional[str]:
        d = self.docs.get(name)
        if d is None:
            return None
        return d.get("properties", {}).get("schema_version", {}).get("$ref", None) and \
            self.docs["common"]["$defs"]["schema_version"]["const"]


@lru_cache(maxsize=4)
def load_schemas(schemas_dir: str | None = None) -> SchemaSet:
    return SchemaSet(Path(schemas_dir) if schemas_dir else DEFAULT_SCHEMAS_DIR)
