"""docs/API_CONTRACT.md must describe the REAL server.

* every route, error code, WebSocket message type, close code, status and limit in the code is in the document,
* nothing in the document's tables is invented (every listed error code exists in the code, limits equal the defaults),
* the live responses and WebSocket messages of a complete scan contain no field the document never mentions.
"""
from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest
from starlette.routing import Route, WebSocketRoute

from app import protocol
from app.config import CaptureDefaults, Limits
from app.protocol import decode_frame
from app.services.scan_manager import INTERRUPT_REASONS
from app.services.storage_service import ALL_STATUSES
from app.version import POLICY_VERSION, PROTOCOL_VERSION
from tests.support.webapp import (ADMIN_KEY, W, H, connect_phone, create_scan, frame_bytes, grant_consent, hello, make_app,
                                  recv_until, running, start_msg, wait_status)

ROOT = Path(__file__).resolve().parents[2]
DOC_PATH = ROOT / "docs" / "API_CONTRACT.md"
APP_DIR = ROOT / "backend" / "app"
DOC = DOC_PATH.read_text(encoding="utf-8")
SOURCES = {str(p.relative_to(APP_DIR)): p.read_text(encoding="utf-8") for p in APP_DIR.rglob("*.py")}
ALL_SOURCE = "\n".join(SOURCES.values())


def documented(word: str) -> bool:
    """`word` appears in the document as a whole identifier (not as part of a longer one)."""
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(str(word))}(?![A-Za-z0-9_])", DOC) is not None


def section(title_start: str, next_title_start: str) -> str:
    i = DOC.index(title_start)
    j = DOC.index(next_title_start, i + 1)
    return DOC[i:j]


# ------------------------------------------------------------------------------------------------ routes
def _routes():
    app, _ = make_app(Path("."))                       # only builds the route table; the lifespan is never started
    for r in app.routes:
        if isinstance(r, WebSocketRoute):
            yield "WS", r.path
        elif isinstance(r, Route) and r.path != "/{path:path}":
            for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                yield m, r.path


def _route_forms(method: str, path: str) -> list[str]:
    forms = [f"{method} {path}"]
    prefix = "/api/scans/{scan_id}"
    if path.startswith(prefix + "/"):
        forms.append(f"{method} …{path[len(prefix):]}")        # the result table uses the short form
    return forms


def test_every_route_is_documented():
    routes = list(_routes())
    assert len(routes) >= 27, routes
    missing = []
    for method, path in routes:
        if method == "WS":
            ok = f"`{path}`" in DOC
        else:
            ok = any(re.search(re.escape(f) + r"(?=[`\s])", DOC) for f in _route_forms(method, path))
        if not ok:
            missing.append((method, path))
    assert not missing, f"routes in the code but not in docs/API_CONTRACT.md: {missing}"


# ------------------------------------------------------------------------------------------------ error codes
CODE_PATTERNS = (
    r'ApiError\(\s*\d+\s*,\s*"([a-z_]+)"',
    r'ScanError\(\s*"([a-z_]+)"',
    r'EnvelopeError\(\s*"([a-z_]+)"',
    r'InsufficientData\(\s*"([a-z_]+)"',
    r'error_response\(\s*\d+\s*,\s*"([a-z_]+)"',
    r'_deny\(scope, receive, send, \d+, "([a-z_]+)"',
    r'_reject\(ws, link, "([a-z_]+)"',
    r'self\._error\(qf, "([a-z_]+)"',
    r'_record_failure\(scan, "([a-z_]+)"',
    r'error_code="([a-z_]+)"',
)
LITERAL_CODE = r'"code": "([a-z_]+)"'                  # {"code": "..."} literals - only in the API layer (measurement warnings are elsewhere)
API_LAYER = ("api/", "websocket/", "services/scan_manager.py", "main.py")
EXTRA_CODES = {"http_error", "method_not_allowed", "not_found", "bad_request"}      # from the HTTPException mapping


def _codes_in_code() -> set[str]:
    found = set(EXTRA_CODES)
    for name, text in SOURCES.items():
        for pat in CODE_PATTERNS:
            found |= set(re.findall(pat, text))
        if name.startswith(API_LAYER):
            found |= set(re.findall(LITERAL_CODE, text))
    return found


def test_every_error_code_in_the_code_is_documented():
    codes = _codes_in_code()
    assert {"scan_not_found", "bad_token", "frame_too_large", "inference_failed", "no_front_view", "insecure_origin"} <= codes
    missing = sorted(c for c in codes if f"`{c}`" not in DOC)
    assert not missing, f"error codes in the code but not in docs/API_CONTRACT.md: {missing}"


def test_every_documented_error_code_exists():
    table = section("## 3. قالب خطا و کدهای خطا", "## 4. REST")
    listed = re.findall(r"^\| `([a-z_]+)` \|", table, flags=re.M)
    assert len(listed) >= 40, listed
    invented = [c for c in listed if f'"{c}"' not in ALL_SOURCE]
    assert not invented, f"documented error codes that the code never produces: {invented}"
    assert len(listed) == len(set(listed)), "duplicate row in the error table"


# ------------------------------------------------------------------------------------------------ WebSocket vocabulary
def test_message_types_and_close_codes_are_documented():
    ws_sources = "\n".join(SOURCES[k] for k in SOURCES if k.startswith("websocket/")) + SOURCES["services/scan_manager.py"]
    types = set(re.findall(r'"type":\s*"([a-z_]+)"', ws_sources))
    types |= set(re.findall(r'kind == "([a-z_]+)"', ws_sources))
    types |= set(re.findall(r'kind in \(([^)]*)\)', ws_sources) and re.findall(r'"([a-z_]+)"', " ".join(re.findall(r'kind in \(([^)]*)\)', ws_sources))))
    commands = re.search(r"COMMANDS = \(([^)]*)\)", SOURCES["websocket/dashboard_stream.py"])
    types |= set(re.findall(r'"([a-z_]+)"', commands.group(1)))
    assert {"hello", "hello_ack", "start_scan", "scan_started", "ack", "frame_result", "scan_finished", "snapshot",
            "scan_update", "guidance", "frame", "metrics", "pong", "error", "cancel_scan", "skip_stage"} <= types, types
    missing = sorted(t for t in types if not re.search(rf'`{t}`|"type":\s*"{t}"', DOC))
    assert not missing, f"WebSocket message types missing from the contract: {missing}"

    close_codes = set()
    for name in ("websocket/camera_stream.py", "websocket/dashboard_stream.py", "main.py", "services/scan_manager.py"):
        close_codes |= set(re.findall(r"\b(4[0-9]{3}|1011|1013)\b", SOURCES[name]))
    assert {"4400", "4401", "4403", "4404", "4408", "4409", "4410", "4413", "4429", "1011", "1013"} <= close_codes, close_codes
    missing = sorted(c for c in close_codes if f"`{c}`" not in DOC)
    assert not missing, f"WebSocket close codes missing from the contract: {missing}"


def test_statuses_and_end_reasons_are_documented():
    assert not [s for s in ALL_STATUSES if f"`{s}`" not in DOC]
    reasons = set(INTERRUPT_REASONS) | {"completed", "stopped_by_user", "server_restarted", "cancelled", "expired"}
    assert not [r for r in sorted(reasons) if f"`{r}`" not in DOC]


# ------------------------------------------------------------------------------------------------ numbers
def _table_rows(text: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"^\| `([a-z_]+)` \| `([-0-9.]+)` \|", text, flags=re.M)}


@pytest.mark.parametrize("title,next_title,cls", [("### حدهای سرور (`Limits`)", "### پیش‌فرض دوربین", Limits),
                                                   ("### پیش‌فرض دوربین (`CaptureDefaults`)", "ثابت‌های دیگر", CaptureDefaults)])
def test_limit_tables_equal_the_defaults(title, next_title, cls):
    rows = _table_rows(section(title, next_title))
    real = dataclasses.asdict(cls())
    assert set(rows) == set(real), f"fields differ: only in doc {set(rows) - set(real)}, only in code {set(real) - set(rows)}"
    for name, value in rows.items():
        assert float(value) == float(real[name]), f"{name}: doc says {value}, code has {real[name]}"


def test_versions_and_protocol_constants():
    assert re.search(r"\(`protocol` در `hello`\) \| `(\d+)`", DOC).group(1) == str(PROTOCOL_VERSION)
    assert re.search(r"\(`envelope`\) \| `(\d+)`", DOC).group(1) == str(protocol.ENVELOPE_VERSION)
    assert POLICY_VERSION in DOC
    assert f"`{protocol.MAX_HEADER_BYTES}`" in DOC
    assert f"{protocol.MAX_PIXELS:,}".replace(",", " ") in DOC
    assert "46 53" in DOC and protocol.MAGIC == b"FS"                      # magic bytes
    assert protocol.KIND_JPEG_FRAME == 1 and "`1` = فریم JPEG" in DOC


# ------------------------------------------------------------------------------------------------ live fields
def _keys(obj, skip=(), path=()) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = path + (k,)
            out.add(k)
            if p not in skip:
                out |= _keys(v, skip, p)
    elif isinstance(obj, list) and obj:
        out |= _keys(obj[0], skip, path)
    return out


def _scan_keys(scan: dict) -> set[str]:
    """Field names of a scan description. The end-of-scan counters (`metrics`) are described in the data dictionary and
    `summary.measurement_status_counts` is keyed by status name, so neither subtree is compared here."""
    scan = dict(scan)
    scan.pop("metrics", None)
    if isinstance(scan.get("summary"), dict):
        scan["summary"] = {k: v for k, v in scan["summary"].items() if k != "measurement_status_counts"}
    return _keys(scan) | {"metrics"}


def _msg_keys(msg: dict, skip=()) -> set[str]:
    """Field names of a response / message that may carry scan descriptions (`scan` or `items`)."""
    msg = dict(msg)
    keys: set[str] = set()
    if isinstance(msg.get("scan"), dict):
        keys |= _scan_keys(msg.pop("scan")) | {"scan"}
    if isinstance(msg.get("items"), list) and msg["items"] and isinstance(msg["items"][0], dict) and "session_id" in msg["items"][0]:
        keys |= _scan_keys(msg.pop("items")[0]) | {"items"}
    return keys | _keys(msg, skip)


def _check(label: str, keys: set[str]) -> None:
    missing = sorted(k for k in keys if not documented(k))
    assert not missing, f"{label}: fields returned by the server but absent from docs/API_CONTRACT.md: {missing}"


def _dash(client, scan, **kw):
    return client.websocket_connect(f"ws://localhost/ws/dashboard/{scan['session_id']}",
                                    headers={"X-Admin-Key": ADMIN_KEY, **kw})


def _recv_any(ws) -> dict:
    m = ws.receive()
    if m.get("bytes") is not None:
        return {"type": "__binary__", "bytes": m["bytes"]}
    return json.loads(m["text"])


def _collect_until(ws, pred, limit=600) -> list[dict]:
    seen = []
    for _ in range(limit):
        m = _recv_any(ws)
        seen.append(m)
        if pred(m):
            return seen
    raise AssertionError([m.get("type") for m in seen[-10:]])


def test_live_responses_use_only_documented_fields(tmp_path):
    """Run a complete scan (phone + dashboard) and check every field the server emitted against the document."""
    with running(tmp_path) as (client, _):
        _check("GET /api/health", _keys(client.get("/api/health").json()))
        _check("GET /api/info", _keys(client.get("/api/info").json(), skip=(("runtime",),)))
        created = client.post("/api/scans", json={}).json()
        scan, pairing = created["scan"], created["pairing"]
        _check("POST /api/scans", _msg_keys(created))
        bearer = {"Authorization": f"Bearer {pairing['token']}", "X-Admin-Key": ""}
        _check("GET /api/camera/{id}/config", _keys(client.get(f"/api/camera/{pairing['session_id']}/config", headers=bearer).json()))
        consent = grant_consent(client, pairing)
        assert consent.status_code == 200
        _check("POST /api/camera/{id}/consent", _keys(consent.json()))
        assert client.get(f"/api/scans/{scan['id']}/qr.png").content[:4] == b"\x89PNG"

        phone: list[dict] = []
        with _dash(client, pairing) as d:
            snapshot = d.receive_json()
            d.send_text(json.dumps({"type": "ping", "t": 1}))
            d.send_text(json.dumps({"type": "launch_missiles"}))
            with connect_phone(client, pairing) as ws:
                phone.append(hello(ws, pairing))
                ws.send_text(start_msg(scan["id"]))
                phone.append(recv_until(ws, lambda m: m["type"] == "scan_started"))
                ws.send_bytes(b"this is not a frame envelope")
                phone.append(recv_until(ws, lambda m: m["type"] == "error"))
                ws.send_text(json.dumps({"type": "ping", "t": 5}))
                phone.append(recv_until(ws, lambda m: m["type"] == "pong"))
                seq = 0
                while True:
                    seq += 1
                    assert seq < 800, "the guided scan did not finish"
                    ws.send_bytes(frame_bytes(seq))
                    done = False
                    while True:
                        m = ws.receive_json()
                        phone.append(m)
                        if m["type"] == "scan_finished":
                            done = True
                            break
                        if m["type"] == "frame_result" and m["seq"] >= seq:
                            break
                    if done:
                        break
            dash_msgs = _collect_until(d, lambda m: m["type"] == "scan_update" and m["scan"]["status"] == "completed")
        finished = wait_status(client, scan["id"], ("completed",))

    by_type: dict[str, set[str]] = {}
    for m in phone:
        by_type.setdefault(m["type"], set()).update(_keys(m))
    assert {"hello_ack", "scan_started", "error", "pong", "ack", "frame_result", "scan_finished"} <= set(by_type), set(by_type)
    for name, keys in sorted(by_type.items()):
        _check(f"phone WebSocket message '{name}'", keys)

    dash_by_type: dict[str, set[str]] = {"snapshot": _msg_keys(snapshot)}
    for m in dash_msgs:
        if m["type"] == "__binary__":
            frame = decode_frame(m["bytes"], max_bytes=1 << 22)
            _check("dashboard preview envelope header", set(frame.meta))
            continue
        dash_by_type.setdefault(m["type"], set()).update(_msg_keys(m))
    assert {"snapshot", "scan_update", "guidance", "frame", "metrics"} <= set(dash_by_type), set(dash_by_type)
    for name, keys in sorted(dash_by_type.items()):
        _check(f"dashboard WebSocket message '{name}'", keys)

    _check("GET /api/scans/{id} (finished)", _scan_keys(finished))
    assert finished["links"] is not None and all(documented(k) for k in finished["links"])


def test_export_and_result_responses_use_only_documented_fields(tmp_path):
    from tests.test_dashboard_api import completed_scan
    with running(tmp_path) as (client, _):
        scan, _pairing = completed_scan(client)
        sid = scan["id"]
        r = client.post(f"/api/scans/{sid}/export", json={})
        assert r.status_code == 201
        export = r.json()["export"]
        _check("POST /api/scans/{id}/export", _keys(r.json()))
        _check("GET /api/scans/{id}/exports", _keys(client.get(f"/api/scans/{sid}/exports").json()))
        report = client.get(f"/api/exports/{export['id']}/validation").json()
        _check("GET /api/exports/{id}/validation", _keys(report, skip=(("report", "checked"), ("report", "package"))))
        _check("GET /api/scans/{id}/model", _keys(client.get(f"/api/scans/{sid}/model").json(), skip=(("mesh",),)))
        _check("GET /api/scans/{id}/files", _keys(client.get(f"/api/scans/{sid}/files").json()))
        _check("GET /api/scans/{id}/consent", _keys(client.get(f"/api/scans/{sid}/consent").json()))
        _check("GET /api/scans/{id}/events", _keys(client.get(f"/api/scans/{sid}/events").json(), skip=(("events", "data"),)))
        listing = client.get("/api/scans?limit=5").json()
        _check("GET /api/scans", _msg_keys(listing))
        deleted = client.delete(f"/api/scans/{sid}")
        assert deleted.status_code == 200
        _check("DELETE /api/scans/{id}", _keys(deleted.json()))
        err = client.get(f"/api/scans/{sid}")
        assert err.status_code == 404 and err.json()["error"]["code"] == "scan_not_found"
        _check("error body", _keys(err.json()))
