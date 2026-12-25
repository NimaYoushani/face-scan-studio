"""Small shared helpers: time, ids, hashing, strict JSON."""
from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import math
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None, *, ms: bool = True) -> str:
    """ISO-8601 UTC with a trailing Z (spec §17: dates ISO-8601, preferably UTC)."""
    dt = (dt or utcnow()).astimezone(timezone.utc)
    frac = f".{dt.microsecond // 1000:03d}" if ms else ""
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + frac + "Z"


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid(value: object) -> bool:
    try:
        return str(uuid.UUID(str(value))) == str(value).lower()
    except (ValueError, AttributeError, TypeError):
        return False


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def to_jsonable(obj: Any, nd: int | None = 6) -> Any:
    """numpy/dataclass/Path -> plain JSON types. NaN/Inf become None (never written as invalid JSON)."""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        if not math.isfinite(f):
            return None
        return round(f, nd) if nd is not None else f
    if isinstance(obj, np.ndarray):
        return to_jsonable(obj.tolist(), nd)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(dataclasses.asdict(obj), nd)
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v, nd) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v, nd) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return [to_jsonable(v, nd) for v in sorted(obj)]
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, datetime):
        return iso(obj)
    if hasattr(obj, "model_dump"):
        return to_jsonable(obj.model_dump(mode="python"), nd)
    raise TypeError(f"not JSON serialisable: {type(obj).__name__}")


def dumps(obj: Any, *, indent: int | None = None, nd: int | None = 6) -> str:
    return json.dumps(to_jsonable(obj, nd), ensure_ascii=False, allow_nan=False, indent=indent,
                      separators=(",", ":") if indent is None else (",", ": "))


def dump_bytes(obj: Any, *, indent: int | None = 2, nd: int | None = 6) -> bytes:
    return (dumps(obj, indent=indent, nd=nd) + "\n").encode("utf-8")


def safe_filename_part(value: str) -> str:
    return "".join(c for c in value if c.isalnum() or c in "-_.")[:80] or "x"


def new_token(nbytes: int = 24) -> str:
    """URL-safe random secret (pairing token, session id). 24 bytes = 192 bits."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Only the SHA-256 of a secret is stored; the secret itself lives in memory / on the phone."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def secrets_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
