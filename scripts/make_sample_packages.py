#!/usr/bin/env python3
"""Build the two sample scan packages in samples/ (spec section 35.3, item 7).

    python scripts/make_sample_packages.py [--out samples] [--iris-mm 12.2] [--fast] [--readme-only]

Afterwards the tables of <out>/README.md (between the GENERATED markers) are rewritten from the new ZIP files and from the
synthetic head's known geometry; `--readme-only` does just that for the ZIPs that are already there.

How: the REAL product flow is run on the synthetic demo head - the dashboard's "demo scan" (guided scan, quality analysis,
pose, fusion, measurements, 3D model, previews), then "export" (manifest, checksums, report), then the independent validator -
all through the same HTTP API the dashboard uses.  No person was scanned: every file says so (`synthetic: true`, a watermark
on the preview pictures, the report's header).

  sample_no_metric_calibration.zip         calibration none: distances are ratios / relative units, NO millimetre value
  sample_experimental_metric_calibration.zip   calibration iris_prior: millimetre values labelled `metric_estimated`
                                           (EXPERIMENTAL, not validated) with an uncertainty on every value

The synthetic head's TRUE iris diameter is --iris-mm (default 12.2); the estimator assumes 11.7 mm +- 0.5 (population average),
so the estimated scale is a few percent off - on purpose: an estimate is not a measurement, and the uncertainty says so.

Each ZIP is validated again, from the file on disk, by app.validation.validate_scan_package; exit code 1 if one is invalid.
"""
from __future__ import annotations

import argparse
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

SAMPLES = (
    ("sample_no_metric_calibration.zip", "none"),
    ("sample_experimental_metric_calibration.zip", "iris_prior"),
)
ADMIN_KEY = "sample-generator-key-0123456789abcdef"


def _console_safe() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def build_samples(out_dir: Path, *, iris_mm: float = 12.2, fast: bool = False,
                  timeout_s: float = 240.0) -> list[tuple[Path, object]]:
    """Create the sample ZIPs in `out_dir`; returns [(path, ValidationReport)].
    The demo feeder runs at its normal 10 frames/s (about 35 s per sample) so that the capture statistics in the package
    look like a real session; `fast=True` runs it at 150 frames/s (tests)."""
    from starlette.testclient import TestClient

    from app.config import Settings
    from app.engine.face_landmarker import ProviderStatus, SyntheticProvider
    from app.main import create_app
    from app.validation import validate_scan_package

    class SteppedProvider(SyntheticProvider):
        """The head script advances 0.1 s per PROCESSED frame, not with the wall clock: the demo can run at full speed
        and the result does not depend on how fast this computer is."""

        def __init__(self, **kw):
            super().__init__(**kw)
            self._n = 0

        def detect(self, frame_bgr, timestamp_ms):
            self._n += 1
            return super().detect(frame_bgr, 1000 + self._n * 100)

    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[tuple[Path, object]] = []
    with tempfile.TemporaryDirectory(prefix="facescan-samples-") as tmp:
        tmp_path = Path(tmp)
        settings = Settings()
        settings.data_dir, settings.storage_dir = tmp_path / "data", tmp_path / "storage"
        settings.frontend_dist = tmp_path / "dist"
        settings.admin_key, settings.provider = ADMIN_KEY, "synthetic"
        proto = SyntheticProvider(iris_diameter_mm=iris_mm)
        status = ProviderStatus(True, "synthetic", True, None, proto.info)
        app = create_app(settings, provider_factory=lambda: SteppedProvider(iris_diameter_mm=iris_mm), provider_status=status)
        with TestClient(app, base_url="http://localhost") as client:
            client.headers["X-Admin-Key"] = ADMIN_KEY
            if fast:
                client.app.state.ctx.manager.demo_fps = 150.0
            for filename, calibration in SAMPLES:
                r = client.post("/api/scans", json={"demo": True, "calibration": calibration})
                if r.status_code != 201:
                    raise RuntimeError(f"cannot start the demo scan: HTTP {r.status_code} {r.text}")
                scan_id = r.json()["scan"]["id"]
                deadline, state = time.monotonic() + timeout_s, {}
                while time.monotonic() < deadline:
                    state = client.get(f"/api/scans/{scan_id}").json()["scan"]
                    if state["status"] in ("completed", "failed", "interrupted", "cancelled", "expired"):
                        break
                    time.sleep(0.2)
                if state.get("status") != "completed":
                    raise RuntimeError(f"the demo scan for '{calibration}' did not complete: {state.get('status')} {state.get('error')}")
                r = client.post(f"/api/scans/{scan_id}/export", json={})
                if r.status_code != 201:
                    raise RuntimeError(f"export failed: HTTP {r.status_code} {r.text}")
                dl = client.get(r.json()["export"]["download_url"])
                if dl.status_code != 200:
                    raise RuntimeError(f"download failed: HTTP {dl.status_code}")
                path = out_dir / filename
                path.write_bytes(dl.content)
                results.append((path, validate_scan_package(path, schemas_dir=ROOT / "schemas")))
    return results


def describe(path: Path) -> list[str]:
    """A few lines about what is inside (for the console and for checking the README against reality)."""
    import json
    import zipfile
    with zipfile.ZipFile(path) as z:
        meas = json.loads(z.read("measurements.json"))
        cal = json.loads(z.read("calibration.json"))
        scan = json.loads(z.read("scan.json"))
        names = [i.filename for i in z.infolist()]
    counts: dict[str, int] = {}
    for m in meas["measurements"]:
        key = f"{m['unit']}/{m['status']}"
        counts[key] = counts.get(key, 0) + 1
    profile = cal["profile"]
    lines = [f"  files: {len(names)}   calibration: {profile['status']} (method {profile['method']}, "
             f"experimental {profile['experimental']})   synthetic: {scan['engine']['synthetic']}",
             "  measurements by unit/status: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))]
    return lines


# ------------------------------------------------------------------------------------------------------------------
# samples/README.md: every NUMBER in it sits between the GENERATED markers and is computed from the ZIP files (and from the
# synthetic head's known geometry), never typed by hand - so the document cannot drift away from the files.
BLOCKS = ("properties", "accuracy")
DEFAULT_IRIS_MM = 12.2


# the generated "accuracy" block states the head's true iris diameter in this sentence; --readme-only (and the test)
# read it back, because the packages themselves do not know the truth
IRIS_SENTENCE = re.compile(r"قطر واقعی عنبیهٔ سر مصنوعی `([0-9]+(?:\.[0-9]+)?)` mm")


def iris_from_readme(text: str) -> float:
    found = IRIS_SENTENCE.search(text)
    return float(found.group(1)) if found else DEFAULT_IRIS_MM


def _marks(name: str) -> tuple[str, str]:
    return (f"<!-- BEGIN GENERATED: {name} (scripts/make_sample_packages.py) -->", f"<!-- END GENERATED: {name} -->")


def ground_truth(iris_mm: float = DEFAULT_IRIS_MM) -> dict[str, float]:
    """The synthetic head's TRUE values by measurement id (`m_face_width` ... in mm, ratios dimensionless) and
    `face_width_mm`.  Computed from the head's known geometry with the same landmark pairs the engine uses, so a
    difference to the package is the pipeline's estimation error (simulated landmark noise, view fusion, the iris-prior
    scale) and not a difference of definitions."""
    import numpy as np

    from app.engine import landmark_map as lm
    from app.engine.face_landmarker import SyntheticProvider
    from app.engine.landmark_mapper import DERIVED_DEFS
    from app.engine.measurement_engine import DISTANCES, RATIOS, THIRDS

    pts = np.asarray(SyntheticProvider(iris_diameter_mm=iris_mm).face.points_mm, dtype=float)   # 478 x 3, millimetres
    named = {n: pts[i] for n, i in lm.SEMANTIC.items() if i < len(pts)}
    for name, inputs, _ in DERIVED_DEFS:
        named[name] = np.mean([named[i] for i in inputs], axis=0)
    out: dict[str, float] = {}
    for d in DISTANCES:
        out[f"m_{d.key}"] = float(np.linalg.norm(named[d.a] - named[d.b]))
    fw = out["m_face_width"]
    out["face_width_mm"] = fw
    for r in RATIOS:
        out[f"m_{r.key}"] = out[f"m_{r.numerator}"] / out[f"m_{r.denominator}"]
    segs = [(key, abs(float(named[top][1] - named[bottom][1]))) for key, _, top, bottom in THIRDS]
    total = sum(s for _, s in segs)
    for key, s in segs:
        out[f"m_{key}"] = s / total
    pairs = lm.MIRROR_PAIRS[(lm.MIRROR_PAIRS < len(pts)).all(axis=1)]          # same definition as the engine's symmetry
    right, left = pts[pairs[:, 0]], pts[pairs[:, 1]]
    normal = (left - right).mean(axis=0)
    normal /= np.linalg.norm(normal)
    centre = ((left + right) / 2.0).mean(axis=0)
    reflected = right - 2.0 * ((right - centre) @ normal)[:, None] * normal[None, :]
    out["m_bilateral_symmetry"] = 1.0 - float(np.linalg.norm(left - reflected, axis=1).mean()) / fw
    return out


def _load_package(path: Path) -> dict:
    import json
    import zipfile
    with zipfile.ZipFile(path) as z:
        doc = {n[:-5]: json.loads(z.read(n)) for n in ("scan.json", "measurements.json", "calibration.json",
                                                       "quality.json", "manifest.json")}
        doc["names"] = [i.filename for i in z.infolist()]
    doc["size_kb"] = round(path.stat().st_size / 1024)
    return doc


def _pct(x: float) -> str:
    return f"{x * 100:+.1f}%"


def render_blocks(directory: Path, iris_mm: float = DEFAULT_IRIS_MM) -> dict[str, str]:
    """Markdown (without the markers) of the generated blocks of samples/README.md, built from the two ZIPs in `directory`:
    "properties" (the two packages side by side) and "accuracy" (sample B against the head's true geometry)."""
    from app.validation import validate_scan_package

    path_a, path_b = (directory / name for name, _ in SAMPLES)
    pkg_a, pkg_b = _load_package(path_a), _load_package(path_b)
    verdict = {p: validate_scan_package(p, schemas_dir=ROOT / "schemas") for p in (path_a, path_b)}
    truth = ground_truth(iris_mm)
    fw_true = truth["face_width_mm"]

    def mm_summary(pkg: dict) -> str:
        mm = [m for m in pkg["measurements"]["measurements"] if m["unit"] == "mm"]
        statuses = "، ".join(f"`{s}`" for s in sorted({m["status"] for m in mm}))
        return (f"{len(mm)} مورد؛ مقدار عددی: {sum(m['value'] is not None for m in mm)}؛ "
                f"عدم‌قطعیت: {sum(m['uncertainty'] is not None for m in mm)}؛ وضعیت: {statuses}")

    def ratio_summary(pkg: dict) -> str:
        r = [m for m in pkg["measurements"]["measurements"] if m["unit"] == "ratio"]
        return f"{len(r)} مورد؛ وضعیت: " + "، ".join(f"`{s}`" for s in sorted({m['status'] for m in r}))

    def scale(pkg: dict) -> str:
        s = pkg["calibration"]["profile"]["scale"]
        if not s:
            return "ندارد (`scale: null`)"
        return (f"`{s['mm_per_relative_unit']:.2f}` mm به‌ازای «عرض صورت = 1»؛ "
                f"عدم‌قطعیت نسبی ±`{s['relative_uncertainty_1sigma'] * 100:.1f}%`")

    def counts(pkg: dict) -> str:
        c = pkg["scan"]["capture"]["frame_counts"]
        e = pkg["quality"]["frame_counts"]["frames_eligible"]
        return f"{c['frames_received']} / {c['frames_processed']} / {c['frames_dropped']} / {e}"

    rows = [
        ("فایل", f"`{path_a.name}`", f"`{path_b.name}`"),
        ("اندازهٔ فایل", f"{pkg_a['size_kb']} KB", f"{pkg_b['size_kb']} KB"),
        ("`scan_id`", f"`{pkg_a['scan']['scan_id']}`", f"`{pkg_b['scan']['scan_id']}`"),
        ("زمان ساخت (UTC)", f"`{pkg_a['manifest']['created_at']}`", f"`{pkg_b['manifest']['created_at']}`"),
        ("روش کالیبراسیون (`method`)", f"`{pkg_a['calibration']['profile']['method']}`",
         f"`{pkg_b['calibration']['profile']['method']}`"),
        ("`calibration_status`", f"`{pkg_a['manifest']['calibration_status']}`",
         f"`{pkg_b['manifest']['calibration_status']}`"),
        ("`experimental` / `validation_status`",
         f"`{str(pkg_a['calibration']['profile']['experimental']).lower()}` / "
         f"`{pkg_a['calibration']['profile']['validation_status']}`",
         f"`{str(pkg_b['calibration']['profile']['experimental']).lower()}` / "
         f"`{pkg_b['calibration']['profile']['validation_status']}`"),
        ("مقیاس", scale(pkg_a), scale(pkg_b)),
        ("اندازه‌های میلی‌متری", mm_summary(pkg_a), mm_summary(pkg_b)),
        ("نسبت‌ها و شاخص‌های بی‌بعد", ratio_summary(pkg_a), ratio_summary(pkg_b)),
        ("`quality.status`", f"`{pkg_a['quality']['status']}`", f"`{pkg_b['quality']['status']}`"),
        ("فریم: دریافتی / پردازش‌شده / افتاده / واجد شرایط", counts(pkg_a), counts(pkg_b)),
        ("نمای به‌کاررفته در مدل نهایی", str(pkg_a["scan"]["engine"]["fusion"]["views"]),
         str(pkg_b["scan"]["engine"]["fusion"]["views"])),
        ("مدل سه‌بعدی: رأس / مثلث / نقطهٔ نشانه",
         " / ".join(str(pkg_a["scan"]["mesh"][k]) for k in ("vertex_count", "triangle_count", "landmark_count")),
         " / ".join(str(pkg_b["scan"]["mesh"][k]) for k in ("vertex_count", "triangle_count", "landmark_count"))),
        ("واحد در `face_model.glb` / `geometry.ply`",
         f"`{pkg_a['scan']['mesh']['unit_glb']}` / `{pkg_a['scan']['mesh']['unit_ply']}`",
         f"`{pkg_b['scan']['mesh']['unit_glb']}` / `{pkg_b['scan']['mesh']['unit_ply']}`"),
        ("تعداد فایل در ZIP", str(len(pkg_a["names"])), str(len(pkg_b["names"]))),
        ("نتیجهٔ اعتبارسنج مستقل", f"`{verdict[path_a].summary()}`", f"`{verdict[path_b].summary()}`"),
    ]
    out = ["| | بستهٔ بدون کالیبراسیون | بستهٔ کالیبراسیون آزمایشی |", "|---|---|---|"]
    out += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    properties = "\n".join(out)
    out = []

    # --- sample B against the head's true geometry ------------------------------------------------------------------
    prof = pkg_b["calibration"]["profile"]
    par, sc = prof["parameters"], prof["scale"]
    iris_true_rel = iris_mm / fw_true
    prior_err = par["iris_prior_mm"] / iris_mm - 1.0
    meas_err = par["measured_iris_diameter_relative_unit"] / iris_true_rel - 1.0
    scale_err = sc["mm_per_relative_unit"] / fw_true - 1.0
    out += [f"**از کجا می‌آید خطای مقیاس در بستهٔ کالیبراسیون آزمایشی؟** قطر واقعی عنبیهٔ سر مصنوعی `{iris_mm}` mm است "
            f"و برآوردگر میانگین جمعیت را فرض می‌کند (`{par['iris_prior_mm']}` mm ± `{par['iris_prior_sd_mm']}`):",
            "",
            f"- اثر فرض میانگین: `{par['iris_prior_mm']} / {iris_mm}` ← خطای `{_pct(prior_err)}`",
            f"- قطر عنبیه، اندازه‌گیری‌شده در واحد عرض صورت: `{par['measured_iris_diameter_relative_unit']:.4f}` "
            f"در برابر مقدار درست `{iris_true_rel:.4f}` ← `{_pct(meas_err)}` (اثر روی مقیاس: `{_pct(1 / (1 + meas_err) - 1)}`)",
            f"- حاصل: مقیاس برآوردشده `{sc['mm_per_relative_unit']:.2f}` mm در برابر عرض واقعی صورت `{fw_true:.2f}` mm ← "
            f"`{_pct(scale_err)}`؛ همین خطا روی هر ده مقدار mm اثر می‌گذارد.",
            ""]

    by_id = {m["id"]: m for m in pkg_b["measurements"]["measurements"]}
    mm_rows, ratio_rows, sig_multiples = [], [], []
    for mid, m in by_id.items():
        t = truth[mid]
        est, sig = m["value"], (m["uncertainty"] or {}).get("value")
        k = abs(est - t) / sig if sig else float("nan")
        sig_multiples.append(k)
        nd = 2 if m["unit"] == "mm" else 4
        cells = [f"{m['name_fa']} (`{m['key']}`)", f"{est:.{nd}f}", f"{sig:.{nd}f}", f"{t:.{nd}f}", _pct(est / t - 1), f"{k:.2f}"]
        if m["unit"] == "mm":          # shape error: the same distance in face-width units, i.e. without the scale
            cells.append(_pct(m["relative"]["value"] / (t / fw_true) - 1))
            mm_rows.append("| " + " | ".join(cells) + " |")
        else:
            ratio_rows.append("| " + " | ".join(cells) + " |")
    out += ["| اندازه (mm) | تخمین | ±1σ | مقدار درست | خطا | خطا÷σ | خطای شکل (بدون مقیاس) |",
            "|---|---:|---:|---:|---:|---:|---:|"] + mm_rows
    out += ["", "| نسبت / شاخص | تخمین | ±1σ | مقدار درست | خطا | خطا÷σ |", "|---|---:|---:|---:|---:|---:|"] + ratio_rows

    n = len(sig_multiples)
    within1 = sum(k <= 1.0 for k in sig_multiples)
    within2 = sum(k <= 2.0 for k in sig_multiples)
    mm_errors = [abs(m["value"] / truth[mid] - 1) for mid, m in by_id.items() if m["unit"] == "mm"]
    ratios_a = {m["id"]: m["value"] for m in pkg_a["measurements"]["measurements"] if m["unit"] == "ratio"}
    ratios_b = {m["id"]: m["value"] for m in by_id.values() if m["unit"] == "ratio"}
    same = ratios_a == ratios_b
    worst_key, worst_shape, worst_final = max(
        ((m["key"], m["relative"]["value"] / (truth[mid] / fw_true) - 1, m["value"] / truth[mid] - 1)
         for mid, m in by_id.items() if m["unit"] == "mm"), key=lambda r: abs(r[1]))
    out += ["",
            f"**خلاصه:** {within1} از {n} مقدار داخل ±1σ و {within2} از {n} داخل ±2σ از مقدار درست‌اند. "
            f"میانگین قدر مطلق خطای ده مقدار mm: `{sum(mm_errors) / len(mm_errors) * 100:.1f}%` "
            f"(بیشینه `{max(mm_errors) * 100:.1f}%`). "
            + ("مقدار همهٔ نسبت‌ها و شاخص‌های بی‌بعد در دو بسته دقیقاً یکی است: کالیبراسیون فقط مقدار mm را تغییر می‌دهد."
               if same else "مقدار نسبت‌ها در دو بسته یکی نیست."),
            "",
            f"بیشترین خطای شکل را `{worst_key}` دارد (`{_pct(worst_shape)}`)؛ خطای نهایی mm آن `{_pct(worst_final)}` است، "
            f"چون خطای شکل و خطای مقیاس (`{_pct(scale_err)}`) می‌توانند همدیگر را تا حدی خنثی یا تقویت کنند. "
            "کوچک‌بودن خطای نهایی یک مقدار دلیل دقت آن نیست."]
    return {"properties": properties, "accuracy": "\n".join(out)}


def update_readme(readme: Path, blocks: dict[str, str]) -> bool:
    """Replace the generated blocks of samples/README.md (each between its own pair of markers).
    False (and nothing written): the file does not exist or a marker is missing."""
    if not readme.is_file():
        return False
    text = readme.read_text(encoding="utf-8")
    for name in BLOCKS:
        begin, end = _marks(name)
        i, j = text.find(begin), text.find(end)
        if i < 0 or j < i:
            return False
        text = text[:i] + begin + "\n\n" + blocks[name].strip("\n") + "\n\n" + end + text[j + len(end):]
    if text != readme.read_text(encoding="utf-8"):
        readme.write_text(text, encoding="utf-8")
    return True


def generated_blocks(text: str) -> dict[str, str]:
    """The generated blocks found in a samples README text (without markers, stripped); a missing block is absent."""
    found = {}
    for name in BLOCKS:
        begin, end = _marks(name)
        i, j = text.find(begin), text.find(end)
        if 0 <= i < j:
            found[name] = text[i + len(begin):j].strip("\n")
    return found


def main(argv: Optional[list[str]] = None) -> int:
    _console_safe()
    p = argparse.ArgumentParser(prog="make_sample_packages.py", description="Build the two sample scan packages.",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=str(ROOT / "samples"), help="output folder (default: ./samples)")
    p.add_argument("--readme-only", action="store_true",
                   help="do not build anything: only refresh the generated tables of <out>/README.md from the ZIPs already there")
    p.add_argument("--iris-mm", type=float, default=None,
                   help=f"true iris diameter of the synthetic head (default {DEFAULT_IRIS_MM}; with --readme-only: the value "
                        "already stated in the README)")
    p.add_argument("--fast", action="store_true", help="run the demo at 150 frames/s (seconds instead of a minute; the capture "
                                                       "statistics in the package then look unrealistically fast)")
    a = p.parse_args(argv)
    out_dir = Path(a.out)
    readme = out_dir / "README.md"
    iris_mm = a.iris_mm
    if iris_mm is None:
        iris_mm = iris_from_readme(readme.read_text(encoding="utf-8")) if a.readme_only and readme.is_file() else DEFAULT_IRIS_MM
    if a.readme_only:
        missing = [name for name, _ in SAMPLES if not (out_dir / name).is_file()]
        if missing:
            print(f"error: not found in {out_dir}: {', '.join(missing)}", file=sys.stderr)
            return 1
        results = []
    else:
        print("Building the samples (about a minute at the demo's normal speed) ...", flush=True)
        try:
            results = build_samples(out_dir, iris_mm=iris_mm, fast=a.fast)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    bad = 0
    for path, report in results:
        print(f"{path.name}  ({path.stat().st_size / 1024:.0f} KB)")
        for line in describe(path):
            print(line)
        print("  " + report.summary().replace("\n", "\n  "))
        bad += 0 if report.valid else 1
    if results:
        print(f"\n{len(results) - bad}/{len(results)} packages valid.")
    if bad:
        return 1
    if update_readme(readme, render_blocks(out_dir, iris_mm)):
        print(f"{readme}: the generated tables were refreshed from the ZIP files.")
    elif a.readme_only:
        print(f"error: {readme} does not exist or has no generated-tables markers", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
