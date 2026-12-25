"""The committed sample packages (samples/*.zip) and samples/README.md (spec 35.3, deliverable 7).

* both ZIPs pass the independent validator - as a library call, strictly, and from the command line (without a Python
  warning on stderr); a tampered copy does not;
* the data-honesty rules are visible in them: no mm without calibration; mm only as an estimate, with uncertainty, with
  the experimental label; no `validated_metric`; no raw frames / training data;
* the generated tables of samples/README.md are exactly what the generator computes from the ZIPs right now;
* the estimates of the experimental sample agree with the synthetic head's TRUE geometry within 2 sigma (a regression
  test for the whole measurement chain on simulated data - not a statement about real faces);
* the generator itself works: a fast build produces two valid packages and refreshes a README copy.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile

import pytest

from app.validation import validateScanPackage
from tests.support.scripts import BACKEND, SAMPLES, load_script

NO_CAL, IRIS = "sample_no_metric_calibration.zip", "sample_experimental_metric_calibration.zip"
README = SAMPLES / "README.md"


@pytest.fixture(scope="module")
def gen():
    return load_script("make_sample_packages")


def read_json(zip_name: str, member: str):
    with zipfile.ZipFile(SAMPLES / zip_name) as z:
        return json.loads(z.read(member))


def measurements(zip_name: str) -> dict[str, dict]:
    return {m["id"]: m for m in read_json(zip_name, "measurements.json")["measurements"]}


# ================================================================================================ validity
@pytest.mark.parametrize("name", [NO_CAL, IRIS])
def test_committed_samples_validate_cleanly(name):
    rep = validateScanPackage(SAMPLES / name)
    assert rep.valid and not rep.issues, rep.summary()
    assert validateScanPackage(SAMPLES / name, strict=True).valid
    with zipfile.ZipFile(SAMPLES / name) as z:
        assert len(z.namelist()) == 15
        assert not [n for n in z.namelist() if n.startswith(("frames/", "training/"))]
    manifest = read_json(name, "manifest.json")
    assert manifest["synthetic"] is True
    assert manifest["contains"] == {"frames": False, "training_data": False, "report_pdf": True}


def run_cli(*args):
    return subprocess.run([sys.executable, "-m", "app.validation", *args], cwd=BACKEND, capture_output=True, text=True,
                          timeout=120)


@pytest.mark.parametrize("name", [NO_CAL, IRIS])
def test_command_line_validator_is_quiet_and_exits_zero(name):
    done = run_cli(str(SAMPLES / name), "--strict")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("VALID - 0 error(s), 0 warning(s)")
    assert done.stderr == "", done.stderr              # in particular: no RuntimeWarning from runpy
    machine = json.loads(run_cli(str(SAMPLES / name), "--json").stdout)
    assert machine["valid"] is True and machine["error_count"] == 0 and machine["checked"]["zip_entries"] == 15


def test_command_line_validator_rejects_a_tampered_copy(tmp_path):
    bad = tmp_path / "tampered.zip"
    with zipfile.ZipFile(SAMPLES / NO_CAL) as zin, zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "measurements.csv":
                data = data.replace(b"1.373", b"1.999", 1)
                assert b"1.999" in data
            zout.writestr(info.filename, data)
    done = run_cli(str(bad))
    assert done.returncode == 1
    assert "INVALID" in done.stdout and "manifest.checksum_mismatch" in done.stdout


def test_command_line_validator_rejects_garbage_and_missing_files(tmp_path):
    junk = tmp_path / "junk.zip"
    junk.write_text("not a zip", encoding="utf-8")
    assert run_cli(str(junk)).returncode == 1
    assert run_cli(str(tmp_path / "missing.zip")).returncode == 1


# ================================================================================================ honesty rules
def test_uncalibrated_sample_has_no_millimetre_value():
    cal = read_json(NO_CAL, "calibration.json")["profile"]
    assert (cal["method"], cal["status"], cal["scale"]) == ("none", "not_calibrated", None)
    mm = [m for m in measurements(NO_CAL).values() if m["unit"] == "mm"]
    assert len(mm) == 10
    for m in mm:
        assert m["value"] is None and m["uncertainty"] is None and m["status"] == "not_calibrated", m["id"]
        assert m["relative"]["unit"] == "ratio" and m["relative"]["value"] > 0       # the relative size is still there
    assert {m["status"] for m in measurements(NO_CAL).values() if m["unit"] == "ratio"} == {"available"}


def test_calibrated_sample_is_labelled_experimental_and_carries_uncertainty():
    prof = read_json(IRIS, "calibration.json")["profile"]
    assert (prof["method"], prof["status"], prof["experimental"], prof["validation_status"]) == \
        ("iris_prior", "metric_estimated", True, "not_validated")
    mm = [m for m in measurements(IRIS).values() if m["unit"] == "mm"]
    assert len(mm) == 10
    for m in mm:
        assert m["status"] == "estimated" and m["value"] > 0, m["id"]
        assert m["uncertainty"]["unit"] == "mm" and m["uncertainty"]["value"] > 0 and m["uncertainty"]["kind"] == "estimated_1sigma"
        assert "experimental_calibration" in [w["code"] for w in m["warnings"]]
        assert m["calibration_profile_id"] == prof["id"]


def test_validated_metric_is_never_claimed_and_samples_say_they_are_synthetic():
    for name in (NO_CAL, IRIS):
        with zipfile.ZipFile(SAMPLES / name) as z:
            for member in z.namelist():
                if member.endswith((".json", ".csv")):
                    assert b"validated_metric" not in z.read(member), (name, member)
        assert read_json(name, "scan.json")["engine"]["synthetic"] is True
        assert "synthetic_demo" in [x["code"] for x in read_json(name, "quality.json")["limitations"]]


def test_ratios_do_not_depend_on_calibration():
    a = {k: m["value"] for k, m in measurements(NO_CAL).items() if m["unit"] == "ratio"}
    b = {k: m["value"] for k, m in measurements(IRIS).items() if m["unit"] == "ratio"}
    assert a == b and len(a) == 8


# ================================================================================================ README tables
def test_readme_generated_tables_match_the_zip_files(gen):
    text = README.read_text(encoding="utf-8")
    found = gen.generated_blocks(text)
    assert set(found) == set(gen.BLOCKS), "samples/README.md lost a GENERATED marker pair"
    fresh = gen.render_blocks(SAMPLES, gen.iris_from_readme(text))
    for name in gen.BLOCKS:
        assert found[name] == fresh[name].strip("\n"), (
            f"the '{name}' tables of samples/README.md are out of date - run: python scripts/make_sample_packages.py --readme-only")


def test_readme_scan_ids_and_numbers_are_the_real_ones():
    text = README.read_text(encoding="utf-8")
    for name in (NO_CAL, IRIS):
        assert read_json(name, "scan.json")["scan_id"] in text
    scale = read_json(IRIS, "calibration.json")["profile"]["scale"]["mm_per_relative_unit"]
    assert f"{scale:.2f}" in text
    face_width = measurements(IRIS)["m_face_width"]
    assert f"{face_width['value']:.2f}" in text and f"{face_width['uncertainty']['value']:.2f}" in text


def test_readme_commands_exist(gen):
    text = README.read_text(encoding="utf-8")
    for flag in ("--fast", "--readme-only", "--iris-mm"):
        assert flag in text
    help_text = subprocess.run([sys.executable, str(gen.__file__), "--help"], capture_output=True, text=True, timeout=60).stdout
    for flag in ("--out", "--fast", "--readme-only", "--iris-mm"):
        assert flag in help_text
    assert "python -m app.validation " in text and "app.validation.validate_scan_package" not in text


# ================================================================================================ accuracy vs. truth
def test_ground_truth_is_the_synthetic_head(gen):
    a, b = gen.ground_truth(12.2), gen.ground_truth(11.0)
    assert a["face_width_mm"] == pytest.approx(138.023, abs=0.01)
    assert a["face_width_mm"] == pytest.approx(b["face_width_mm"], abs=1e-9)          # iris size does not change the skull
    assert a["m_interocular_distance"] == pytest.approx(63.0, abs=0.01)
    assert a["m_face_height_to_width_ratio"] == pytest.approx(a["m_face_height"] / a["m_face_width"])
    assert sum(a[f"m_facial_thirds_{k}_ratio"] for k in ("upper", "middle", "lower")) == pytest.approx(1.0)
    assert 0.99 < a["m_bilateral_symmetry"] <= 1.0


def test_experimental_estimates_agree_with_the_true_geometry_within_two_sigma(gen):
    truth = gen.ground_truth(gen.iris_from_readme(README.read_text(encoding="utf-8")))
    estimates = measurements(IRIS)
    assert len(estimates) == 18
    worst = 0.0
    for mid, m in estimates.items():
        sigma = m["uncertainty"]["value"]
        multiple = abs(m["value"] - truth[mid]) / sigma
        worst = max(worst, multiple)
        assert multiple <= 2.0, f"{mid}: estimate {m['value']:.4f} vs true {truth[mid]:.4f} (sigma {sigma:.4f})"
    mm_errors = [abs(m["value"] / truth[mid] - 1) for mid, m in estimates.items() if m["unit"] == "mm"]
    assert max(mm_errors) < 0.10 and sum(mm_errors) / len(mm_errors) < 0.08      # a 4 % iris-prior error is built in
    assert worst > 0.0


# ================================================================================================ the generator
def test_update_readme_edge_cases(gen, tmp_path):
    blocks = {name: f"| {name} |" for name in gen.BLOCKS}
    assert gen.update_readme(tmp_path / "missing.md", blocks) is False
    no_marks = tmp_path / "plain.md"
    no_marks.write_text("# no markers\n", encoding="utf-8")
    assert gen.update_readme(no_marks, blocks) is False and no_marks.read_text(encoding="utf-8") == "# no markers\n"
    half = tmp_path / "half.md"
    begin, end = gen._marks("properties")
    half.write_text(f"intro\n{begin}\nold\n{end}\n", encoding="utf-8")                # 'accuracy' pair missing
    assert gen.update_readme(half, blocks) is False and "old" in half.read_text(encoding="utf-8")

    doc = tmp_path / "ok.md"
    parts = ["intro"]
    for name in gen.BLOCKS:
        b, e = gen._marks(name)
        parts += [b, "stale", e, f"text after {name}"]
    doc.write_text("\n".join(parts) + "\n", encoding="utf-8")
    assert gen.update_readme(doc, blocks) is True
    once = doc.read_text(encoding="utf-8")
    assert "stale" not in once and "intro" in once and "text after accuracy" in once
    assert gen.generated_blocks(once) == {name: f"| {name} |" for name in gen.BLOCKS}
    assert gen.update_readme(doc, blocks) is True and doc.read_text(encoding="utf-8") == once      # idempotent


def test_iris_value_is_read_back_from_the_readme(gen):
    assert gen.iris_from_readme("قطر واقعی عنبیهٔ سر مصنوعی `13.4` mm است") == 13.4
    assert gen.iris_from_readme("nothing here") == gen.DEFAULT_IRIS_MM == 12.2


def test_fast_build_makes_two_valid_packages_and_refreshes_a_readme_copy(gen, tmp_path):
    results = gen.build_samples(tmp_path, fast=True, timeout_s=180)
    assert [p.name for p, _ in results] == [NO_CAL, IRIS]
    for path, report in results:
        assert report.valid and not report.issues, report.summary()
        assert "files: 15" in gen.describe(path)[0]
    readme = tmp_path / "README.md"
    shutil.copy(README, readme)
    assert gen.update_readme(readme, gen.render_blocks(tmp_path, 12.2)) is True
    text = readme.read_text(encoding="utf-8")
    for path, _ in results:
        with zipfile.ZipFile(path) as z:
            assert json.loads(z.read("scan.json"))["scan_id"] in text
    assert gen.main(["--out", str(tmp_path), "--readme-only"]) == 0                    # the command line path as well
    assert gen.main(["--out", str(tmp_path / "nowhere"), "--readme-only"]) == 1
