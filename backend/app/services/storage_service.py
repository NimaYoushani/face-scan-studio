"""Scan / consent / export records (SQLite) + the on-disk scan directories. The only place that touches both.

Deleting a scan removes EVERYTHING that belongs to it: DB rows (consents, exports, events), the scan directory
(frames, landmarks, models, previews) and every exported ZIP (spec §12 / §14.11: delete covers stored objects).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Optional

from ..config import Settings
from ..db.database import Database
from ..utils.common import hash_token, is_uuid, iso, new_id, secrets_equal
from ..version import POLICY_VERSION
from .finalizer import Consent
from .scan_files import list_files

TERMINAL_STATUSES = ("completed", "interrupted", "failed", "cancelled", "expired")
ACTIVE_STATUSES = ("waiting_for_camera", "scanning", "processing")
ALL_STATUSES = ACTIVE_STATUSES + TERMINAL_STATUSES
CONSENT_ITEMS = ("processing", "store_frames", "training_export")

_JSON_COLUMNS = {"summary_json": "summary", "device_json": "device", "metrics_json": "metrics"}


class NotFound(LookupError):
    pass


class StorageService:
    def __init__(self, settings: Settings, db: Database):
        self.settings, self.db = settings, db
        settings.ensure_dirs()

    # ------------------------------------------------------------------------------------ paths
    def scan_dir(self, scan_id: str) -> Path:
        if not is_uuid(scan_id):
            raise NotFound("invalid scan id")
        return self.settings.scans_dir / scan_id

    def export_dir(self, export_id: str) -> Path:
        if not is_uuid(export_id):
            raise NotFound("invalid export id")
        return self.settings.exports_dir / export_id

    # ------------------------------------------------------------------------------------ scans
    def create_scan(self, *, provider: str, synthetic: bool, calibration_provider: str, token: str,
                    pair_expires_at: str, scan_id: Optional[str] = None, session_id: Optional[str] = None) -> dict:
        now = iso()
        row = {"id": scan_id or new_id(), "session_id": session_id or new_id(), "status": "waiting_for_camera",
               "created_at": now, "updated_at": now, "pair_expires_at": pair_expires_at,
               "camera_token_sha256": hash_token(token), "provider": provider, "synthetic": int(synthetic),
               "calibration_provider": calibration_provider}
        cols = ", ".join(row)
        self.db.execute(f"INSERT INTO scans ({cols}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))
        self.add_event(row["id"], "created", {"provider": provider, "calibration_provider": calibration_provider})
        return self.get_scan(row["id"])  # type: ignore[return-value]

    def _decode(self, row: Optional[dict]) -> Optional[dict]:
        if row is None:
            return None
        out = dict(row)
        for col, name in _JSON_COLUMNS.items():
            raw = out.pop(col, None)
            out[name] = json.loads(raw) if raw else None
        out["synthetic"] = bool(out["synthetic"])
        out["has_results"] = bool(out["has_results"])
        return out

    def get_scan(self, scan_id: str) -> Optional[dict]:
        if not is_uuid(scan_id):
            return None
        return self._decode(self.db.one("SELECT * FROM scans WHERE id = ?", [scan_id]))

    def get_scan_by_session(self, session_id: str) -> Optional[dict]:
        if not is_uuid(session_id):
            return None
        return self._decode(self.db.one("SELECT * FROM scans WHERE session_id = ?", [session_id]))

    def list_scans(self, *, limit: int = 50, offset: int = 0, status: Optional[str] = None) -> tuple[list[dict], int]:
        limit = max(1, min(int(limit), self.settings.limits.max_scans_listed))
        offset = max(0, int(offset))
        where, params = "", []
        if status:
            if status not in ALL_STATUSES:
                raise ValueError(f"unknown status '{status}'")
            where, params = "WHERE status = ?", [status]
        total = int(self.db.scalar(f"SELECT COUNT(*) FROM scans {where}", params) or 0)
        rows = self.db.all(f"SELECT * FROM scans {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                           params + [limit, offset])
        return [self._decode(r) for r in rows], total  # type: ignore[misc]

    def update_scan(self, scan_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = []
        values: list[Any] = []
        json_cols = {v: k for k, v in _JSON_COLUMNS.items()}          # public name -> column
        for key, value in fields.items():
            if key in json_cols:                                       # summary= / device= / metrics=
                key = json_cols[key]
            if key in _JSON_COLUMNS:                                   # ...or the column name itself
                value = None if value is None else json.dumps(value, ensure_ascii=False, allow_nan=False)
            elif key in ("synthetic", "has_results"):
                value = int(bool(value))
            cols.append(f"{key} = ?")
            values.append(value)
        cols.append("updated_at = ?")
        values += [iso(), scan_id]
        n = self.db.execute(f"UPDATE scans SET {', '.join(cols)} WHERE id = ?", values)
        if n == 0:
            raise NotFound(scan_id)

    def token_matches(self, scan_id: str, token: str) -> bool:
        row = self.db.one("SELECT camera_token_sha256 FROM scans WHERE id = ?", [scan_id])
        return bool(row and row["camera_token_sha256"] and secrets_equal(hash_token(token), row["camera_token_sha256"]))

    def rotate_token(self, scan_id: str, token: str, pair_expires_at: str) -> None:
        self.update_scan(scan_id, camera_token_sha256=hash_token(token), pair_expires_at=pair_expires_at)

    def clear_token(self, scan_id: str) -> None:
        self.update_scan(scan_id, camera_token_sha256=None, pair_expires_at=None)

    def recover_incomplete(self) -> list[str]:
        """After a server restart nothing is running: scans that were live become `interrupted` (no data in memory)."""
        rows = self.db.all("SELECT id, status FROM scans WHERE status IN ('waiting_for_camera','scanning','processing')")
        ids = []
        for r in rows:
            expired = r["status"] == "waiting_for_camera"
            self.update_scan(r["id"], status="expired" if expired else "interrupted", ended_at=iso(),
                             camera_token_sha256=None, pair_expires_at=None,
                             finalize_reason=None if expired else "interrupted",
                             end_reason="expired" if expired else "server_restarted",
                             error_code="server_restarted",
                             error_message="سرور در میانهٔ اسکن دوباره راه‌اندازی شد.")
            self.add_event(r["id"], "recovered_after_restart", {"previous_status": r["status"]})
            ids.append(r["id"])
        return ids

    # ------------------------------------------------------------------------------------ consent
    def record_consent(self, scan_id: str, consent: Consent, *, source: str) -> None:
        """Append-only log: one row per item per grant/revocation (current state = latest row of each item)."""
        ts = consent.granted_at or iso()
        with self.db.transaction():
            for item in CONSENT_ITEMS:
                self.db.insert("INSERT INTO consents (scan_id, item, granted, granted_at, policy_version, source) "
                               "VALUES (?,?,?,?,?,?)",
                               [scan_id, item, int(bool(getattr(consent, item))), ts, consent.policy_version, source])

    def current_consent(self, scan_id: str) -> Optional[Consent]:
        rows = self.db.all("SELECT item, granted, granted_at, policy_version FROM consents WHERE scan_id = ? "
                           "ORDER BY id", [scan_id])
        if not rows:
            return None
        state: dict[str, Any] = {}
        for r in rows:
            state[r["item"]] = r
        last = rows[-1]
        return Consent(processing=bool(state.get("processing", {}).get("granted")),
                       store_frames=bool(state.get("store_frames", {}).get("granted")),
                       training_export=bool(state.get("training_export", {}).get("granted")),
                       policy_version=last["policy_version"] or POLICY_VERSION, granted_at=last["granted_at"])

    def consent_log(self, scan_id: str) -> list[dict]:
        rows = self.db.all("SELECT item, granted, granted_at, policy_version, source FROM consents WHERE scan_id = ? "
                           "ORDER BY id", [scan_id])
        for r in rows:
            r["granted"] = bool(r["granted"])
        return rows

    # ------------------------------------------------------------------------------------ events
    def add_event(self, scan_id: Optional[str], type_: str, data: Optional[dict] = None) -> None:
        """Lifecycle log. Status codes and counters only - never images, landmarks or identifying data (spec §14.10)."""
        try:
            self.db.insert("INSERT INTO events (scan_id, ts, type, data_json) VALUES (?,?,?,?)",
                           [scan_id, iso(), type_, None if data is None else json.dumps(data, ensure_ascii=False, allow_nan=False)])
        except Exception:                                    # logging must never break a scan
            pass

    def events(self, scan_id: str, limit: int = 200) -> list[dict]:
        rows = self.db.all("SELECT ts, type, data_json FROM events WHERE scan_id = ? ORDER BY id LIMIT ?", [scan_id, limit])
        return [{"ts": r["ts"], "type": r["type"], "data": json.loads(r["data_json"]) if r["data_json"] else None} for r in rows]

    # ------------------------------------------------------------------------------------ exports
    def add_export(self, *, export_id: str, scan_id: str, filename: str, size: int, sha256: str,
                   contains_frames: bool, contains_training: bool, valid: bool, validation: dict) -> dict:
        self.db.execute("INSERT INTO exports (id, scan_id, filename, size, sha256, created_at, contains_frames, "
                        "contains_training, valid, validation_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        [export_id, scan_id, filename, size, sha256, iso(), int(contains_frames),
                         int(contains_training), int(valid), json.dumps(validation, ensure_ascii=False, allow_nan=False)])
        return self.get_export(export_id)  # type: ignore[return-value]

    def _decode_export(self, row: Optional[dict]) -> Optional[dict]:
        if row is None:
            return None
        row = dict(row)
        row["validation"] = json.loads(row.pop("validation_json"))
        for k in ("contains_frames", "contains_training", "valid"):
            row[k] = bool(row[k])
        return row

    def get_export(self, export_id: str) -> Optional[dict]:
        if not is_uuid(export_id):
            return None
        return self._decode_export(self.db.one("SELECT * FROM exports WHERE id = ?", [export_id]))

    def list_exports(self, scan_id: str) -> list[dict]:
        rows = self.db.all("SELECT * FROM exports WHERE scan_id = ? ORDER BY created_at DESC", [scan_id])
        return [self._decode_export(r) for r in rows]  # type: ignore[misc]

    def export_file(self, export: dict) -> Path:
        return self.export_dir(export["id"]) / export["filename"]

    # ------------------------------------------------------------------------------------ files
    def files(self, scan_id: str) -> list[str]:
        d = self.scan_dir(scan_id)
        return list_files(d) if d.is_dir() else []

    def delete_scan(self, scan_id: str) -> dict:
        """Remove the scan and everything derived from it. Returns what was removed (for the audit response)."""
        scan = self.get_scan(scan_id)
        if scan is None:
            raise NotFound(scan_id)
        exports = self.list_exports(scan_id)
        removed_files = len(self.files(scan_id))
        d = self.scan_dir(scan_id)
        if d.exists():
            shutil.rmtree(d, ignore_errors=False)
        for e in exports:
            ed = self.export_dir(e["id"])
            if ed.exists():
                shutil.rmtree(ed, ignore_errors=False)
        with self.db.transaction():
            self.db.execute("DELETE FROM scans WHERE id = ?", [scan_id])       # cascades to consents/exports/events
        return {"scan_id": scan_id, "files_removed": removed_files, "exports_removed": len(exports),
                "database_rows_removed": True}
