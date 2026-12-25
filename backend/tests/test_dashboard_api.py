"""Dashboard WebSocket, scan lifecycle over REST, export / validation / deletion through the API, demo mode,
restart recovery and graceful shutdown."""
from __future__ import annotations

import dataclasses
import io
import json
import sqlite3
import time
import zipfile

import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.db.database import Database
from app.engine.face_landmarker import ProviderStatus, SyntheticProvider
from app.protocol import decode_frame
from app.services.storage_service import StorageService
from app.validation import validate_scan_package
from tests.support.webapp import (ADMIN_KEY, SteppedProvider, W, H, connect_phone, create_scan, frame_bytes, grant_consent, hello,
                                  make_app, make_settings, recv_until, running, start_msg, wait_status)
from tests.test_ws_camera import drive_scan, paired_scan


def dash_url(pairing_or_scan) -> str:
    sid = pairing_or_scan["session_id"]
    return f"ws://localhost/ws/dashboard/{sid}"


def dash(client, scan, **kw):
    return client.websocket_connect(dash_url(scan), headers={"X-Admin-Key": ADMIN_KEY, **kw.pop("headers", {})})


def recv_any(ws):
    m = ws.receive()
    if m["type"] == "websocket.close":
        raise WebSocketDisconnect(m.get("code", 1000))
    if m.get("bytes") is not None:
        return {"type": "__binary__", "bytes": m["bytes"]}
    return json.loads(m["text"])


def collect_until(ws, pred, limit=500):
    seen = []
    for _ in range(limit):
        m = recv_any(ws)
        seen.append(m)
        if pred(m):
            return seen
    raise AssertionError([m.get("type") for m in seen[-10:]])


def completed_scan(client, *, consent_kw=None, run=True):
    scan, pairing = paired_scan(client, **(consent_kw or {}))
    with connect_phone(client, pairing) as ws:
        hello(ws, pairing)
        ws.send_text(start_msg(scan["id"]))
        recv_until(ws, lambda m: m["type"] == "scan_started")
        drive_scan(ws)
    return wait_status(client, scan["id"], ("completed",)), pairing


# ------------------------------------------------------------------------------------------------ dashboard websocket
def test_dashboard_needs_authentication_and_same_origin(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = create_scan(client)
        client.headers.pop("X-Admin-Key")                 # the TestClient would otherwise add its default header
        with pytest.raises(Exception):
            with client.websocket_connect(dash_url(pairing), headers={}) as ws:
                ws.receive_json()
        with pytest.raises(Exception):
            with client.websocket_connect(dash_url(pairing), headers={"X-Admin-Key": "x" * 30}) as ws:
                ws.receive_json()
        with pytest.raises(Exception):
            with dash(client, pairing, headers={"Origin": "https://evil.example.com"}) as ws:
                ws.receive_json()
        with pytest.raises(Exception):
            with client.websocket_connect("ws://localhost/ws/dashboard/11111111-1111-4111-8111-111111111111",
                                          headers={"X-Admin-Key": ADMIN_KEY}) as ws:
                ws.receive_json()
        with dash(client, pairing) as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot" and snap["scan"]["id"] == scan["id"] and snap["live"] is None


def test_dashboard_sees_the_scan_live(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with dash(client, pairing) as d:
            assert d.receive_json()["type"] == "snapshot"
            with connect_phone(client, pairing) as ws:
                hello(ws, pairing)
                upd = collect_until(d, lambda m: m["type"] == "scan_update" and m["scan"]["camera_connected"])[-1]
                assert upd["scan"]["status"] == "waiting_for_camera"
                ws.send_text(start_msg(scan["id"]))
                collect_until(d, lambda m: m["type"] == "scan_update" and m["scan"]["status"] == "scanning")
                drive_scan(ws)
            msgs = collect_until(d, lambda m: m["type"] == "scan_update" and m["scan"]["status"] == "completed")
        kinds = {m["type"] for m in msgs}
        assert {"frame", "metrics", "guidance", "__binary__"} <= kinds, kinds
        frame = [m for m in msgs if m["type"] == "frame"][-1]
        assert frame["overlay"]["coordinate_space"] == "image_normalized" and frame["overlay"]["scale"] == 10000
        assert len(frame["overlay"]["points"]) == 2 * frame["landmark_count"]
        assert all(0 <= v <= 10000 for v in frame["overlay"]["points"][:200])
        assert frame["image"] == {"width": W, "height": H}
        preview = decode_frame([m for m in msgs if m["type"] == "__binary__"][-1]["bytes"], max_bytes=1 << 20)
        assert preview.jpeg[:3] == b"\xff\xd8\xff" and 0 < preview.width <= 480
        metrics = [m for m in msgs if m["type"] == "metrics"][-1]["metrics"]
        assert metrics["queue"]["max_waiting_allowed"] == 1 and metrics["fps_in"] > 0
        assert set(metrics["latency_ms"]) == {"last", "p50", "p95"} and "frames_dropped" in metrics["totals"]


def test_preview_can_be_disabled_for_privacy(tmp_path):
    with running(tmp_path, preview_to_dashboard=False) as (client, _):
        scan, pairing = paired_scan(client)
        with dash(client, pairing) as d:
            d.receive_json()
            with connect_phone(client, pairing) as ws:
                hello(ws, pairing)
                ws.send_text(start_msg(scan["id"]))
                recv_until(ws, lambda m: m["type"] == "scan_started")
                drive_scan(ws)
            msgs = collect_until(d, lambda m: m["type"] == "scan_update" and m["scan"]["status"] == "completed")
        assert not any(m["type"] == "__binary__" for m in msgs), "no image leaves the PC pipeline when the preview is off"
        assert all(m.get("overlay") is None for m in msgs if m["type"] == "frame"), "...and no landmark overlay either"


def test_dashboard_can_stop_the_scan(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with dash(client, pairing) as d, connect_phone(client, pairing) as ws:
            d.receive_json()
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 60):
                ws.send_bytes(frame_bytes(seq))
                recv_until(ws, lambda m, n=seq: m["type"] == "frame_result" and m["seq"] >= n)
            d.send_text(json.dumps({"type": "stop_scan"}))
            fin = recv_until(ws, lambda m: m["type"] == "scan_finished")
            assert fin["status"] == "completed"
            collect_until(d, lambda m: m["type"] == "scan_update" and m["scan"]["status"] == "completed")
        assert wait_status(client, scan["id"], ("completed",))["finalize_reason"] == "stopped_by_user"


def test_dashboard_commands_are_validated(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = create_scan(client)
        with dash(client, pairing) as d:
            d.receive_json()
            d.send_text(json.dumps({"type": "launch_missiles"}))
            assert collect_until(d, lambda m: m["type"] == "error")[-1]["code"] == "unknown_command"
            d.send_text("not json")
            assert collect_until(d, lambda m: m["type"] == "error")[-1]["code"] == "bad_json"
            d.send_text(json.dumps({"type": "skip_stage"}))
            assert collect_until(d, lambda m: m["type"] == "error")[-1]["code"] == "not_scanning"
            d.send_text(json.dumps({"type": "ping", "t": 3}))
            assert collect_until(d, lambda m: m["type"] == "pong")[-1]["t"] == 3


def test_dashboard_message_flood_is_cut_off(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, max_text_per_second=2)
    with running(tmp_path, settings=s) as (client, _):
        scan, pairing = create_scan(client)
        with dash(client, pairing) as d:
            d.receive_json()
            for _ in range(30):
                d.send_text(json.dumps({"type": "ping"}))
            with pytest.raises(WebSocketDisconnect) as exc:
                for _ in range(100):
                    recv_any(d)
            assert exc.value.code == 4429


def test_dashboard_on_a_finished_scan_gets_a_static_snapshot(tmp_path):
    with running(tmp_path) as (client, _):
        done, pairing = completed_scan(client)
        time.sleep(1.3)                                                 # sweeper forgets finished scans without watchers
        with dash(client, pairing) as d:
            snap = d.receive_json()
            assert snap["type"] == "snapshot" and snap["scan"]["status"] == "completed" and snap["live"] is None
            assert snap["scan"]["links"]["measurements"].endswith("/measurements")


# ------------------------------------------------------------------------------------------------ REST lifecycle
def test_stop_and_cancel_over_rest(tmp_path):
    with running(tmp_path) as (client, _):
        a, _ = create_scan(client)
        r = client.post(f"/api/scans/{a['id']}/cancel")
        assert r.status_code == 200 and r.json()["scan"]["status"] == "cancelled" and r.json()["scan"]["has_results"] is False
        assert client.post(f"/api/scans/{a['id']}/cancel").status_code == 409
        assert client.post(f"/api/scans/{a['id']}/stop").status_code == 409
        b, pairing = create_scan(client)
        assert client.post(f"/api/scans/{b['id']}/stop").json()["scan"]["status"] == "cancelled"
        assert client.get(f"/api/camera/{pairing['session_id']}/config",
                          headers={"Authorization": f"Bearer {pairing['token']}", "X-Admin-Key": ""}).status_code in (401, 409, 410)
        assert client.post(f"/api/scans/{b['id']}/pairing").status_code == 409


def test_cancel_a_running_scan_discards_it(tmp_path):
    with running(tmp_path) as (client, s):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 40):
                ws.send_bytes(frame_bytes(seq))
                recv_until(ws, lambda m, n=seq: m["type"] == "frame_result" and m["seq"] >= n)
            r = client.post(f"/api/scans/{scan['id']}/cancel")
            assert r.json()["scan"]["status"] == "cancelled"
            fin = recv_until(ws, lambda m: m["type"] == "scan_finished")
            assert fin["status"] == "cancelled" and fin["has_results"] is False
        assert not (s.scans_dir / scan["id"]).exists(), "a cancelled scan leaves no files"


def test_list_scans_paginates_and_filters(tmp_path):
    with running(tmp_path) as (client, _):
        ids = [create_scan(client)[0]["id"] for _ in range(5)]
        client.post(f"/api/scans/{ids[0]}/cancel")
        j = client.get("/api/scans?limit=2&offset=2").json()
        assert j["total"] == 5 and len(j["items"]) == 2 and j["limit"] == 2 and j["offset"] == 2
        assert {i["status"] for i in client.get("/api/scans?status=cancelled").json()["items"]} == {"cancelled"}
        assert client.get("/api/scans?status=cancelled").json()["total"] == 1
        assert client.get("/api/scans?limit=abc").status_code == 400
        assert client.get("/api/scans?limit=100000").json()["limit"] == 200


def test_max_active_scans(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, max_active_scans=1)
    with running(tmp_path, settings=s) as (client, _):
        a, pa = paired_scan(client)
        b, pb = paired_scan(client)
        with connect_phone(client, pa) as wa, connect_phone(client, pb) as wb:
            hello(wa, pa)
            hello(wb, pb)
            wa.send_text(start_msg(a["id"]))
            recv_until(wa, lambda m: m["type"] == "scan_started")
            wb.send_text(start_msg(b["id"]))
            assert recv_until(wb, lambda m: m["type"] == "error")["code"] == "busy"


# ------------------------------------------------------------------------------------------------ export / validation
def test_export_validate_download_through_the_api(tmp_path):
    with running(tmp_path) as (client, s):
        done, _ = completed_scan(client)
        r = client.post(f"/api/scans/{done['id']}/export", json={})
        assert r.status_code == 201, r.text
        ex = r.json()["export"]
        assert ex["valid"] is True and ex["validation"]["error_count"] == 0
        assert ex["filename"].startswith(f"face_scan_{done['id']}_") and ex["filename"].endswith(".zip")
        assert ex["contains_frames"] is False and ex["contains_training"] is False
        dl = client.get(ex["download_url"])
        assert dl.status_code == 200 and dl.headers["content-type"] == "application/zip"
        assert "attachment" in dl.headers["content-disposition"] and ex["filename"] in dl.headers["content-disposition"]
        import hashlib
        assert hashlib.sha256(dl.content).hexdigest() == ex["sha256"] and len(dl.content) == ex["size"]
        report = validate_scan_package(dl.content, schemas_dir=s.schemas_dir)     # the independent validator, again, on the download
        assert report.valid, report.summary()
        names = set(zipfile.ZipFile(io.BytesIO(dl.content)).namelist())
        assert {"manifest.json", "scan.json", "measurements.json", "face_model.glb", "report.pdf", "preview/front.png"} <= names
        assert not any(n.startswith("frames/") for n in names)
        v = client.get(f"/api/exports/{ex['id']}/validation").json()
        assert v["valid"] is True and v["report"]["error_count"] == 0 and isinstance(v["report"]["issues"], list)
        assert [e["id"] for e in client.get(f"/api/scans/{done['id']}/exports").json()["items"]] == [ex["id"]]
        assert client.get("/api/exports/11111111-1111-4111-8111-111111111111").status_code == 404


def test_export_consent_gates(tmp_path):
    with running(tmp_path) as (client, _):
        done, _ = completed_scan(client)                                     # no optional consent granted
        for key in ("include_frames", "include_training"):
            r = client.post(f"/api/scans/{done['id']}/export", json={key: True})
            assert r.status_code == 403 and r.json()["error"]["code"] == "consent_required", (key, r.text)
        assert client.post(f"/api/scans/{done['id']}/export", json={"include_frames": "yes"}).status_code == 400


def test_stored_frames_only_with_their_own_consent(tmp_path):
    with running(tmp_path) as (client, s):
        done, _ = completed_scan(client, consent_kw={"store_frames": True})
        files = client.get(f"/api/scans/{done['id']}/files").json()["files"]
        frames = [f for f in files if f.startswith("frames/")]
        assert frames and all(f.endswith(".jpg") for f in frames)
        r = client.post(f"/api/scans/{done['id']}/export", json={"include_frames": True})
        assert r.status_code == 201 and r.json()["export"]["contains_frames"] is True and r.json()["export"]["valid"] is True
        r2 = client.post(f"/api/scans/{done['id']}/export", json={})                  # default: frames follow the consent
        assert r2.status_code == 201 and r2.json()["export"]["valid"] is True


def test_training_consent_never_exports_synthetic_data(tmp_path):
    with running(tmp_path) as (client, _):
        done, _ = completed_scan(client, consent_kw={"training_export": True})
        r = client.post(f"/api/scans/{done['id']}/export", json={"include_training": True})
        assert r.status_code == 201
        ex = r.json()["export"]
        assert ex["contains_training"] is False, "synthetic scans are never eligible for training export"
        assert ex["valid"] is True


def test_delete_removes_everything(tmp_path):
    with running(tmp_path) as (client, s):
        done, _ = completed_scan(client, consent_kw={"store_frames": True})
        ex = client.post(f"/api/scans/{done['id']}/export", json={}).json()["export"]
        export_dir = s.exports_dir / ex["id"]
        assert (s.scans_dir / done["id"]).is_dir() and export_dir.is_dir()
        r = client.delete(f"/api/scans/{done['id']}")
        assert r.status_code == 200
        j = r.json()
        assert j["deleted"] is True and j["files_removed"] > 5 and j["exports_removed"] == 1
        assert not (s.scans_dir / done["id"]).exists() and not export_dir.exists()
        assert client.get(f"/api/scans/{done['id']}").status_code == 404
        assert client.get(ex["download_url"]).status_code == 404
        con = sqlite3.connect(s.db_path)
        for table in ("scans", "consents", "exports", "events"):
            col = "id" if table == "scans" else "scan_id"
            assert con.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}=?", [done["id"]]).fetchone()[0] == 0, table
        con.close()


def test_delete_refuses_an_active_scan(tmp_path):
    with running(tmp_path) as (client, _):
        scan, _ = create_scan(client)
        r = client.delete(f"/api/scans/{scan['id']}")
        assert r.status_code == 409 and r.json()["error"]["code"] == "scan_active"


# ------------------------------------------------------------------------------------------------ provider states
def test_model_unavailable_blocks_new_scans_with_a_clear_message(tmp_path):
    settings = make_settings(tmp_path)
    app, _ = make_app(tmp_path, settings=settings)
    from app.main import create_app
    from starlette.testclient import TestClient
    status = ProviderStatus(False, "mediapipe", False, "model file not found: face_landmarker.task", None)
    app = create_app(settings, provider_factory=lambda: SteppedProvider(), provider_status=status)
    with TestClient(app, base_url="http://localhost") as client:
        client.headers["X-Admin-Key"] = ADMIN_KEY
        r = client.post("/api/scans", json={})
        assert r.status_code == 503 and r.json()["error"]["code"] == "model_unavailable"
        assert "face_landmarker.task" in r.json()["error"]["message"]
        info = client.get("/api/info").json()
        assert "model_unavailable" in {w["code"] for w in info["warnings"]}
        assert client.get("/api/health").json()["provider"]["ready"] is False


def test_demo_requires_the_synthetic_provider(tmp_path):
    from app.main import create_app
    from starlette.testclient import TestClient
    settings = make_settings(tmp_path)
    proto = SyntheticProvider()
    status = ProviderStatus(True, "mediapipe", False, None, proto.info)
    app = create_app(settings, provider_factory=lambda: SteppedProvider(), provider_status=status)
    with TestClient(app, base_url="http://localhost") as client:
        client.headers["X-Admin-Key"] = ADMIN_KEY
        r = client.post("/api/scans", json={"demo": True})
        assert r.status_code == 409 and r.json()["error"]["code"] == "demo_unavailable"


def test_demo_scan_runs_without_a_phone(tmp_path):
    from app.main import create_app
    from starlette.testclient import TestClient
    settings = make_settings(tmp_path)
    app, _ = make_app(tmp_path, settings=settings)
    with TestClient(app, base_url="http://localhost") as client:
        client.headers["X-Admin-Key"] = ADMIN_KEY
        client.app.state.ctx.manager.demo_fps = 150.0
        r = client.post("/api/scans", json={"demo": True})
        assert r.status_code == 201 and r.json()["pairing"] is None
        scan = r.json()["scan"]
        done = wait_status(client, scan["id"], ("completed", "failed", "interrupted"), timeout=30)
        assert done["status"] == "completed" and done["synthetic"] is True and done["has_results"]
        assert done["device"]["kind"] == "demo-feeder"
        log = client.get(f"/api/scans/{scan['id']}/consent").json()["log"]
        assert {e["source"] for e in log} == {"demo"}
        assert client.get(f"/api/scans/{scan['id']}/measurements").status_code == 200


# ------------------------------------------------------------------------------------------------ restart / shutdown
def test_restart_recovers_unfinished_scans(tmp_path):
    with running(tmp_path) as (client, s):
        waiting, _ = create_scan(client)
        live, _ = create_scan(client)
    db = Database(s.db_path)
    db.execute("UPDATE scans SET status='scanning' WHERE id=?", [live["id"]])      # as if the process was killed mid-scan
    db.close()
    with running(tmp_path, settings=s) as (client, _):
        a = client.get(f"/api/scans/{waiting['id']}").json()["scan"]
        b = client.get(f"/api/scans/{live['id']}").json()["scan"]
        assert a["status"] == "expired" and b["status"] == "interrupted"
        assert b["error"]["code"] == "server_restarted" and b["has_results"] is False
        assert b["end_reason"] == "server_restarted" and a["end_reason"] == "expired"
        assert a["pairing"]["active"] is False


def test_graceful_shutdown_finalizes_the_running_scan(tmp_path):
    """Server stop while a scan is running: valid data is finalised as `interrupted` (reason server_shutdown)."""
    settings = make_settings(tmp_path)
    app, _ = make_app(tmp_path, settings=settings)
    from starlette.testclient import TestClient
    with TestClient(app, base_url="http://localhost") as client:
        client.headers["X-Admin-Key"] = ADMIN_KEY
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 60):
                ws.send_bytes(frame_bytes(seq))
                recv_until(ws, lambda m, n=seq: m["type"] == "frame_result" and m["seq"] >= n)
            client.portal.call(client.app.state.ctx.manager.shutdown)       # what the lifespan does when the server stops
            fin = recv_until(ws, lambda m: m["type"] == "scan_finished")
            assert fin["status"] == "interrupted" and fin["reason"] == "server_shutdown" and fin["has_results"] is True
    db = Database(settings.db_path)
    row = StorageService(settings, db).get_scan(scan["id"])
    db.close()
    assert row["status"] == "interrupted" and row["has_results"] is True and row["end_reason"] == "server_shutdown"
    sc = json.loads((settings.scans_dir / scan["id"] / "scan.json").read_text(encoding="utf-8"))
    assert sc["status"] == "interrupted" and sc["interruption"]["reason"] == "server_shutdown"
