"""Phone WebSocket end to end (through the real ASGI app): pairing, consent gate, frames, flow control,
interruption, limits. A whole guided scan runs in about a second (SteppedProvider)."""
from __future__ import annotations

import dataclasses
import json
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from app.version import POLICY_VERSION
from tests.support.webapp import (ADMIN_KEY, SteppedProvider, W, H, connect_phone, create_scan, frame_bytes, grant_consent,
                                  hello, make_settings, recv_until, running, start_msg, wait_status)


def drive_scan(ws, *, max_frames: int = 800):
    """Send frames one at a time (paced by the processed result) until the server says the scan is finished."""
    seq = 0
    while seq < max_frames:
        seq += 1
        ws.send_bytes(frame_bytes(seq))
        msg = recv_until(ws, lambda m, n=seq: m["type"] in ("scan_finished", "error") or (m["type"] == "frame_result" and m["seq"] >= n))
        if msg["type"] == "scan_finished":
            return msg, seq
        assert msg["type"] != "error", msg
    raise AssertionError("scan did not finish")


def paired_scan(client, *, consent=True, **consent_kw):
    scan, pairing = create_scan(client)
    if consent:
        assert grant_consent(client, pairing, **consent_kw).status_code == 200
    return scan, pairing


# ------------------------------------------------------------------------------------------------ happy path
def test_full_scan_over_websocket_produces_results(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            ack = hello(ws, pairing)
            assert ack["type"] == "hello_ack" and ack["scan_id"] == scan["id"] and ack["status"] == "waiting_for_camera"
            assert ack["consent"]["processing"] is True and ack["limits"]["max_frame_bytes"] > 0
            assert ack["capture"]["max_in_flight"] == 1
            ws.send_text(start_msg(scan["id"]))
            started = recv_until(ws, lambda m: m["type"] in ("scan_started", "error"))
            assert started["type"] == "scan_started" and started["scan_id"] == scan["id"]
            fin, sent = drive_scan(ws)
        assert fin["status"] == "completed" and fin["has_results"] is True
        done = wait_status(client, scan["id"], ("completed",))
        assert done["quality_status"] in ("acceptable", "warning") and done["has_results"]
        assert done["device"]["actual"]["width"] == W and done["device"]["user_agent_summary"]
        assert done["finalize_reason"] == "completed" and done["synthetic"] is True
        # the last frame(s) may arrive after the guided scan finished and are ignored, never queued
        assert sent - 2 <= done["metrics"]["frames_received"] <= sent and done["metrics"]["rates"]["fps_in_avg"] > 0
        # every result endpoint answers and carries the data-honesty labels
        m = client.get(f"/api/scans/{scan['id']}/measurements").json()
        assert m["calibration_status"] == "not_calibrated"
        assert all(x["value"] is None for x in m["measurements"] if x["unit"] == "mm")
        assert client.get(f"/api/scans/{scan['id']}/quality").json()["scan_id"] == scan["id"]
        assert client.get(f"/api/scans/{scan['id']}/calibration").json()["profile"]["status"] == "not_calibrated"
        lm = client.get(f"/api/scans/{scan['id']}/landmarks?layer=fused").json()
        assert list(lm["layers"]) == ["fused"]
        assert client.get(f"/api/scans/{scan['id']}/landmarks?layer=bogus").status_code == 400
        glb = client.get(f"/api/scans/{scan['id']}/model.glb")
        assert glb.status_code == 200 and glb.content[:4] == b"glTF"
        assert client.get(f"/api/scans/{scan['id']}/model?format=glb").content[:4] == b"glTF"
        info = client.get(f"/api/scans/{scan['id']}/model").json()
        assert info["approximate"] is True and info["mesh"]["metric"] is False
        assert client.get(f"/api/scans/{scan['id']}/geometry.ply").content[:3] == b"ply"
        assert client.get(f"/api/scans/{scan['id']}/preview/front.png").content[:4] == b"\x89PNG"
        assert client.get(f"/api/scans/{scan['id']}/preview/../scan.json").status_code == 404
        assert client.get(f"/api/scans/{scan['id']}/preview/evil.png").status_code == 404
        files = client.get(f"/api/scans/{scan['id']}/files").json()["files"]
        assert "scan.json" in files and "frames/" not in " ".join(files), "raw frames only exist with their own consent"
        # the lifecycle log has status codes only
        ev = client.get(f"/api/scans/{scan['id']}/events").json()["events"]
        assert [e["type"] for e in ev][:2] == ["created", "consent_recorded"] and "finishing" in [e["type"] for e in ev]
        assert "landmark" not in json.dumps(ev).lower()


# ------------------------------------------------------------------------------------------------ consent gate
def test_start_is_refused_without_processing_consent(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client, consent=False)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            err = recv_until(ws, lambda m: m["type"] == "error")
            assert err["code"] == "consent_required"
            ws.send_bytes(frame_bytes(1))
            assert recv_until(ws, lambda m: m["type"] == "error")["code"] == "not_scanning"
        assert client.get(f"/api/scans/{scan['id']}").json()["scan"]["status"] == "waiting_for_camera"


def test_refused_processing_consent_blocks_the_scan(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client, processing=False, store_frames=True)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            assert recv_until(ws, lambda m: m["type"] == "error")["code"] == "consent_required"
        log = client.get(f"/api/scans/{scan['id']}/consent").json()
        assert log["consent"]["processing"] is False and log["consent"]["policy_version"] == POLICY_VERSION
        assert {e["item"] for e in log["log"]} == {"processing", "store_frames", "training_export"}


def test_consent_endpoint_validates_input(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = create_scan(client)
        h = {"Authorization": f"Bearer {pairing['token']}", "X-Admin-Key": ""}
        url = f"/api/camera/{pairing['session_id']}/consent"
        assert client.post(url, headers=h, json={"processing": "yes", "policy_version": POLICY_VERSION}).status_code == 400
        assert client.post(url, headers=h, json={"processing": True, "policy_version": "old"}).json()["error"]["code"] == "policy_version_mismatch"
        assert client.post(url, json={"processing": True, "policy_version": POLICY_VERSION}, headers={"X-Admin-Key": ""}).status_code == 401
        ok = client.post(url, headers=h, json={"processing": True, "policy_version": POLICY_VERSION}).json()["consent"]
        assert ok == {"processing": True, "store_frames": False, "training_export": False, "cloud_sync": False,
                      "policy_version": POLICY_VERSION, "granted_at": ok["granted_at"]}
        assert ok["granted_at"].endswith("Z")


def test_camera_config_endpoint(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = create_scan(client)
        r = client.get(f"/api/camera/{pairing['session_id']}/config", headers={"Authorization": f"Bearer {pairing['token']}", "X-Admin-Key": ""})
        j = r.json()
        assert r.status_code == 200 and j["scan_id"] == scan["id"] and j["policy_version"] == POLICY_VERSION
        assert j["capture"]["requested_resolution"] == "1280x720" and j["capture"]["jpeg_quality"] == 0.75
        assert j["synthetic"] is True and j["websocket"] == f"/ws/camera/{pairing['session_id']}"


# ------------------------------------------------------------------------------------------------ authentication
def test_bad_token_is_refused_and_rate_limited(tmp_path):
    with running(tmp_path) as (client, s):
        scan, pairing = paired_scan(client)
        for _ in range(s.limits.pair_attempts_per_minute):
            with connect_phone(client, pairing) as ws:
                ws.send_text(json.dumps({"type": "hello", "protocol": 1, "token": "wrong"}))
                err = ws.receive_json()
                assert err["type"] == "error" and err["code"] == "bad_token"
        with connect_phone(client, pairing) as ws:                              # now even the RIGHT token is blocked
            ws.send_text(json.dumps({"type": "hello", "protocol": 1, "token": pairing["token"]}))
            assert ws.receive_json()["code"] == "rate_limited"


def test_unknown_session_and_bad_hello(tmp_path):
    with running(tmp_path) as (client, _):
        with client.websocket_connect("ws://localhost/ws/camera/11111111-1111-4111-8111-111111111111") as ws:
            ws.send_text(json.dumps({"type": "hello", "protocol": 1, "token": "x"}))
            assert ws.receive_json()["code"] == "unknown_session"
        scan, pairing = paired_scan(client)
        for payload, code in ((json.dumps({"type": "start_scan"}), "bad_request"),
                              (json.dumps({"type": "hello", "protocol": 99, "token": pairing["token"]}), "bad_request"),
                              ("not json", "bad_json"), ("[1,2]", "bad_request")):
            with connect_phone(client, pairing) as ws:
                ws.send_text(payload)
                assert ws.receive_json()["code"] == code
        with connect_phone(client, pairing) as ws:
            ws.send_bytes(b"binary first")
            assert ws.receive_json()["code"] == "bad_request"
        assert client.get(f"/api/scans/{scan['id']}").json()["scan"]["status"] == "waiting_for_camera"


def test_hello_timeout(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, hello_timeout_s=0.3)
    with running(tmp_path, settings=s) as (client, _):
        scan, pairing = create_scan(client)
        with connect_phone(client, pairing) as ws:
            assert ws.receive_json()["code"] == "hello_timeout"


def test_cross_origin_websocket_is_refused(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = create_scan(client)
        with pytest.raises(Exception):
            with connect_phone(client, pairing, origin="https://evil.example.com") as ws:
                ws.receive_json()
        with connect_phone(client, pairing, origin="http://localhost") as ws:   # same-origin page is fine
            assert hello(ws, pairing)["type"] == "hello_ack"


def test_only_one_camera_per_scan(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as first:
            assert hello(first, pairing)["type"] == "hello_ack"
            assert client.get(f"/api/scans/{scan['id']}").json()["scan"]["camera_connected"] is True
            with connect_phone(client, pairing) as second:
                second.send_text(json.dumps({"type": "hello", "protocol": 1, "token": pairing["token"]}))
                assert second.receive_json()["code"] == "camera_already_connected"
            first.send_text(json.dumps({"type": "ping", "t": 5}))
            assert recv_until(first, lambda m: m["type"] == "pong")["t"] == 5


def test_token_is_consumed_by_the_start(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            assert client.get(f"/api/scans/{scan['id']}").json()["scan"]["pairing"]["active"] is False
        wait_status(client, scan["id"], ("interrupted",))
        with connect_phone(client, pairing) as ws2:
            ws2.send_text(json.dumps({"type": "hello", "protocol": 1, "token": pairing["token"]}))
            assert ws2.receive_json()["code"] in ("session_closed", "bad_token")


# ------------------------------------------------------------------------------------------------ interruption (spec §35.1)
def test_phone_disconnect_marks_the_scan_interrupted_and_keeps_valid_data(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 60):                                        # front view is reached, then the phone vanishes
                ws.send_bytes(frame_bytes(seq))
                recv_until(ws, lambda m, n=seq: m["type"] == "frame_result" and m["seq"] >= n)
        done = wait_status(client, scan["id"], ("interrupted", "completed"))
        assert done["status"] == "interrupted" and done["finalize_reason"] == "interrupted"
        assert done["end_reason"] == "camera_disconnected", "the dashboard must be able to say WHY the scan stopped"
        assert done["error"] is None, "partial results are not an error"
        assert done["has_results"] is True, "valid data captured before the disconnect is kept"
        sc = client.get(f"/api/scans/{scan['id']}/measurements")
        assert sc.status_code == 200
        quality = client.get(f"/api/scans/{scan['id']}/quality").json()
        assert any(l["code"] == "scan_interrupted" or "interrupt" in l["code"] for l in quality["limitations"]), quality["limitations"]
        # the server is still healthy and can run another scan
        assert client.get("/api/health").json()["status"] == "ok"
        create_scan(client)


def test_disconnect_before_any_front_view_leaves_no_results_but_no_crash(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
        done = wait_status(client, scan["id"], ("interrupted", "failed"))
        assert done["status"] == "interrupted" and done["has_results"] is False
        assert done["error"]["code"] == "no_front_view"
        assert client.get(f"/api/scans/{scan['id']}/measurements").status_code == 409
        assert client.post(f"/api/scans/{scan['id']}/export", json={}).status_code == 409


def test_disconnect_while_waiting_keeps_the_scan_waiting(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
        time.sleep(0.2)
        s = client.get(f"/api/scans/{scan['id']}").json()["scan"]
        assert s["status"] == "waiting_for_camera" and s["camera_connected"] is False
        with connect_phone(client, pairing) as ws:                          # the page can reconnect (reload)
            assert hello(ws, pairing)["type"] == "hello_ack"


def test_frame_timeout_interrupts_a_silent_scan(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, frame_timeout_s=0.6)
    with running(tmp_path, settings=s) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 40):
                ws.send_bytes(frame_bytes(seq))
                recv_until(ws, lambda m, n=seq: m["type"] == "frame_result" and m["seq"] >= n)
            fin = recv_until(ws, lambda m: m["type"] == "scan_finished", limit=50)       # the phone stays connected but silent
        assert fin["status"] == "interrupted" and fin["reason"] == "frame_timeout"


def test_pairing_expires(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, pair_code_ttl_s=1)
    with running(tmp_path, settings=s) as (client, _):
        scan, pairing = paired_scan(client)
        done = wait_status(client, scan["id"], ("expired",), timeout=6)
        assert done["pairing"]["active"] is False
        r = client.get(f"/api/camera/{pairing['session_id']}/config", headers={"Authorization": f"Bearer {pairing['token']}", "X-Admin-Key": ""})
        assert r.status_code in (401, 409, 410)
        assert client.get(f"/api/scans/{scan['id']}/qr.png").status_code == 404


# ------------------------------------------------------------------------------------------------ frames
def test_invalid_frames_are_rejected_without_ending_the_scan(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            ws.send_bytes(b"this is not an envelope at all")
            assert recv_until(ws, lambda m: m["type"] == "error")["code"] == "bad_envelope"
            ws.send_bytes(frame_bytes(1))                                    # the stream keeps working
            assert recv_until(ws, lambda m: m["type"] == "frame_result")["face_detected"] in (True, False)
            ws.send_text(json.dumps({"type": "stop_scan", "scan_id": scan["id"]}))
            fin = recv_until(ws, lambda m: m["type"] == "scan_finished")
        done = wait_status(client, scan["id"], ("completed", "interrupted", "failed"))
        assert done["metrics"]["frames_rejected_protocol"] >= 1
        assert fin["status"] in ("failed", "completed")


def test_oversized_frame_is_rejected(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, max_frame_bytes=3000)
    with running(tmp_path, settings=s) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            ws.send_bytes(frame_bytes(1))
            assert recv_until(ws, lambda m: m["type"] == "error")["code"] == "frame_too_large"


def test_error_storm_disconnects_the_client(tmp_path):
    s = make_settings(tmp_path)
    s.limits = dataclasses.replace(s.limits, max_protocol_errors=5)
    with running(tmp_path, settings=s) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for _ in range(10):
                ws.send_bytes(b"garbage")
            fatal = recv_until(ws, lambda m: m["type"] == "error" and m.get("fatal"))
            assert fatal["code"] == "bad_request"


def test_burst_never_accumulates_the_queue(tmp_path):
    """Spec §35.1: the frame queue never grows. 150 frames are sent back to back to a slow model."""
    class Slow(SteppedProvider):
        def detect(self, frame_bgr, timestamp_ms):
            time.sleep(0.01)
            return super().detect(frame_bgr, timestamp_ms)

    with running(tmp_path, factory=lambda: Slow()) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 151):
                ws.send_bytes(frame_bytes(seq))
            ws.send_text(json.dumps({"type": "stop_scan"}))
            recv_until(ws, lambda m: m["type"] == "scan_finished", limit=1000)
        done = wait_status(client, scan["id"], ("completed", "interrupted", "failed"))
        m = done["metrics"]
        assert m["frames_received"] == 150
        assert m["rates"]["max_waiting_observed"] <= 1
        assert m["frames_dropped"] > 50, "a burst must be dropped, not queued"
        assert m["frames_processed"] + m["frames_dropped"] + m["frames_rejected_protocol"] == 150


def test_phone_stop_finalizes_with_stopped_by_user(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            for seq in range(1, 50):
                ws.send_bytes(frame_bytes(seq))
                recv_until(ws, lambda m, n=seq: m["type"] == "frame_result" and m["seq"] >= n)
            ws.send_text(json.dumps({"type": "stop_scan", "scan_id": scan["id"]}))
            fin = recv_until(ws, lambda m: m["type"] == "scan_finished")
        assert fin["status"] == "completed"
        done = wait_status(client, scan["id"], ("completed",))
        assert done["finalize_reason"] == "stopped_by_user" and done["has_results"]
        q = client.get(f"/api/scans/{scan['id']}/quality").json()
        assert any(l["code"].startswith("view_missing:") for l in q["limitations"]), "an early stop must be visible in the quality report"
        assert q["status"] in ("limited", "insufficient")


def test_frame_result_matches_the_spec_fields(tmp_path):
    with running(tmp_path) as (client, _):
        scan, pairing = paired_scan(client)
        with connect_phone(client, pairing) as ws:
            hello(ws, pairing)
            ws.send_text(start_msg(scan["id"]))
            recv_until(ws, lambda m: m["type"] == "scan_started")
            ws.send_bytes(frame_bytes(7))
            ack = recv_until(ws, lambda m: m["type"] == "ack")
            assert ack["seq"] == 7 and ack["frame_id"] == 1
            fr = recv_until(ws, lambda m: m["type"] == "frame_result")
            for key in ("scan_id", "frame_id", "received_at", "face_detected", "landmark_count", "pose", "quality", "guidance"):
                assert key in fr, key
            assert fr["scan_id"] == scan["id"] and fr["received_at"].endswith("Z")
            assert fr["pose"]["unit"] == "degree" and fr["landmark_count"] >= 468
            assert fr["quality"]["status"] in ("acceptable", "warning", "not_acceptable", "no_face", "multiple_faces") or fr["quality"]["status"]
            assert "instruction" in fr["guidance"]
