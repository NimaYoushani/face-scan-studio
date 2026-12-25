#!/usr/bin/env python3
"""Download the MediaPipe Face Landmarker model (`face_landmarker.task`, a few MB) into backend/models/.

    python scripts/download_model.py                                    # official Google download
    python scripts/download_model.py --file ~/Downloads/face_landmarker.task   # you fetched it yourself (browser / VPN)
    python scripts/download_model.py --url https://my-mirror.example/face_landmarker.task
    python scripts/download_model.py --force                            # replace the installed file

This download is the only network access of the whole product: scanning, the dashboard and the exports run entirely on
this PC.  The model is Google's MediaPipe Face Landmarker (Apache-2.0).  Behind a proxy set HTTPS_PROXY first.

After installing, the file is checked (a .task bundle is a ZIP holding .tflite models) and loaded once with the same code
the server uses, so a damaged or wrong file is found here and not in the middle of a scan.
Exit code: 0 = installed and usable, 1 = failed.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/"
             "float16/1/face_landmarker.task")
MIN_BYTES, MAX_BYTES = 500_000, 200_000_000          # sanity window: the real file is a few MB


class DownloadError(RuntimeError):
    pass


def _console_safe() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_bundle(path: Path) -> None:
    """Raise DownloadError unless `path` looks like a MediaPipe .task bundle (a ZIP with at least one .tflite)."""
    size = path.stat().st_size
    if not MIN_BYTES <= size <= MAX_BYTES:
        raise DownloadError(f"unexpected file size ({size} bytes): not a Face Landmarker model "
                            "(an HTML error page saved by a browser or a proxy?)")
    if not zipfile.is_zipfile(path):
        raise DownloadError("the file is not a .task bundle (it is not a ZIP archive)")
    with zipfile.ZipFile(path) as z:
        if not any(n.lower().endswith(".tflite") for n in z.namelist()):
            raise DownloadError("the bundle contains no .tflite model")


def fetch(url: str, target: Path, *, quiet: bool = False, timeout: float = 30.0) -> None:
    """Stream `url` into `target` (a temporary file; the caller moves it into place)."""
    req = urllib.request.Request(url, headers={"User-Agent": "FaceScanStudio-model-downloader/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(target, "wb") as out:      # noqa: S310 - https or file:
            total = int(resp.headers.get("Content-Length") or 0)
            done, last_pct = 0, -1
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_BYTES:
                    raise DownloadError("the download is far larger than a Face Landmarker model; stopped")
                out.write(chunk)
                if total and not quiet:
                    pct = done * 100 // total
                    if pct // 10 != last_pct // 10:
                        print(f"  {pct:3d}%  ({done / 1e6:.1f} / {total / 1e6:.1f} MB)", flush=True)
                        last_pct = pct
    except urllib.error.HTTPError as exc:
        raise DownloadError(f"the server answered HTTP {exc.code} for {url}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise DownloadError(f"cannot download {url}: {reason}") from exc


def install(dest: Path, *, url: Optional[str], file: Optional[Path], force: bool, expected_sha256: Optional[str],
            verify_load: bool, quiet: bool = False) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and not force:
        check_bundle(dest)
        if not quiet:
            print(f"Already installed: {dest}\n  sha256 {sha256_of(dest)}\n  (use --force to download again)")
        if verify_load:
            load_check(dest, quiet=quiet)
        return dest
    part = dest.with_name(dest.name + ".part")
    try:
        if file is not None:
            if not file.is_file():
                raise DownloadError(f"file not found: {file}")
            shutil.copyfile(file, part)
        else:
            source = url or MODEL_URL
            if not quiet:
                print(f"Downloading {source}")
            fetch(source, part, quiet=quiet)
        check_bundle(part)
        digest = sha256_of(part)
        if expected_sha256 and digest.lower() != expected_sha256.lower():
            raise DownloadError(f"sha256 mismatch: expected {expected_sha256}, got {digest}")
        os.replace(part, dest)
    finally:
        if part.exists():
            part.unlink()
    if not quiet:
        print(f"Installed {dest}  ({dest.stat().st_size / 1e6:.1f} MB)\n  sha256 {digest}")
    if verify_load:
        load_check(dest, quiet=quiet)
    return dest


def load_check(path: Path, *, quiet: bool = False) -> None:
    """Load the model with the server's own provider class and run it once on a blank picture."""
    try:
        import numpy as np
        from app.engine.face_landmarker import ModelUnavailable, MediaPipeProvider
    except ImportError as exc:
        if not quiet:
            print(f"  (load test skipped: {exc}; install the requirements first: pip install -r requirements.txt)")
        return
    try:
        provider = MediaPipeProvider(path)
    except ModelUnavailable as exc:
        raise DownloadError(f"the file was saved but could not be loaded: {exc}") from exc
    try:
        provider.detect(np.zeros((256, 256, 3), np.uint8), 1)             # no face in a black picture: result None
    except Exception as exc:                                              # noqa: BLE001
        raise DownloadError(f"the model loaded but failed on a test picture: {exc}") from exc
    finally:
        provider.close()
    if not quiet:
        print(f"  load test passed (mediapipe {provider.info.mediapipe_version})")


def main(argv: Optional[list[str]] = None) -> int:
    _console_safe()
    p = argparse.ArgumentParser(prog="download_model.py", description="Install the MediaPipe Face Landmarker model.",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dest", default=os.environ.get("FACESCAN_MODEL_PATH") or str(ROOT / "backend" / "models" / "face_landmarker.task"),
                   help="where to put the model (default: backend/models/face_landmarker.task)")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--url", help="download from this URL instead of the official one")
    src.add_argument("--file", type=Path, help="install a file you already downloaded")
    p.add_argument("--sha256", help="refuse the file unless it has this SHA-256")
    p.add_argument("--force", action="store_true", help="replace an installed model")
    p.add_argument("--no-load-test", action="store_true", help="do not load the model after installing")
    a = p.parse_args(argv)
    try:
        install(Path(a.dest).expanduser(), url=a.url, file=a.file, force=a.force, expected_sha256=a.sha256,
                verify_load=not a.no_load_test)
    except DownloadError as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        if "cannot download" in str(exc) or "HTTP" in str(exc):
            print("\nIf this network blocks the download: fetch the file on another connection (browser or VPN) from\n"
                  f"  {MODEL_URL}\nand install it with\n  python scripts/download_model.py --file <path of the downloaded file>",
                  file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
