"""SQLite persistence (standard library only): one connection guarded by a lock, WAL, versioned schema.

Only METADATA lives here (scan status, consent log, export records, lifecycle events). Geometry, images and every
other artifact live in files under data/scans/<scan_id>/ (spec §24.4: "SQLite + local files").
Nothing in this database contains images, landmarks or measurements; the lifecycle `events` table is the only
log and it carries status codes and counters only (spec §14.10).
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

SCHEMA_V1 = """
CREATE TABLE scans (
    id                  TEXT PRIMARY KEY,
    session_id          TEXT NOT NULL UNIQUE,
    status              TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    started_at          TEXT,
    ended_at            TEXT,
    pair_expires_at     TEXT,
    camera_token_sha256 TEXT,
    provider            TEXT NOT NULL,
    synthetic           INTEGER NOT NULL DEFAULT 0,
    calibration_provider TEXT NOT NULL DEFAULT 'none',
    calibration_status  TEXT,
    quality_status      TEXT,
    has_results         INTEGER NOT NULL DEFAULT 0,
    finalize_reason     TEXT,
    error_code          TEXT,
    error_message       TEXT,
    summary_json        TEXT,
    device_json         TEXT,
    metrics_json        TEXT
);
CREATE INDEX idx_scans_created ON scans(created_at DESC);
CREATE INDEX idx_scans_status ON scans(status);

CREATE TABLE consents (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id         TEXT NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    item            TEXT NOT NULL,
    granted         INTEGER NOT NULL,
    granted_at      TEXT NOT NULL,
    policy_version  TEXT NOT NULL,
    source          TEXT NOT NULL
);
CREATE INDEX idx_consents_scan ON consents(scan_id);

CREATE TABLE exports (
    id                 TEXT PRIMARY KEY,
    scan_id            TEXT NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    filename           TEXT NOT NULL,
    size               INTEGER NOT NULL,
    sha256             TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    contains_frames    INTEGER NOT NULL,
    contains_training  INTEGER NOT NULL,
    valid              INTEGER NOT NULL,
    validation_json    TEXT NOT NULL
);
CREATE INDEX idx_exports_scan ON exports(scan_id);

CREATE TABLE events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id  TEXT REFERENCES scans(id) ON DELETE CASCADE,
    ts       TEXT NOT NULL,
    type     TEXT NOT NULL,
    data_json TEXT
);
CREATE INDEX idx_events_scan ON events(scan_id, id);
"""

# v2: why a scan ended (completed | stopped_by_user | camera_disconnected | frame_timeout | max_duration | server_shutdown |
#     inference_failed | server_restarted | ...) - separate from `error_code`, which says why there are no results.
SCHEMA_V2 = """
ALTER TABLE scans ADD COLUMN end_reason TEXT;
"""

MIGRATIONS: list[tuple[int, str]] = [(1, SCHEMA_V1), (2, SCHEMA_V2)]
LATEST_VERSION = MIGRATIONS[-1][0]


class Database:
    """Thread-safe wrapper. All statements run under one re-entrant lock (the workload is tiny: metadata only)."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
            self._migrate()

    # ------------------------------------------------------------------------------------------------
    def _migrate(self) -> None:
        current = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if current > LATEST_VERSION:
            raise RuntimeError(f"database schema version {current} is newer than this program ({LATEST_VERSION})")
        for version, script in MIGRATIONS:
            if version <= current:
                continue
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _split_statements(script):
                    self._conn.execute(stmt)
                self._conn.execute(f"PRAGMA user_version = {int(version)}")
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    # ------------------------------------------------------------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run one write statement; returns the affected row count."""
        with self._lock:
            return self._conn.execute(sql, tuple(params)).rowcount

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._lock:
            return int(self._conn.execute(sql, tuple(params)).lastrowid or 0)

    def all(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Sequence[Any] = ()) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
            return None if row is None else dict(row)

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
            return None if row is None else row[0]

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:                                   # pragma: no cover
                pass


def _split_statements(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]
