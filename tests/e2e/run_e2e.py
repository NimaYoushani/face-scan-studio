#!/usr/bin/env python3
"""End-to-end browser test of the whole product (real backend, real built frontend, real Chromium).

    python tests/e2e/run_e2e.py [--out DIR] [--headed] [--only NAME[,NAME]]

What runs
  * the real Starlette app (synthetic landmark provider; the MediaPipe model is not needed) served by uvicorn on a free
    local port, with the test-only WebSocket protocol from ``miniws.py`` when the ``websockets`` package is missing
    (with ``uvicorn[standard]`` installed it uses the normal one);
  * Chromium with a fake camera (``--use-fake-device-for-media-stream``) as the PHONE and a second browser context as the
    OPERATOR dashboard.

Scenarios: login -> pairing -> consent before camera -> live scan -> results (honest units, 3D viewer) -> export + independent
validator -> phone disconnect (scan becomes ``interrupted``) -> cancel -> delete.  Screenshots go to ``--out``.

Exit code 0 = every check passed.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests" / "e2e"))

import uvicorn                                                    # noqa: E402
from playwright.sync_api import Page, sync_playwright           # noqa: E402

FAILS: list[str] = []
CONSOLE: list[str] = []


def ok(cond: bool, msg: str) -> bool:
    print(("  ok    " if cond else "  FAIL  ") + msg, flush=True)
    if not cond:
        FAILS.append(msg)
    return cond


def step(title: str) -> None:
    print(f"\n== {title}", flush=True)


# ------------------------------------------------------------------------------------------------ server
class Server:
    def __init__(self, data_dir: Path, dist: Path):
        os.environ.update({
            "FACESCAN_PROVIDER": "synthetic", "FACESCAN_DATA_DIR": str(data_dir), "FACESCAN_FRONTEND_DIST": str(dist),
            "FACESCAN_PREVIEW": "1", "FACESCAN_HOST": "127.0.0.1",
        })
        from app.config import Settings
        from app.main import create_app
        self.settings = Settings.from_env()
        self.app = create_app(self.settings)
        kwargs: dict = {}
        if importlib.util.find_spec("websockets") is None and importlib.util.find_spec("wsproto") is None:
            from miniws import MiniWebSocketProtocol
            kwargs["ws"] = MiniWebSocketProtocol
            print("  (no websockets/wsproto installed: using the test-only WebSocket protocol)")
        cfg = uvicorn.Config(self.app, host="127.0.0.1", port=0, lifespan="on", log_level="warning",
                             ws_max_size=self.settings.limits.max_frame_bytes + 65536, **kwargs)
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(300):
            if self.server.started:
                break
            time.sleep(0.05)
        if not self.server.started:
            raise RuntimeError("server did not start")
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.admin_key = self.settings.admin_key

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(15)


# ------------------------------------------------------------------------------------------------ helpers
def make_fake_camera_file(path: Path, w: int = 640, h: int = 480, frames: int = 12) -> None:
    """A Y4M clip for Chromium's fake camera: sharp grey texture, no face, no person.

    Chromium's default fake camera is a flat green picture with a moving pie; the quality analyser (sharpness, contrast,
    motion inside the face region) would reject most of it, and the guided scan would stall.  The synthetic landmark
    provider ignores pixels, so only the image-quality metrics see this clip.
    """
    import cv2
    import numpy as np
    from app.engine.demo_frames import textured_frame
    gray = cv2.cvtColor(textured_frame(w, h, None, luma=128.0, contrast=40.0, seed=1), cv2.COLOR_BGR2GRAY)
    uv = np.full((h // 2, w // 2), 128, np.uint8)
    with open(path, "wb") as fh:
        fh.write(f"YUV4MPEG2 W{w} H{h} F15:1 Ip A1:1 C420jpeg\n".encode())
        for _ in range(frames):
            fh.write(b"FRAME\n" + gray.tobytes() + uv.tobytes() + uv.tobytes())


def _console(name: str, m) -> None:
    if m.type not in ("error", "warning"):
        return
    url = (m.location or {}).get("url", "")
    if "Failed to load resource" in m.text and url.endswith("/api/auth/login"):
        return                                                    # the deliberate wrong-key attempt (HTTP 401)
    CONSOLE.append(f"[{name}] console.{m.type}: {m.text} {url}")


def watch(page: Page, name: str) -> None:
    page.on("console", lambda m: _console(name, m))
    page.on("pageerror", lambda e: CONSOLE.append(f"[{name}] pageerror: {e}"))
    page.on("requestfailed", lambda r: CONSOLE.append(f"[{name}] requestfailed: {r.url} {r.failure}"))


def shot(page: Page, out: Path, name: str, full: bool = False) -> None:
    try:
        page.screenshot(path=str(out / f"{name}.png"), full_page=full)
    except Exception as exc:                                      # a screenshot must never fail the test
        print(f"  (screenshot {name} failed: {exc})")


GUM_COUNTER = """
window.__gum = 0;
const _orig = navigator.mediaDevices && navigator.mediaDevices.getUserMedia ? navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices) : null;
if (_orig) navigator.mediaDevices.getUserMedia = (c) => { window.__gum++; return _orig(c); };
"""


def login(op: Page, srv: Server) -> None:
    op.goto(srv.base + "/")
    op.get_by_label("کلید مدیر").fill(srv.admin_key)
    op.get_by_role("button", name="ورود").click()
    op.get_by_role("button", name="ساخت اسکن و کد اتصال گوشی").wait_for(timeout=15000)


def new_scan(op: Page, srv: Server) -> tuple[str, str]:
    """Click 'create scan' on the home page; returns (scan_id, phone_link rewritten to the local origin)."""
    op.goto(srv.base + "/")
    op.get_by_role("button", name="ساخت اسکن و کد اتصال گوشی").click()
    op.wait_for_url(re.compile(r"/scan/[0-9a-f-]{36}$"), timeout=15000)
    scan_id = op.url.rsplit("/", 1)[1]
    op.locator("#pair-url").wait_for(timeout=15000)
    link = op.locator("#pair-url").input_value()
    frag = link.split("#", 1)[1]
    return scan_id, f"{srv.base}/mobile#{frag}"


def start_phone(ph: Page, link: str, out: Path, tag: str, *, store_frames: bool = False) -> None:
    ph.goto(link)
    ph.get_by_text("پیش از روشن شدن دوربین").wait_for(timeout=15000)
    shot(ph, out, f"{tag}_phone_consent")
    ph.get_by_role("checkbox").first.check()
    if store_frames:
        ph.get_by_role("checkbox").nth(1).check()
    ph.get_by_role("button", name="موافقم؛ دوربین را روشن کن").click()
    ph.locator(".phone-instruction").wait_for(timeout=30000)


# ------------------------------------------------------------------------------------------------ scenarios
def scenario_main(browser, srv: Server, out: Path) -> None:
    op_ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="fa-IR", timezone_id="Asia/Tehran")
    ph_ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2,
                                 locale="fa-IR", permissions=["camera"])
    op, ph = op_ctx.new_page(), ph_ctx.new_page()
    watch(op, "operator"), watch(ph, "phone")
    ph.add_init_script(GUM_COUNTER)

    step("1. operator login")
    op.goto(srv.base + "/")
    op.get_by_role("heading", name="ورود اپراتور").wait_for(timeout=15000)
    shot(op, out, "01_login")
    ok(op.locator("#admin-key").get_attribute("type") == "password", "the admin key field is a password field")
    op.get_by_label("کلید مدیر").fill("definitely-wrong-key-0123456789")
    op.get_by_role("button", name="ورود").click()
    op.get_by_role("alert").wait_for(timeout=10000)
    ok(True, "a wrong key shows an error")
    login(op, srv)
    ok(True, "the right key opens the dashboard")
    shot(op, out, "02_home")
    ok("HttpOnly" not in op.evaluate("document.cookie"), "the session cookie is not readable from JavaScript")
    ok(op.evaluate("document.cookie") == "", "document.cookie is empty (the session cookie is HttpOnly)")

    step("2. create a scan and pair the phone")
    scan_id, link = new_scan(op, srv)
    ok(re.search(r"#s=[0-9a-f-]{36}&t=[A-Za-z0-9_-]{16,}$", link) is not None, "the phone link carries session id and token in the URL fragment")
    ok("?" not in link, "the phone link has no query string (nothing secret reaches server logs)")
    op.locator("img[alt]").first.wait_for(timeout=10000)
    shot(op, out, "03_pairing")

    step("3. phone: consent comes BEFORE the camera")
    ph.goto(link)
    ph.get_by_text("پیش از روشن شدن دوربین").wait_for(timeout=15000)
    ok(ph.evaluate("location.hash") == "", "the pairing secret is removed from the phone's address bar")
    ok(ph.evaluate("window.__gum") == 0, "getUserMedia has NOT been called before consent")
    btn = ph.get_by_role("button", name="موافقم؛ دوربین را روشن کن")
    ok(btn.is_disabled(), "the start button is disabled until the required box is ticked")
    boxes = ph.get_by_role("checkbox")
    ok(boxes.count() == 3 and not boxes.nth(1).is_checked() and not boxes.nth(2).is_checked(), "raw-frame storage and training export are OFF by default")
    shot(ph, out, "04_phone_consent")
    boxes.first.check()
    ok(btn.is_enabled(), "ticking the required box enables the button")
    btn.click()
    ph.locator(".phone-instruction").wait_for(timeout=30000)
    ok(ph.evaluate("window.__gum") >= 1, "the camera was requested only after consent")
    shot(ph, out, "05_phone_scanning")

    step("4. dashboard: live view")
    op.locator(".hud").first.wait_for(timeout=20000)
    op.get_by_text("راهنمای فرد").wait_for(timeout=10000)
    time.sleep(4)
    shot(op, out, "06_live")
    hud = op.locator(".hud").first.inner_text()
    ok(re.search(r"\d", hud) is not None, "FPS / latency / drops are shown in the HUD")
    drawn = op.evaluate("""() => { const c = document.querySelector('canvas.vf-overlay'); if (!c) return -1;
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n++; return n; }""")
    ok(drawn > 50, f"the landmark overlay is drawn on the dashboard preview ({drawn} painted pixels)")
    instruction = ph.locator(".phone-instruction").inner_text()
    ok(len(instruction) > 3, f"the phone shows a guidance instruction: «{instruction}»")

    step("5. wait for the guided scan to finish")
    deadline = time.time() + 240
    done = False
    while time.time() < deadline:
        if op.get_by_role("heading", name="مدل سه‌بعدی").count() > 0:
            done = True
            break
        time.sleep(2)
    ok(done, "the scan completed and the results page appeared")
    shot(op, out, "07_live_end")
    if not done:
        return
    ph.get_by_text("اسکن تمام شد").first.wait_for(timeout=15000)
    ok(True, "the phone shows 'scan finished' and released the camera")
    shot(ph, out, "08_phone_done")
    ok(ph.evaluate("document.querySelector('video') === null || document.querySelector('video').srcObject === null"), "the phone's camera stream is stopped")

    step("6. results: honest units, quality, 3D viewer")
    op.wait_for_timeout(1500)
    shot(op, out, "09_results", full=True)
    ok(op.locator(".unit-mm_estimated, .unit-mm_validated").count() == 0, "no value is labelled mm when the scan is not calibrated")
    ok(op.locator(".tbl tbody tr").count() >= 5, f"the measurements table has rows ({op.locator('.tbl tbody tr').count()})")
    ok(op.get_by_text("نمایشی").count() > 0, "the synthetic (demo) origin is stated on the page")
    canvas_px = op.evaluate("""() => { const c = [...document.querySelectorAll('canvas')].find(x => !x.classList.contains('vf-overlay')); if (!c) return -1;
        const g = c.getContext('2d'); if (!g) return -2; const d = g.getImageData(0, 0, c.width, c.height).data; let n = 0, first = [d[0], d[1], d[2]];
        for (let i = 0; i < d.length; i += 4) if (d[i] !== first[0] || d[i+1] !== first[1] || d[i+2] !== first[2]) n++; return n; }""")
    ok(canvas_px > 500, f"the 3D viewer drew a model ({canvas_px} non-background pixels)")
    left = op.get_by_role("button", name=re.compile("چپ"))
    if left.count():
        left.first.click()
        op.wait_for_timeout(400)
        shot(op, out, "10_viewer_left")
        ok(True, "a viewer preset can be clicked")

    step("7. export + independent validation")
    op.get_by_role("button", name="ساخت بستهٔ خروجی و اعتبارسنجی").scroll_into_view_if_needed()
    op.get_by_role("button", name="ساخت بستهٔ خروجی و اعتبارسنجی").click()
    op.locator("a[href*='/api/exports/']").first.wait_for(timeout=60000)
    href = op.locator("a[href*='/api/exports/']").first.get_attribute("href")
    resp = op_ctx.request.get(srv.base + href)
    ok(resp.status == 200 and resp.body()[:2] == b"PK", f"the export ZIP downloads with the session cookie ({len(resp.body())} bytes)")
    from app.validation.validate_scan_package import validate_scan_package
    report = validate_scan_package(resp.body())
    ok(report.valid, "the downloaded package passes the independent validator" + ("" if report.valid else "\n" + report.summary()))
    ok(report.package.get("contains_frames") in (False, None), "the package does not contain raw frames (no separate consent)")
    shot(op, out, "11_export", full=True)
    unauth = browser.new_context().request.get(srv.base + href)
    ok(unauth.status in (401, 403), f"the export is not downloadable without the operator session (HTTP {unauth.status})")

    step("8. the phone link is single-use / expired after the scan")
    ph2 = ph_ctx.new_page()
    ph2.goto(link)
    ph2.get_by_role("alert").wait_for(timeout=15000)
    ok(True, "re-opening the old phone link shows an explanation instead of the camera")
    ok(ph2.evaluate("window.__gum || 0") == 0, "no camera request from a dead link")
    ph2.close()

    step("9. delete")
    op.get_by_role("button", name="حذف این اسکن و همهٔ داده‌هایش").click()
    op.get_by_role("button", name="بله، برای همیشه حذف کن").click()
    op.wait_for_url(srv.base + "/", timeout=15000)
    ok(op.get_by_text(scan_id[:8]).count() == 0, "the deleted scan disappears from the list")
    op_ctx.close(), ph_ctx.close()


def scenario_disconnect(browser, srv: Server, out: Path) -> None:
    step("10. phone disconnects mid-scan -> scan becomes 'interrupted', nothing crashes")
    op_ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="fa-IR")
    ph_ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="fa-IR", permissions=["camera"])
    op, ph = op_ctx.new_page(), ph_ctx.new_page()
    watch(op, "operator2"), watch(ph, "phone2")
    login(op, srv)
    scan_id, link = new_scan(op, srv)
    start_phone(ph, link, out, "d")
    op.locator(".hud").first.wait_for(timeout=20000)
    time.sleep(6)                                                 # let several seconds of the guided scan accumulate
    ph.close()                                                    # the phone vanishes (tab closed / Wi-Fi lost)
    t0 = time.time()
    status = None
    while time.time() - t0 < 45:
        status = op.evaluate(f"fetch('/api/scans/{scan_id}').then(r => r.json()).then(j => j.scan.status)")
        if status in ("interrupted", "failed", "completed"):
            break
        time.sleep(1)
    ok(status == "interrupted", f"the scan ended as 'interrupted' after the phone vanished (status={status}, {time.time() - t0:.1f} s)")
    op.wait_for_timeout(1000)
    shot(op, out, "12_interrupted")
    ok(op.get_by_text("اتصال گوشی قطع شد").count() > 0, "the dashboard names the cause: the phone connection was lost")
    rec = op.evaluate(f"fetch('/api/scans/{scan_id}').then(r => r.json()).then(j => j.scan)")
    ok(rec.get("end_reason") == "camera_disconnected", f"the scan record carries end_reason={rec.get('end_reason')}")
    health = op.evaluate("fetch('/api/health').then(r => r.json())")
    ok(health.get("status") == "ok" or health.get("ok") is True, f"the server is healthy after the disconnect ({health})")
    op_ctx.close(), ph_ctx.close()


def scenario_cancel_and_stop(browser, srv: Server, out: Path) -> None:
    step("11. operator stop (finish early) and cancel")
    op_ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="fa-IR")
    ph_ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="fa-IR", permissions=["camera"])
    op, ph = op_ctx.new_page(), ph_ctx.new_page()
    watch(op, "operator3"), watch(ph, "phone3")
    login(op, srv)
    scan_id, link = new_scan(op, srv)
    start_phone(ph, link, out, "s")
    op.locator(".hud").first.wait_for(timeout=20000)
    time.sleep(8)
    op.get_by_role("button", name="پایان و ساخت نتیجه").click()
    t0 = time.time()
    status = None
    while time.time() - t0 < 60:
        status = op.evaluate(f"fetch('/api/scans/{scan_id}').then(r => r.json()).then(j => j.scan.status)")
        if status in ("completed", "interrupted", "failed"):
            break
        time.sleep(1)
    ok(status in ("completed", "failed", "interrupted"), f"'finish now' ends the scan with a terminal status (status={status})")
    ph.get_by_text(re.compile("اسکن تمام شد|اسکن نیمه‌تمام ماند")).first.wait_for(timeout=15000)
    ok(True, "the phone page shows the end state")
    shot(op, out, "13_stopped")
    # a fresh scan that is cancelled while waiting for the phone
    scan2, _ = new_scan(op, srv)
    cancel = op.get_by_role("button", name=re.compile("لغو"))
    if cancel.count():
        cancel.first.click()
        op.wait_for_timeout(1500)
        st = op.evaluate(f"fetch('/api/scans/{scan2}').then(r => r.json()).then(j => j.scan.status)")
        ok(st == "cancelled", f"a waiting scan can be cancelled (status={st})")
    op_ctx.close(), ph_ctx.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "tests" / "e2e" / "out"))
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    dist = ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        print("frontend/dist is missing - build it first (npm run build  or  npm run build:esbuild)")
        return 2
    only = {x for x in args.only.split(",") if x}
    data_dir = Path(tempfile.mkdtemp(prefix="facescan-e2e-"))
    srv = Server(data_dir, dist)
    print(f"server on {srv.base}  data={data_dir}")
    try:
        with sync_playwright() as pw:
            clip = data_dir / "fake_camera.y4m"
            make_fake_camera_file(clip)
            browser = pw.chromium.launch(headless=not args.headed, args=[
                "--use-fake-device-for-media-stream", f"--use-file-for-fake-video-capture={clip}",
                "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
            for name, fn in (("main", scenario_main), ("disconnect", scenario_disconnect), ("stop", scenario_cancel_and_stop)):
                if only and name not in only:
                    continue
                try:
                    fn(browser, srv, out)
                except Exception as exc:
                    traceback.print_exc()
                    ok(False, f"scenario {name} crashed: {type(exc).__name__}: {str(exc)[:300]}")
            browser.close()
    finally:
        srv.stop()
    step("console / page errors")
    ignorable = ("favicon",)
    errors = [c for c in CONSOLE if not any(i in c for i in ignorable)]
    for c in errors:
        print("   ", c[:300])
    ok(not errors, f"no unexpected console errors, page errors or failed requests ({len(errors)} seen)")
    print("\n" + ("ALL CHECKS PASSED" if not FAILS else f"{len(FAILS)} CHECK(S) FAILED:\n  - " + "\n  - ".join(FAILS)))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
