/** Persian vocabulary of the interface. One place, so the same thing always has the same name. */
import type { CalibrationStatus, MeasurementStatus, QualityStatus, ScanStatus } from "../types/api";

export const SCAN_STATUS_FA: Record<ScanStatus, string> = {
  waiting_for_camera: "منتظر دوربین",
  scanning: "در حال اسکن",
  processing: "در حال پردازش",
  completed: "کامل",
  interrupted: "نیمه‌تمام",
  failed: "ناموفق",
  cancelled: "لغوشده",
  expired: "منقضی",
};

export type Tone = "ok" | "warn" | "bad" | "info" | "neutral" | "live";

export const SCAN_STATUS_TONE: Record<ScanStatus, Tone> = {
  waiting_for_camera: "info", scanning: "live", processing: "info", completed: "ok",
  interrupted: "warn", failed: "bad", cancelled: "neutral", expired: "neutral",
};

export const QUALITY_STATUS_FA: Record<QualityStatus, string> = {
  acceptable: "کیفیت قابل‌قبول", limited: "کیفیت محدود", insufficient: "داده ناکافی",
};
export const QUALITY_STATUS_TONE: Record<QualityStatus, Tone> = { acceptable: "ok", limited: "warn", insufficient: "bad" };

export const CALIBRATION_STATUS_FA: Record<CalibrationStatus, string> = {
  not_calibrated: "بدون کالیبراسیون",
  metric_estimated: "متریک تخمینی (آزمایشی)",
  validated_metric: "متریک اعتبارسنجی‌شده",
};
export const CALIBRATION_STATUS_TONE: Record<CalibrationStatus, Tone> = {
  not_calibrated: "neutral", metric_estimated: "warn", validated_metric: "ok",
};
export const CALIBRATION_PROVIDER_FA: Record<string, string> = {
  none: "بدون کالیبراسیون (فقط نسبت‌ها)",
  iris_prior: "قطر عنبیه (آزمایشی)",
};

export const MEASUREMENT_STATUS_FA: Record<MeasurementStatus, string> = {
  estimated: "تخمینی",
  available: "موجود",
  low_confidence: "اطمینان پایین",
  not_calibrated: "نیازمند کالیبراسیون",
  not_visible: "دیده نمی‌شود",
  not_available: "در دسترس نیست",
  failed_validation: "ردشده در اعتبارسنجی",
};

export const STAGE_FA: Record<string, string> = {
  front: "رو به دوربین",
  turn_left: "چرخش به چپ",
  turn_right: "چرخش به راست",
  look_up: "نگاه به بالا",
  look_down: "نگاه به پایین",
  final_check: "بررسی نهایی",
};
export const stageName = (key: string): string => STAGE_FA[key] ?? key;

export const STAGE_STATUS_FA: Record<string, string> = {
  pending: "در انتظار", active: "جاری", done: "انجام شد", skipped: "رد شد",
};

export const QUALITY_DIM_FA: Record<string, string> = {
  face_detection: "تشخیص چهره",
  landmark_visibility: "دیده‌شدن نقاط چهره",
  pose_coverage: "پوشش زاویه‌ها",
  sharpness: "وضوح تصویر",
  exposure: "نوردهی",
  occlusion: "پوشیدگی چهره",
  temporal_stability: "پایداری در زمان",
  multi_view_consistency: "هم‌خوانی نماها",
};
export const DIM_STATUS_FA: Record<string, string> = { ok: "خوب", limited: "محدود", poor: "ضعیف", unknown: "نامشخص" };

export const MEASUREMENT_CATEGORY_FA: Record<string, string> = {
  width: "عرض", height: "ارتفاع", distance: "فاصله", length: "طول", ratio: "نسبت", proportion: "تناسب", symmetry: "تقارن",
};

/** Why a scan ended (scan.end_reason) or why it has no result (scan.error.code). */
export const END_REASON_FA: Record<string, string> = {
  completed: "همهٔ مرحله‌های لازم کامل شد.",
  stopped_by_user: "اسکن به درخواست شما متوقف شد.",
  interrupted: "اسکن نیمه‌تمام ماند.",
  camera_disconnected: "اتصال گوشی قطع شد.",
  frame_timeout: "چند ثانیه هیچ تصویری از گوشی نرسید.",
  max_duration: "حداکثر زمان اسکن تمام شد.",
  server_shutdown: "سرور در میانهٔ اسکن خاموش شد.",
  server_restarted: "سرور در میانهٔ اسکن دوباره راه‌اندازی شد.",
  inference_failed: "پردازش تصویر با خطا روبه‌رو شد.",
  no_front_view: "نمای روبه‌رو ثبت نشد؛ برای ساخت نتیجه دست‌کم یک نمای روبه‌رو لازم است.",
  cancelled: "اسکن لغو شد.",
  expired: "کد اتصال بدون استفاده منقضی شد.",
};
export const endReason = (code: string | null | undefined): string | null => (code ? END_REASON_FA[code] ?? code : null);

export const WARNING_FA: Record<string, string> = {
  experimental_calibration: "کالیبراسیون آزمایشی و اعتبارسنجی‌نشده است.",
  synthetic_demo: "داده تصنیعی (نمایشی) است و مربوط به هیچ فرد واقعی نیست.",
};

/** A short, friendly relative duration ("2 min"), used for pairing countdowns. */
export function fmtCountdown(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}
