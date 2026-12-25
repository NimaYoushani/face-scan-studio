#!/usr/bin/env python3
"""Start FaceScan Studio (dashboard + phone camera endpoint) on this PC.

    python scripts/run_server.py                        # HTTPS when a certificate is in certificates/, else plain HTTP
    python scripts/run_server.py --open                 # ... and open the dashboard in this PC's browser once it is ready
    python scripts/run_server.py --provider synthetic   # DEMO head, needs no MediaPipe model (no real face is scanned)
    python scripts/run_server.py --check                # run the start-up checks, print them, exit without serving

Why HTTPS: phone browsers only allow the camera on a "secure context". `http://192.168.x.x` is not one, `https://` with
a certificate the phone trusts is.  `python scripts/make_cert.py` creates that certificate (README, section "HTTPS").

Which address to open on this PC: the one printed in the READY box, `https://localhost:8000/` (just `http://` when there is no
certificate). NOT `0.0.0.0`: that is only the address the server listens on ("every network card"), no browser can open it.

Every option also exists as an environment variable:
    FACESCAN_HOST  FACESCAN_PORT  FACESCAN_DATA_DIR  FACESCAN_MODEL_PATH  FACESCAN_PROVIDER  FACESCAN_PUBLIC_HOST
    FACESCAN_CALIBRATION  FACESCAN_PREVIEW  FACESCAN_ADMIN_KEY  FACESCAN_CERT  FACESCAN_KEY
(a command-line option wins over the variable).  Exit code: 0 = ok, 2 = a problem that prevents serving.
"""
from __future__ import annotations

import argparse
import importlib.util
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def _console_safe() -> None:
    """Legacy Windows consoles (cp1252/cp437): never crash on a character - print '?' instead."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def _rel(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


# ------------------------------------------------------------------------------------------------ certificate
class Tls:
    """A certificate/key pair plus what the start-up check found out about it."""

    def __init__(self, cert: Path, key: Path):
        self.cert, self.key = Path(cert), Path(key)
        self.notes: list[str] = []
        self.warnings: list[str] = []


def find_certificate_pair(certs_dir: Path) -> Optional[tuple[Path, Path]]:
    """mkcert writes `<name>.pem` + `<name>-key.pem`, and so does scripts/make_cert.py. The newest pair wins."""
    pairs: list[tuple[Path, Path]] = []
    if certs_dir.is_dir():
        for key in certs_dir.glob("*-key.pem"):
            cert = key.with_name(key.name[: -len("-key.pem")] + ".pem")
            if cert.is_file():
                pairs.append((cert, key))
    pairs.sort(key=lambda p: p[0].stat().st_mtime, reverse=True)
    return pairs[0] if pairs else None


def _name_matches(pattern: str, host: str) -> bool:
    pattern, host = pattern.lower(), host.lower()
    if pattern.startswith("*."):
        return host.endswith(pattern[1:]) and host.count(".") >= pattern.count(".")
    return pattern == host


def inspect_certificate(tls: Tls, phone_hosts: list[str]) -> None:
    """Fill tls.notes / tls.warnings: unreadable, expired, expiring soon, or not valid for the address the phone will use."""
    try:
        from cryptography import x509
    except ImportError:
        tls.notes.append("expiry / address check skipped (pip install cryptography)")
        return
    try:
        cert = x509.load_pem_x509_certificate(tls.cert.read_bytes())
    except Exception as exc:                                              # noqa: BLE001 - any parse problem
        tls.warnings.append(f"cannot read the certificate {tls.cert.name}: {exc}")
        return
    after = getattr(cert, "not_valid_after_utc", None)
    if after is None:                                                     # cryptography < 42
        after = cert.not_valid_after.replace(tzinfo=timezone.utc)
    names: list[str] = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = list(san.get_values_for_type(x509.DNSName)) + [str(i) for i in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        tls.warnings.append("the certificate has no Subject Alternative Name: modern browsers reject it")
    now = datetime.now(timezone.utc)
    if after <= now:
        tls.warnings.append(f"the certificate EXPIRED on {after:%Y-%m-%d}: run  python scripts/make_cert.py")
    elif after - now < timedelta(days=14):
        tls.warnings.append(f"the certificate expires on {after:%Y-%m-%d}: run  python scripts/make_cert.py")
    else:
        tls.notes.append(f"valid until {after:%Y-%m-%d}")
    if names:
        tls.notes.append("covers " + ", ".join(names))
    missing = [h for h in phone_hosts if not any(_name_matches(n, h) for n in names)]
    if missing and names:
        tls.warnings.append("the certificate is NOT valid for " + ", ".join(missing) + " - the phone will refuse it "
                            "(the PC's address changed?). Run  python scripts/make_cert.py")


def resolve_tls(args: argparse.Namespace) -> Optional[Tls]:
    """--no-tls -> None; --cert/--key (or FACESCAN_CERT/KEY) -> those files; else the newest pair in certificates/."""
    if args.no_tls:
        return None
    cert_arg, key_arg = args.cert or os.environ.get("FACESCAN_CERT"), args.key or os.environ.get("FACESCAN_KEY")
    if cert_arg or key_arg:
        if not (cert_arg and key_arg):
            raise SystemExit("error: --cert and --key must be given together")
        cert, key = Path(cert_arg).expanduser(), Path(key_arg).expanduser()
        for p in (cert, key):
            if not p.is_file():
                raise SystemExit(f"error: file not found: {p}")
        return Tls(cert, key)
    certs_dir = Path(args.certs_dir).expanduser() if args.certs_dir else ROOT / "certificates"
    pair = find_certificate_pair(certs_dir)
    return Tls(*pair) if pair else None


# ------------------------------------------------------------------------------------------------ environment checks
def websocket_library() -> Optional[str]:
    for name in ("websockets", "wsproto"):
        if importlib.util.find_spec(name) is not None:
            return name
    return None


def port_problem(host: str, port: int) -> Optional[str]:
    """None when the port can be bound, else the operating system's message."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        try:
            if os.name == "nt":                                           # Windows: SO_REUSEADDR would hide a clash
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, port))
        except OSError as exc:
            return str(exc)
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run_server.py", description="Start the FaceScan Studio server.",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", help="interface to listen on (default 0.0.0.0 = all network cards, needed for the phone)")
    p.add_argument("--port", type=int, help="port (default 8000)")
    p.add_argument("--data-dir", help="where scans, the database and the admin key are kept (default: ./data)")
    p.add_argument("--model", help="path of face_landmarker.task (default: backend/models/face_landmarker.task)")
    p.add_argument("--provider", choices=["mediapipe", "synthetic"],
                   help="landmark engine; 'synthetic' is a DEMO that scans no real face")
    p.add_argument("--calibration", choices=["none", "iris_prior"],
                   help="default calibration of new scans; 'iris_prior' is EXPERIMENTAL and unvalidated")
    p.add_argument("--public-host", help="address the phone should use, if it is not the PC's detected LAN address")
    p.add_argument("--cert", help="certificate file (PEM); default: newest pair in certificates/")
    p.add_argument("--key", help="private key file (PEM) belonging to --cert")
    p.add_argument("--certs-dir", help="folder searched for <name>.pem + <name>-key.pem (default: ./certificates)")
    p.add_argument("--no-tls", action="store_true", help="serve plain HTTP even if a certificate exists")
    p.add_argument("--no-preview", action="store_true", help="do not send the live preview to the dashboard")
    p.add_argument("--hide-key", action="store_true", help="do not print the dashboard key (screen sharing / projector)")
    p.add_argument("--open", action="store_true",
                   help="open the dashboard in this PC's default browser as soon as the server is ready")
    p.add_argument("--access-log", action="store_true", help="log every HTTP request")
    p.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"])
    p.add_argument("--check", action="store_true", help="run the start-up checks, print them and exit")
    p.add_argument("--no-ws-check", action="store_true", help=argparse.SUPPRESS)     # tests only
    return p


def _export_flags(a: argparse.Namespace) -> None:
    """Command-line options become FACESCAN_* variables BEFORE Settings is built, so that the admin key is created
    in the data directory that was asked for (and nowhere else)."""
    values = {"FACESCAN_HOST": a.host, "FACESCAN_PORT": a.port, "FACESCAN_DATA_DIR": a.data_dir,
              "FACESCAN_MODEL_PATH": a.model, "FACESCAN_PROVIDER": a.provider, "FACESCAN_CALIBRATION": a.calibration,
              "FACESCAN_PUBLIC_HOST": a.public_host, "FACESCAN_PREVIEW": "0" if a.no_preview else None}
    for k, v in values.items():
        if v is not None:
            os.environ[k] = str(v)


# ------------------------------------------------------------------------------------------------ "which address do I open?"
class HideListenAddress(logging.Filter):
    """Drop uvicorn's 'Uvicorn running on https://0.0.0.0:8000'.

    People copy that address into the browser, but 0.0.0.0 only means "listen on every network card"; it is not a place a
    browser can go (Windows: ERR_ADDRESS_INVALID), and a bare `0.0.0.0:8000` has no https:// either. The banner above and the
    READY box below give the address that works."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "Uvicorn running on" not in record.getMessage()


def ready_text(url: str, *, https: bool, key_line: Optional[str]) -> str:
    """The box printed once the server really listens: the ONE address to open, the dashboard key, and the three things
    that make a first start look broken (0.0.0.0, a missing https://, the browser's certificate warning)."""
    bar = "=" * 64
    lines = ["", bar, "  READY - open this address in Chrome or Edge on THIS PC:", "", f"      {url}", ""]
    if key_line:
        lines += [f"  {key_line}", ""]
    lines.append("  Do NOT type 0.0.0.0 - that is only where the server listens; no browser can open it.")
    if https:
        lines += ["  Keep the 'https://' in front: with plain 'http://' the page stays empty.",
                  "  'Your connection is not private'?  Click Advanced, then 'Continue to localhost' (once).",
                  "  To remove that warning for good: run trust-certificate.bat (README, section HTTPS)."]
    lines += ["  Stop the server: press Ctrl+C, or close this window.", bar, ""]
    return "\n".join(lines)


def open_in_browser(url: str) -> bool:
    """Open `url` in the default browser. False when that is not possible (no desktop, no browser)."""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False                      # no desktop: `webbrowser` would start a text browser INSIDE this terminal
    try:
        return bool(webbrowser.open(url))
    except Exception:                                                     # noqa: BLE001 - a browser problem is never fatal
        return False


def announce_when_started(server, text: str, url: str, *, open_browser: bool,
                          timeout: float = 600.0, poll: float = 0.2) -> bool:
    """Helper-thread body: print the READY box (and open the browser) the moment the server is really listening.

    uvicorn binds the port only AFTER the application has started, and the application loads the landmark engine first,
    which can take many seconds on a slow PC. A browser opened after a fixed delay can therefore arrive too early and
    get 'connection refused'. So wait for `server.started` instead. Returns False when the server never started."""
    deadline = time.monotonic() + timeout
    while not server.started:
        if server.should_exit or time.monotonic() > deadline:
            return False
        time.sleep(poll)
    print(text, flush=True)
    if open_browser and not open_in_browser(url):
        print("  (No browser could be started automatically - open the address above by hand.)\n", flush=True)
    return True


# ------------------------------------------------------------------------------------------------ main
def main(argv: Optional[list[str]] = None) -> int:
    _console_safe()
    args = build_parser().parse_args(argv)
    _export_flags(args)

    from app.api.common import lan_ips
    from app.config import Settings
    from app.version import APP_NAME, APP_VERSION

    try:
        settings = Settings.from_env()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"error: invalid configuration: {exc}", file=sys.stderr)
        return 2
    tls = resolve_tls(args)
    settings.tls_enabled = tls is not None
    scheme = "https" if tls else "http"

    lan = lan_ips()
    phone_host = settings.public_host or (lan[0] if lan else None)
    problems: list[str] = []
    warnings: list[str] = []

    if tls:
        inspect_certificate(tls, [phone_host] if phone_host else [])
        warnings += [f"certificate: {w}" for w in tls.warnings]
    else:
        warnings.append("HTTP only: a phone browser will NOT allow the camera on http://<PC address>. "
                        "Create a certificate with  python scripts/make_cert.py  and start again.")

    library = websocket_library()
    if library is None and not args.no_ws_check:
        problems.append("no WebSocket library is installed, so the phone could not send frames. "
                        "Run:  pip install -r requirements.txt   (or  pip install \"uvicorn[standard]\")")
    if settings.provider == "mediapipe":
        if importlib.util.find_spec("mediapipe") is None:
            warnings.append("the 'mediapipe' package is not installed (pip install -r requirements.txt): scans cannot start.")
        if not settings.model_path.is_file():
            warnings.append(f"model file missing ({_rel(settings.model_path)}): scans cannot start. "
                            "Run  python scripts/download_model.py   (or start with --provider synthetic for a demo)")
    if not (settings.frontend_dist / "index.html").is_file():
        warnings.append(f"the dashboard is not built ({_rel(settings.frontend_dist)}/index.html is missing): "
                        "cd frontend && npm install && npm run build")
    if phone_host is None:
        warnings.append("no network address found: connect this PC to the Wi-Fi/LAN the phone uses (or pass --public-host)")
    if not args.check:
        bind_error = port_problem(settings.host, settings.port)
        if bind_error:
            problems.append(f"port {settings.port} cannot be used ({bind_error}). Another copy is running? "
                            f"Try  --port {settings.port + 1}")

    # ---------------------------------------------------------------- banner
    def row(label: str, value: str) -> None:
        print(f"  {label:<22}{value}")

    port = settings.port
    default_port = 443 if scheme == "https" else 80
    suffix = "" if port == default_port else f":{port}"
    print()
    print(f"{APP_NAME} {APP_VERSION}  -  local network server")
    print("-" * 64)
    row("Dashboard (this PC)", f"{scheme}://localhost{suffix}/")
    if phone_host:
        shown = f"[{phone_host}]" if ":" in phone_host else phone_host
        row("Phone (same Wi-Fi)", f"{scheme}://{shown}{suffix}/mobile   (use the QR/link of a scan)")
    if len(lan) > 1:
        row("Other addresses", ", ".join(lan[1:]))
    if args.hide_key:
        row("Dashboard key", f"(hidden) in {_rel(settings.data_dir / 'admin_key')}")
    else:
        source = "FACESCAN_ADMIN_KEY" if os.environ.get("FACESCAN_ADMIN_KEY") else _rel(settings.data_dir / "admin_key")
        row("Dashboard key", f"{settings.admin_key}   ({source})")
    row("Data folder", _rel(settings.data_dir))
    if settings.provider == "synthetic":
        row("Landmark engine", "SYNTHETIC DEMO - no real face is scanned; results are labelled synthetic")
    else:
        found = "found" if settings.model_path.is_file() else "MISSING"
        row("Landmark engine", f"MediaPipe Face Landmarker  [{_rel(settings.model_path)}: {found}]")
    if settings.calibration_provider != "none":
        row("Default calibration", f"{settings.calibration_provider}  (EXPERIMENTAL - estimated, not validated)")
    if tls:
        row("Certificate", f"{_rel(tls.cert)}")
        for note in tls.notes:
            row("", note)
    row("WebSocket library", library or "NONE")
    for w in warnings:
        print(f"\n  [!] {w}")
    for p in problems:
        print(f"\n  [x] {p}")
    if os.name == "nt" and not args.check and not problems:
        print("\n  Windows may ask to let Python through the firewall: allow it on PRIVATE networks only.")
    print()

    if problems:
        return 2
    if args.check:
        return 0

    import uvicorn
    from app.main import create_app

    app = create_app(settings)
    options: dict = dict(host=settings.host, port=settings.port, lifespan="on", access_log=args.access_log,
                         log_level=args.log_level, ws_max_size=settings.limits.max_frame_bytes + 65536,
                         timeout_graceful_shutdown=5)
    if tls:
        options.update(ssl_certfile=str(tls.cert), ssl_keyfile=str(tls.key))

    config = uvicorn.Config(app, **options)
    logging.getLogger("uvicorn.error").addFilter(HideListenAddress())        # after Config: it (re)configures logging
    server = uvicorn.Server(config)
    url = f"{scheme}://localhost{suffix}/"
    key_line = (f"Dashboard key: (hidden) in {_rel(settings.data_dir / 'admin_key')}" if args.hide_key
                else f"Dashboard key (type it on the login page):  {settings.admin_key}")
    threading.Thread(target=announce_when_started, name="announce-ready", daemon=True,
                     args=(server, ready_text(url, https=bool(tls), key_line=key_line), url),
                     kwargs=dict(open_browser=args.open)).start()

    print("Press Ctrl+C to stop. A running scan is finished and saved as 'interrupted'.\n", flush=True)
    try:
        server.run()                                          # what uvicorn.run() does, but we keep the `server` handle
    except KeyboardInterrupt:
        pass
    if not server.started:                                    # same exit code uvicorn.run() uses for "could not start"
        return 3
    print(f"\nStopped. Scans are kept in {_rel(settings.data_dir)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
