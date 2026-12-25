import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describeMeasurement, fmtNum } from "../src/services/format";
import type { CalibrationStatus, Measurement, MeasurementsDoc } from "../src/types/api";

const dir = join(process.env.FACESCAN_TESTS_DIR ?? ".", "fixtures");
const estimated: MeasurementsDoc = JSON.parse(readFileSync(join(dir, "measurements_estimated.json"), "utf8"));
const uncal: MeasurementsDoc = JSON.parse(readFileSync(join(dir, "measurements_uncalibrated.json"), "utf8"));

test("fixtures are what the tests assume", () => {
  assert.equal(estimated.calibration_status, "metric_estimated");
  assert.equal(uncal.calibration_status, "not_calibrated");
  assert.ok(estimated.measurements.length >= 10 && uncal.measurements.length === estimated.measurements.length);
});

test("an uncalibrated scan NEVER shows a millimetre value (spec 31.5 / 35.2)", () => {
  for (const m of uncal.measurements) {
    const d = describeMeasurement(m, uncal.calibration_status);
    assert.notEqual(d.unit, "mm", `${m.id} must not be labelled mm without calibration`);
    if (m.unit === "mm") assert.ok(d.tone === "relative" || d.tone === "unavailable", `${m.id}: tone ${d.tone}`);
  }
});

test("the same distances in an uncalibrated scan are shown relative to the face width", () => {
  const width = uncal.measurements.find((m) => m.id === "m_face_width") as Measurement;
  const d = describeMeasurement(width, "not_calibrated");
  assert.equal(d.unit, "× عرض صورت");
  assert.equal(d.text, "1.000");
  assert.equal(d.tone, "relative");
});

test("experimentally calibrated distances are millimetres but flagged as approximate", () => {
  for (const m of estimated.measurements.filter((x) => x.unit === "mm")) {
    const d = describeMeasurement(m, "metric_estimated");
    assert.equal(d.unit, "mm");
    assert.equal(d.tone, "mm_estimated");
    assert.equal(d.approximate, true);
    assert.match(d.caption, /آزمایشی/);
    assert.ok(d.uncertainty?.startsWith("±"), `${m.id} should carry its uncertainty`);
  }
});

test("a validated calibration drops the 'approximate' flag only for measurements that are not themselves estimates", () => {
  const m = { ...(estimated.measurements[0] as Measurement), status: "available" as const };
  const d = describeMeasurement(m, "validated_metric");
  assert.equal(d.tone, "mm_validated");
  assert.equal(d.approximate, false);
});

test("dimensionless measurements are never given a unit of length, with or without calibration", () => {
  for (const doc of [estimated, uncal]) {
    for (const m of doc.measurements.filter((x) => x.unit === "ratio")) {
      const d = describeMeasurement(m, doc.calibration_status);
      assert.equal(d.tone, "ratio");
      assert.ok(d.unit === "نسبت" || d.unit === "شاخص");
    }
  }
});

test("exhaustive: 'mm' appears only for a metric calibration and a real metric value", () => {
  const cals: CalibrationStatus[] = ["not_calibrated", "metric_estimated", "validated_metric"];
  const statuses = ["estimated", "available", "low_confidence", "not_calibrated", "not_visible", "not_available", "failed_validation"] as const;
  const base = estimated.measurements.find((m) => m.unit === "mm") as Measurement;
  for (const cal of cals) for (const status of statuses) for (const value of [null, 12.3]) {
    const d = describeMeasurement({ ...base, status, value }, cal);
    if (d.unit === "mm") {
      assert.notEqual(cal, "not_calibrated");
      assert.notEqual(value, null);
      assert.ok(["estimated", "available", "low_confidence"].includes(status));
    }
  }
});

test("missing values are rendered as an em dash, not as zero", () => {
  assert.equal(fmtNum(null), "—");
  assert.equal(fmtNum(undefined), "—");
  assert.equal(fmtNum(NaN), "—");
  assert.equal(fmtNum(0, 2), "0.00");
  assert.equal(fmtNum(-0.04, 1), "0.0", "a tiny negative value must not print as -0.0");
  assert.equal(fmtNum(-0.4, 1), "-0.4");
  assert.equal(fmtNum(-12, 0), "-12");
});
