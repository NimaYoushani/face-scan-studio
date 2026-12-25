/**
 * Number / unit / date formatting.
 *
 * The one rule that matters (spec §31.5, §35.2): a value is only ever shown in millimetres when the scan has a metric
 * calibration profile AND the measurement actually carries a metric value. Everything else is shown as a ratio to the
 * face width or as unavailable. `describeMeasurement` is the single place that decides this and is unit-tested.
 */
import type { CalibrationStatus, Measurement } from "../types/api";

export const EM_DASH = "—";

export function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return EM_DASH;
  const t = v.toFixed(digits);
  return /^-0(\.0+)?$/.test(t) ? t.slice(1) : t;                // "-0.0" (a tiny negative value rounded) reads as 0.0
}

export function fmtPercent(fraction: number | null | undefined, digits = 0): string {
  if (fraction === null || fraction === undefined || !Number.isFinite(fraction)) return EM_DASH;
  return `${(fraction * 100).toFixed(digits)}%`;
}

export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return EM_DASH;
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

/** Local date/time in the Persian calendar with Latin digits (the data itself stays ISO-8601 UTC). */
export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return EM_DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return EM_DASH;
  try {
    // "1405/09/04, 09:32" -> Persian comma ("،") so the separator is typeset correctly in right-to-left text
    return new Intl.DateTimeFormat("fa-IR-u-nu-latn", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(d).replace(",", "\u060c");
  } catch {
    return d.toLocaleString();
  }
}

export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return EM_DASH;
  const s = Math.round(seconds);
  return s < 60 ? `${s} ثانیه` : `${Math.floor(s / 60)} دقیقه و ${s % 60} ثانیه`;
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}

// ------------------------------------------------------------------------------------------------ measurements
export type UnitTone = "mm_estimated" | "mm_validated" | "ratio" | "relative" | "unavailable";

export interface MeasurementDisplay {
  /** the number as text, or "—" */
  text: string;
  /** "mm" only for metric values; "نسبت" for dimensionless ratios; "× عرض صورت" for uncalibrated distances */
  unit: string | null;
  tone: UnitTone;
  /** ± uncertainty text in the same unit as `text`, when the file carries one */
  uncertainty: string | null;
  /** true when the value is an estimate that must be flagged (experimental calibration or low confidence) */
  approximate: boolean;
  /** one-line explanation for tooltips / assistive technology */
  caption: string;
}

const METRIC_CALIBRATIONS: readonly CalibrationStatus[] = ["metric_estimated", "validated_metric"];
const VALUE_STATUSES = new Set(["estimated", "available", "low_confidence"]);

export function describeMeasurement(m: Measurement, calibration: CalibrationStatus): MeasurementDisplay {
  const approx = calibration !== "validated_metric" || m.status === "low_confidence" || m.status === "estimated";

  // 1) dimensionless measurements (ratios, symmetry index)
  if (m.unit === "ratio") {
    if (m.value === null || !VALUE_STATUSES.has(m.status)) {
      return { text: EM_DASH, unit: null, tone: "unavailable", uncertainty: null, approximate: false, caption: "این شاخص برای این اسکن محاسبه نشد." };
    }
    return {
      text: fmtNum(m.value, 3), unit: m.kind === "symmetry" ? "شاخص" : "نسبت", tone: "ratio",
      uncertainty: m.uncertainty ? `±${fmtNum(m.uncertainty.value, 3)}` : null,
      approximate: m.status === "low_confidence", caption: "مقدار بدون بُعد است و به مقیاس واقعی وابسته نیست.",
    };
  }

  // 2) distances: millimetres ONLY with a metric calibration and a real metric value
  if (m.unit === "mm" && m.value !== null && METRIC_CALIBRATIONS.includes(calibration) && VALUE_STATUSES.has(m.status)) {
    const validated = calibration === "validated_metric";
    return {
      text: fmtNum(m.value, 1), unit: "mm", tone: validated ? "mm_validated" : "mm_estimated",
      uncertainty: m.uncertainty && m.uncertainty.unit === "mm" ? `±${fmtNum(m.uncertainty.value, 1)}` : null,
      approximate: approx,
      caption: validated ? "مقدار میلی‌متری با کالیبراسیون اعتبارسنجی‌شده." : "مقدار میلی‌متری تخمینی؛ کالیبراسیون آزمایشی و اعتبارسنجی‌نشده است.",
    };
  }

  // 3) uncalibrated distance: show the ratio to face width when the file has it, never a fake mm value
  if (m.relative && Number.isFinite(m.relative.value)) {
    return {
      text: fmtNum(m.relative.value, 3), unit: "× عرض صورت", tone: "relative",
      uncertainty: m.relative.uncertainty ? `±${fmtNum(m.relative.uncertainty.value, 3)}` : null,
      approximate: false, caption: "بدون کالیبراسیون، فاصله فقط نسبت به عرض صورت بیان می‌شود (عرض صورت = ۱).",
    };
  }
  return { text: EM_DASH, unit: null, tone: "unavailable", uncertainty: null, approximate: false, caption: "این اندازه برای این اسکن در دسترس نیست." };
}
