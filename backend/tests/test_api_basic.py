"""REST basics: health, sign-in, auth guards, errors, security headers, host/origin checks."""
from __future__ import annotations

import pytest

from tests.support.webapp import ADMIN_KEY, create_scan, running


@pytest.fixture()
def app_client(tmp_path):
    with running(tmp_path) as (client, settings):
        yield client, settings


def test_health_is_public_and_minimal(app_client):
    client, _ = app_client
    r = client.get("/api/health", headers={"X-Admin-Key": ""})
    assert r.status_code == 200
    j = r.json()
    assert j["status"] == "ok" and j["provider"]["synthetic"] is True
    assert "path" not in str(j).lower() and "error" not in j["provider"]


def test_api_requires_the_admin_key(app_client):
    client, _ = app_client
    for method, url in (("GET", "/api/scans"), ("POST", "/api/scans"), ("GET", "/api/info"),
                        ("GET", "/api/scans/11111111-1111-4111-8111-111111111111")):
        r = client.request(method, url, headers={"X-Admin-Key": ""})
        assert r.status_code == 401, (method, url, r.text)
        assert r.json()["error"]["code"] == "unauthorized"
    r = client.get("/api/scans", headers={"X-Admin-Key": "wrong-key-wrong-key-wrong"})
    assert r.status_code == 401


def test_failed_key_attempts_are_rate_limited(tmp_path):
    with running(tmp_path) as (client, s):
        codes = [client.get("/api/scans", headers={"X-Admin-Key": f"nope-{i}-nope-nope-nope"}).status_code
                 for i in range(s.limits.login_attempts_per_minute + 3)]
        assert 429 in codes, codes
        r = client.get("/api/scans")                                  # even the right key is refused while blocked
        assert r.status_code == 429 and "Retry-After" in r.headers


def test_cookie_login_flow(tmp_path):
    with running(tmp_path) as (client, _):
        client.headers.pop("X-Admin-Key")
        assert client.get("/api/auth/session").json() == {"authenticated": False}
        bad = client.post("/api/auth/login", json={"key": "x" * 30})
        assert bad.status_code == 401 and bad.json()["error"]["code"] == "bad_key"
        ok = client.post("/api/auth/login", json={"key": ADMIN_KEY})
        assert ok.status_code == 200
        cookie = ok.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert client.get("/api/auth/session").json() == {"authenticated": True}
        assert client.get("/api/scans").status_code == 200
        client.post("/api/auth/logout")
        assert client.get("/api/scans").status_code == 401


def test_create_list_get_scan(app_client):
    client, s = app_client
    scan, pairing = create_scan(client)
    assert scan["status"] == "waiting_for_camera" and scan["synthetic"] is True
    assert pairing["url"].endswith(f"/mobile#s={pairing['session_id']}&t={pairing['token']}")
    assert "?" not in pairing["url"], "the token must live in the URL fragment, not the query string"
    assert pairing["url"].startswith("http://")
    lst = client.get("/api/scans").json()
    assert lst["total"] == 1 and lst["items"][0]["id"] == scan["id"]
    one = client.get(f"/api/scans/{scan['id']}").json()["scan"]
    assert one["pairing"]["active"] is True and one["camera_connected"] is False
    assert "token" not in str(one) and "camera_token" not in str(one), "secrets never appear in scan descriptions"
    assert client.get("/api/scans/not-a-uuid").status_code == 404
    assert client.get("/api/scans?status=bogus").status_code == 400


def test_token_only_stored_as_hash(app_client):
    client, s = app_client
    scan, pairing = create_scan(client)
    import sqlite3
    con = sqlite3.connect(s.db_path)
    (stored,) = con.execute("SELECT camera_token_sha256 FROM scans WHERE id=?", [scan["id"]]).fetchone()
    con.close()
    assert stored and pairing["token"] not in stored and len(stored) == 64


def test_qr_png_decodes_to_the_pairing_url(app_client):
    import cv2
    import numpy as np
    client, _ = app_client
    scan, pairing = create_scan(client)
    r = client.get(f"/api/scans/{scan['id']}/qr.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_GRAYSCALE)
    text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    assert text == pairing["url"]


def test_rotate_pairing_invalidates_the_old_token(app_client):
    client, _ = app_client
    scan, old = create_scan(client)
    new = client.post(f"/api/scans/{scan['id']}/pairing").json()["pairing"]
    assert new["token"] != old["token"] and new["session_id"] == old["session_id"]
    r = client.get(f"/api/camera/{old['session_id']}/config", headers={"Authorization": f"Bearer {old['token']}", "X-Admin-Key": ""})
    assert r.status_code == 401
    r = client.get(f"/api/camera/{new['session_id']}/config", headers={"Authorization": f"Bearer {new['token']}", "X-Admin-Key": ""})
    assert r.status_code == 200


def test_invalid_bodies_are_rejected(app_client):
    client, s = app_client
    assert client.post("/api/scans", content=b"{not json", headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post("/api/scans", json={"calibration": "laser"}).json()["error"]["code"] == "invalid_calibration"
    assert client.post("/api/scans", json={"demo": "yes"}).status_code == 400
    big = b'{"x":"' + b"a" * (s.limits.max_json_body_bytes + 10) + b'"}'
    r = client.post("/api/scans", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    assert client.post("/api/scans", content=b'{"calibration":"none"}', headers={"Content-Type": "text/plain"}).status_code == 415
    r = client.post("/api/scans", content=b'{"a": NaN}', headers={"Content-Type": "application/json"})
    assert r.status_code == 400


def test_error_shape_is_fixed(app_client):
    client, _ = app_client
    for r in (client.get("/api/nope"), client.get("/api/scans/11111111-1111-4111-8111-111111111111"),
              client.put("/api/scans")):
        body = r.json()
        assert set(body) == {"error"} and {"code", "message"} <= set(body["error"]), body


def test_security_headers_everywhere(app_client):
    client, _ = app_client
    for url in ("/api/health", "/", "/mobile"):
        r = client.get(url)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"
        assert "camera=(self)" in r.headers["permissions-policy"]


def test_host_allow_list_blocks_dns_rebinding(tmp_path):
    with running(tmp_path) as (client, _):
        assert client.get("/api/health", headers={"Host": "evil.example.com"}).status_code == 400
        assert client.get("/api/health", headers={"Host": "192.168.1.20:8000"}).status_code == 200
        assert client.get("/api/health", headers={"Host": "localhost:8000"}).status_code == 200
        assert client.get("/api/health", headers={"Host": "[::1]:8000"}).status_code == 200


def test_cross_origin_posts_are_refused(app_client):
    client, _ = app_client
    r = client.post("/api/scans", json={}, headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"
    r = client.post("/api/scans", json={}, headers={"Origin": "http://localhost"})
    assert r.status_code == 201


def test_spa_fallback_and_missing_frontend(app_client, tmp_path):
    client, s = app_client
    r = client.get("/scans/abc")
    assert r.status_code == 503 and "frontend" in r.text, "no build -> explanatory page, not a crash"
    s.frontend_dist.mkdir(parents=True)
    (s.frontend_dist / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    (s.frontend_dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    r = client.get("/scans/abc")
    assert r.status_code == 200 and "<title>x</title>" in r.text and r.headers["cache-control"] == "no-cache"
    assert client.get("/favicon.svg").status_code == 200
    assert client.get("/%2e%2e/%2e%2e/etc/passwd").status_code in (200, 404)
    assert "root:" not in client.get("/..%2f..%2f..%2fetc/passwd").text
    assert client.get("/api/unknown").status_code == 404


def test_info_reports_warnings(app_client):
    client, _ = app_client
    j = client.get("/api/info").json()
    codes = {w["code"] for w in j["warnings"]}
    assert {"insecure_origin", "synthetic_provider", "frontend_not_built"} <= codes
    assert j["provider"]["synthetic"] and j["network"]["tls"] is False
