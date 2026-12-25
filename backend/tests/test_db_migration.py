"""The database schema is versioned; opening an older file upgrades it in place and keeps the rows."""
from __future__ import annotations

import sqlite3

from app.db.database import LATEST_VERSION, SCHEMA_V1, Database


def test_a_version_1_database_is_upgraded_and_keeps_its_rows(tmp_path):
    path = tmp_path / "old.sqlite3"
    raw = sqlite3.connect(path)
    raw.executescript(SCHEMA_V1)
    raw.execute("PRAGMA user_version = 1")
    raw.execute("INSERT INTO scans (id, session_id, status, created_at, updated_at, provider) VALUES ('s1','sess1','completed','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','mediapipe')")
    raw.commit()
    raw.close()

    db = Database(path)
    try:
        assert db.schema_version == LATEST_VERSION >= 2
        row = db.one("SELECT id, status, end_reason FROM scans WHERE id='s1'")
        assert row == {"id": "s1", "status": "completed", "end_reason": None}
        db.execute("UPDATE scans SET end_reason='camera_disconnected' WHERE id='s1'")
        assert db.scalar("SELECT end_reason FROM scans WHERE id='s1'") == "camera_disconnected"
    finally:
        db.close()


def test_opening_twice_does_not_migrate_twice(tmp_path):
    path = tmp_path / "x.sqlite3"
    Database(path).close()
    db = Database(path)                                   # would raise "duplicate column name" if the migration ran again
    assert db.schema_version == LATEST_VERSION
    db.close()


def test_a_database_from_a_newer_program_is_refused(tmp_path):
    import pytest
    path = tmp_path / "future.sqlite3"
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {LATEST_VERSION + 1}")
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError):
        Database(path)
