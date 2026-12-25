/** Result sections of a finished scan (each one is a datasheet band on the scan page). */
import { useState } from "react";
import { ApiError, api } from "../services/api";
import { describeMeasurement, fmtBytes, fmtDateTime, fmtDuration, fmtNum, fmtPercent, shortId } from "../services/format";
import {
  CALIBRATION_PROVIDER_FA, CALIBRATION_STATUS_FA, CALIBRATION_STATUS_TONE, DIM_STATUS_FA, MEASUREMENT_STATUS_FA, QUALITY_DIM_FA,
  QUALITY_STATUS_FA, QUALITY_STATUS_TONE, SCAN_STATUS_FA, SCAN_STATUS_TONE, STAGE_FA, endReason, stageName,
  type Tone,
} from "../services/labels";
import type {
  CalibrationDoc, ExportInfo, Measurement, MeasurementStatus, MeasurementsDoc, QualityDoc, ScanRecord,
} from "../types/api";
import { PREVIEW_NAMES } from "../types/api";
import { useAsync } from "../state/hooks";
import { Busy, Button, Chip, KeyValue, Notice, Num, Ruler, UnitTag, cx } from "./ui";

const errText = (e: unknown): string => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : "خطای نامشخص");

// ------------------------------------------------------------------------------------------------ summary
const QUALITY_EXPLAIN = {
  acceptable: "همهٔ مرحله‌های لازم انجام شد و شاخص‌ها در حد قابل‌قبول‌اند.",
  limited: "نتیجه ساخته شد، اما یک مرحلهٔ لازم کم است یا شاخصی پایین است؛ محدودیت‌ها را در بخش کیفیت ببینید.",
  insufficient: "نمای روبه‌رو ثبت نشد؛ نتیجهٔ قابل‌اتکایی ساخته نشد.",
} as const;

export function SummaryStrip({ scan, quality, calibration }: { scan: ScanRecord; quality?: QualityDoc; calibration?: CalibrationDoc }) {
  const duration = scan.started_at && scan.ended_at ? (Date.parse(scan.ended_at) - Date.parse(scan.started_at)) / 1000 : null;
  const qs = scan.quality_status ?? quality?.status ?? null;
  const cs = scan.calibration_status ?? calibration?.profile.status ?? null;
  const dev = scan.device;
  return (
    <div className="grid gap-px overflow-hidden rounded-md border border-rule bg-rule sm:grid-cols-2 lg:grid-cols-4">
      <div className="bg-plate p-4">
        <div className="mb-1 text-sm text-ink-2">وضعیت اسکن</div>
        <Chip tone={SCAN_STATUS_TONE[scan.status]}>{SCAN_STATUS_FA[scan.status]}</Chip>
        <p className="mt-2 text-sm">{endReason(scan.finalize_reason) ?? ""}</p>
        <p className="mt-1 text-sm text-ink-2">مدت: {fmtDuration(duration)} · {fmtDateTime(scan.created_at)}</p>
      </div>
      <div className="bg-plate p-4">
        <div className="mb-1 text-sm text-ink-2">کیفیت داده</div>
        {qs ? <Chip tone={QUALITY_STATUS_TONE[qs]}>{QUALITY_STATUS_FA[qs]}</Chip> : <Chip>—</Chip>}
        <p className="mt-2 text-sm">{qs ? QUALITY_EXPLAIN[qs] : ""}</p>
      </div>
      <div className="bg-plate p-4">
        <div className="mb-1 text-sm text-ink-2">مقیاس اندازه‌ها</div>
        {cs ? <Chip tone={CALIBRATION_STATUS_TONE[cs]}>{CALIBRATION_STATUS_FA[cs]}</Chip> : <Chip>—</Chip>}
        <p className="mt-2 text-sm">
          {cs === "not_calibrated" && "هیچ مقدار میلی‌متری ساخته نشد؛ فاصله‌ها نسبت به عرض صورت‌اند."}
          {cs === "metric_estimated" && "مقدارهای میلی‌متری فقط تخمین‌اند و به کالیبراسیون آزمایشی وابسته‌اند."}
          {cs === "validated_metric" && "مقیاس با مرجع مستقل اعتبارسنجی شده است."}
        </p>
      </div>
      <div className="bg-plate p-4">
        <div className="mb-1 text-sm text-ink-2">منبع داده</div>
        <Chip tone={scan.synthetic ? "warn" : "info"}>{scan.synthetic ? "نمایشی (تصنیعی)" : "دوربین واقعی"}</Chip>
        <p className="mt-2 text-sm">
          {scan.provider ?? "—"}
          {dev?.actual.width && dev.actual.height ? <> · <Num>{dev.actual.width}×{dev.actual.height}</Num></> : null}
          {dev?.actual.frame_rate ? <> · <Num>{dev.actual.frame_rate}</Num> fps</> : null}
        </p>
        <p className="mt-1 text-sm text-ink-2">{dev?.user_agent_summary ?? ""}</p>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ previews
const PREVIEW_LABEL: Record<string, string> = {
  "front.png": "روبه‌رو", "left.png": "سمت چپِ فرد", "right.png": "سمت راستِ فرد",
  "landmarks_front.png": "نقاط چهره (روبه‌رو)", "model_3d.png": "رندر مدل",
};

export function PreviewGallery({ scanId }: { scanId: string }) {
  return (
    <figure className="m-0">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-5">
        {PREVIEW_NAMES.map((n) => (
          <a key={n} href={api.urls.preview(scanId, n)} target="_blank" rel="noopener" className="block border border-rule bg-plate text-ink no-underline">
            <img src={api.urls.preview(scanId, n)} alt={`پیش‌نمایش ${PREVIEW_LABEL[n]}`} loading="lazy" className="aspect-square w-full object-contain bg-[#f5f5f3]" />
            <span className="block px-2 py-1 text-center text-sm">{PREVIEW_LABEL[n]}</span>
          </a>
        ))}
      </div>
      <figcaption className="mt-2 text-sm text-ink-2">
        این تصویرها از هندسهٔ مدل ساخته می‌شوند، نه از عکس دوربین؛ روی همه‌شان مهر «تقریبی» خورده است. «چپ» و «راست» همیشه طرف خودِ فرد را نشان می‌دهند.
      </figcaption>
    </figure>
  );
}

// ------------------------------------------------------------------------------------------------ measurements
const MSTATUS_TONE: Record<MeasurementStatus, Tone> = {
  estimated: "warn", available: "ok", low_confidence: "warn", not_calibrated: "neutral",
  not_visible: "bad", not_available: "neutral", failed_validation: "bad",
};

const GROUPS: { kind: Measurement["kind"]; title: string }[] = [
  { kind: "metric_distance", title: "فاصله‌ها" },
  { kind: "ratio", title: "نسبت‌ها" },
  { kind: "symmetry", title: "تقارن" },
];

function MeasurementRow({ m, calibration }: { m: Measurement; calibration: MeasurementsDoc["calibration_status"] }) {
  const [open, setOpen] = useState(false);
  const d = describeMeasurement(m, calibration);
  const detailsId = `m-${m.id}`;
  return (
    <>
      <tr>
        <td className="font-semibold">{m.name_fa}</td>
        <td>
          <span className="inline-flex flex-wrap items-baseline gap-x-2" title={d.caption}>
            <Num><span className="text-lg font-extrabold">{d.text}</span></Num>
            {d.unit && <UnitTag tone={d.tone}>{d.unit}</UnitTag>}
            {d.uncertainty && <span className="text-sm text-ink-2"><Num>{d.uncertainty}</Num></span>}
            {d.approximate && d.tone !== "ratio" && <span className="text-xs font-bold text-amber">تخمینی</span>}
          </span>
        </td>
        <td><Chip tone={MSTATUS_TONE[m.status]}>{MEASUREMENT_STATUS_FA[m.status]}</Chip></td>
        <td className="min-w-28">
          {m.confidence !== null ? (
            <div className="flex items-center gap-2"><div className="w-20"><Ruler value={m.confidence} tone={m.confidence >= 0.7 ? "ok" : m.confidence >= 0.5 ? "warn" : "bad"} label={`اطمینان ${m.name_fa}`} /></div><Num>{fmtNum(m.confidence, 2)}</Num></div>
          ) : "—"}
        </td>
        <td className="text-end">
          <Button size="sm" variant="ghost" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-controls={detailsId}>{open ? "بستن" : "جزئیات"}</Button>
        </td>
      </tr>
      {open && (
        <tr id={detailsId}>
          <td colSpan={5} className="bg-sunk">
            <div className="grid gap-2 py-1 text-sm">
              <p>{m.definition_note}</p>
              <KeyValue items={[
                { k: "فرمول", v: <code className="num">{m.formula}</code> },
                { k: "روش", v: <code className="num">{m.method}</code> },
                { k: "نقاط ورودی", v: <code className="num">{m.input_landmark_ids.join(", ")}</code> },
                { k: "نسخهٔ تعریف", v: <Num>{m.definition_version}</Num> },
                { k: "فضای مختصات", v: <code className="num">{m.coordinate_space}</code> },
                ...(m.uncertainty ? [{ k: "روش عدم‌قطعیت", v: <code className="num">{m.uncertainty.basis}</code> }] : []),
              ]} />
              {m.warnings.map((w) => <p key={w.code} className="text-amber">{w.message}</p>)}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

export function MeasurementsTable({ doc }: { doc: MeasurementsDoc }) {
  const metric = doc.calibration_status !== "not_calibrated";
  return (
    <div className="grid gap-5">
      <Notice tone={metric ? "warn" : "info"}>
        {metric
          ? "مقدارهای میلی‌متری از یک کالیبراسیون آزمایشی می‌آیند؛ هر کدام با عدم‌قطعیتش (±) و برچسب «تخمینی» نمایش داده می‌شود."
          : "این اسکن کالیبراسیون ندارد، پس هیچ مقدار میلی‌متری وجود ندارد. فاصله‌ها نسبت به عرض صورت (= ۱) بیان می‌شوند و نسبت‌ها به مقیاس وابسته نیستند."}
      </Notice>
      {GROUPS.map((g) => {
        const items = doc.measurements.filter((m) => m.kind === g.kind);
        if (items.length === 0) return null;
        return (
          <div key={g.kind}>
            <h3 className="mb-1 text-base">{g.title}</h3>
            <div className="scroll-x">
              <table className="tbl">
                <caption className="sr-only">{g.title}</caption>
                <thead><tr><th>شاخص</th><th>مقدار</th><th>وضعیت</th><th>اطمینان (تجربی)</th><th /></tr></thead>
                <tbody>{items.map((m) => <MeasurementRow key={m.id} m={m} calibration={doc.calibration_status} />)}</tbody>
              </table>
            </div>
          </div>
        );
      })}
      <p className="text-sm text-ink-2">
        «اطمینان» یک شاخص تجربی است: ۱ منهای پراکندگی نقطه‌ها بین فریم‌ها و نماها (به‌نسبت ۰٫۰۵ عرض صورت)؛ احتمال آماری نیست.
        {" "}{doc.disclaimer}
      </p>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ quality
const DIM_TONE: Record<string, "ok" | "warn" | "bad" | undefined> = { ok: "ok", limited: "warn", poor: "bad", unknown: undefined };

export function QualityPanel({ doc }: { doc: QualityDoc }) {
  const r = doc.rates;
  const fc = doc.frame_counts as Record<string, number>;
  return (
    <div className="grid gap-5">
      <div className="flex flex-wrap items-center gap-3">
        <Chip tone={QUALITY_STATUS_TONE[doc.status]}>{QUALITY_STATUS_FA[doc.status]}</Chip>
        <span className="text-sm text-ink-2">
          وضعیت یک «قاعده» روی شاخص‌های زیر است، نه امتیاز: بدون نمای روبه‌رو ← ناکافی؛ مرحلهٔ لازم ناقص یا شاخصی کمتر از ۰٫۳ ← محدود؛ غیر از این ← قابل‌قبول. امتیاز کلی محاسبه نمی‌شود.
        </span>
      </div>

      <div className="scroll-x">
        <table className="tbl">
          <caption className="sr-only">شاخص‌های کیفیت</caption>
          <thead><tr><th>شاخص</th><th>مقدار (۰ تا ۱)</th><th /><th>وضعیت</th></tr></thead>
          <tbody>
            {Object.entries(doc.dimensions).map(([key, d]) => (
              <tr key={key} title={d.formula}>
                <td className="font-semibold">{QUALITY_DIM_FA[key] ?? key}</td>
                <td className="w-48 min-w-32"><Ruler value={d.value} tone={DIM_TONE[d.status]} label={QUALITY_DIM_FA[key] ?? key} /></td>
                <td><Num>{fmtNum(d.value, 2)}</Num></td>
                <td>{DIM_STATUS_FA[d.status] ?? d.status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {doc.limitations.length > 0 && (
        <div>
          <h3 className="mb-1 text-base">محدودیت‌های این اسکن</h3>
          <ul className="m-0 grid gap-1 ps-5">{doc.limitations.map((l) => <li key={l.code}>{l.message}</li>)}</ul>
        </div>
      )}

      <div>
        <h3 className="mb-1 text-base">عملکرد جریان تصویر</h3>
        <KeyValue items={[
          { k: "مدت اسکن", v: fmtDuration(r.duration_s) },
          { k: "فریم دریافتی / پردازش‌شده", v: <Num>{fc.frames_received} / {fc.frames_processed}</Num> },
          { k: "فریم‌های حذف‌شده", v: <Num>{fc.frames_dropped} ({fmtPercent(r.drop_ratio, 1)})</Num> },
          { k: "فریم‌های ردشده (پروتکل)", v: <Num>{fc.frames_rejected_protocol}</Num> },
          { k: "فریم‌های قابل‌استفاده", v: <Num>{fc.frames_eligible}</Num> },
          { k: "نرخ ورودی / پردازش (میانگین)", v: <Num>{fmtNum(r.fps_in_avg, 1)} / {fmtNum(r.fps_processed_avg, 1)} fps</Num> },
          { k: "تأخیر p50 / p95", v: <Num>{fmtNum(r.latency_ms_p50, 0)} / {fmtNum(r.latency_ms_p95, 0)} ms</Num> },
          { k: "زمان استنتاج (میانگین)", v: <Num>{fmtNum(r.inference_ms_avg, 1)} ms</Num> },
          { k: "بیشینهٔ صف انتظار", v: <span><Num>{r.max_waiting_observed}</Num> (مجاز: ۱)</span> },
          { k: "حجم دریافتی", v: <Num>{fmtBytes(r.bytes_total)}</Num> },
        ]} />
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ calibration
export function CalibrationPanel({ doc }: { doc: CalibrationDoc }) {
  const p = doc.profile;
  const s = p.scale;
  const params = p.parameters as Record<string, number | string | undefined>;
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Chip tone={CALIBRATION_STATUS_TONE[p.status]}>{CALIBRATION_STATUS_FA[p.status]}</Chip>
        {p.experimental && <Chip tone="warn">آزمایشی</Chip>}
        <Chip tone={p.validation_status === "validated" ? "ok" : "neutral"}>{p.validation_status === "validated" ? "اعتبارسنجی‌شده" : "اعتبارسنجی‌نشده"}</Chip>
      </div>
      {p.method === "none" ? (
        <p>کالیبراسیونی انجام نشده است. فقط نسبت‌ها و اندازه‌های نسبی به عرض صورت گزارش می‌شوند و هیچ عددی به‌عنوان میلی‌متر نمایش داده نمی‌شود.</p>
      ) : (
        <p>
          مقیاس از قطر متوسط عنبیهٔ جمعیت (<Num>{params.iris_prior_mm ?? "—"} ± {params.iris_prior_sd_mm ?? "—"} mm</Num>) برآورد شده است. قطر واقعی هر فرد کمی فرق دارد
          و این تفاوت مستقیماً همهٔ مقدارهای میلی‌متری را مقیاس می‌دهد؛ پس خروجی تا زمانی که با یک مرجع مستقل سنجیده نشود فقط «تخمینی» است.
        </p>
      )}
      <KeyValue items={[
        { k: "روش", v: CALIBRATION_PROVIDER_FA[p.method] ?? p.method },
        ...(s?.mm_per_relative_unit != null ? [{ k: "مقیاس", v: <Num>{fmtNum(s.mm_per_relative_unit, 1)} mm = عرض صورت</Num> }] : []),
        ...(s?.relative_uncertainty_1sigma != null ? [{ k: "عدم‌قطعیت نسبی (۱σ)", v: <Num>{fmtPercent(s.relative_uncertainty_1sigma, 1)}</Num> }] : []),
        { k: "شناسهٔ پروفایل", v: <Num>{shortId(p.id)}</Num> },
        { k: "نسخه", v: <Num>{p.version}</Num> },
        { k: "زمان ساخت", v: fmtDateTime(p.created_at) },
      ]} />
      {doc.limitations.length > 0 && (
        <details>
          <summary className="cursor-pointer font-bold">متن فنی محدودیت‌ها (همان‌طور که در بستهٔ خروجی ثبت می‌شود)</summary>
          <ul dir="ltr" className="mt-2 grid gap-1 ps-5 text-left text-sm text-ink-2">{doc.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ privacy + files
export function PrivacyPanel({ scan }: { scan: ScanRecord }) {
  const c = scan.consent;
  const files = useAsync(() => api.consentLog(scan.id), [scan.id]);
  return (
    <div className="grid gap-3">
      <KeyValue items={[
        { k: "پردازش تصویر", v: c?.processing ? "پذیرفته شد" : "ثبت نشده" },
        { k: "ذخیرهٔ تصاویر خام", v: c?.store_frames ? "بله (با رضایت جداگانه)" : "خیر؛ هیچ فریمی ذخیره نشد" },
        { k: "صدور برای آموزش مدل", v: c?.training_export ? "بله (با رضایت جداگانه)" : "خیر" },
        { k: "همگام‌سازی ابری", v: "ندارد؛ همهٔ داده‌ها روی همین رایانه می‌مانند" },
        { k: "نسخهٔ متن رضایت", v: <Num>{c?.policy_version ?? "—"}</Num> },
        { k: "زمان رضایت", v: fmtDateTime(c?.granted_at) },
      ]} />
      {files.data && files.data.log.length > 0 && (
        <details>
          <summary className="cursor-pointer font-bold">گزارش رضایت‌ها (<Num>{files.data.log.length}</Num> مورد)</summary>
          <ul className="mt-2 grid gap-1 ps-5 text-sm text-ink-2">
            {files.data.log.map((l, i) => <li key={i}><code className="num">{l.item}</code> ← {l.granted ? "بله" : "خیر"} · {fmtDateTime(l.granted_at)} · {l.source}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ export
function ExportCard({ exp }: { exp: ExportInfo }) {
  const v = exp.validation;
  return (
    <div className="plate grid gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Chip tone={exp.valid ? "ok" : "bad"}>{exp.valid ? "بستهٔ معتبر" : "بستهٔ نامعتبر"}</Chip>
        <span className="text-sm text-ink-2">اعتبارسنج مستقل: <Num>{v.error_count}</Num> خطا · <Num>{v.warning_count}</Num> هشدار</span>
        <a className="btn btn-primary btn-sm ms-auto" href={api.urls.exportZip(exp.id)} download={exp.filename}>دانلود ZIP</a>
      </div>
      <KeyValue items={[
        { k: "فایل", v: <Num>{exp.filename}</Num> },
        { k: "اندازه", v: <Num>{fmtBytes(exp.size)}</Num> },
        { k: "SHA-256", v: <code className="num text-xs">{exp.sha256}</code> },
        { k: "شامل تصاویر خام", v: exp.contains_frames ? "بله" : "خیر" },
        { k: "شامل داده‌های آموزشی", v: exp.contains_training ? "بله" : "خیر" },
        { k: "زمان ساخت", v: fmtDateTime(exp.created_at) },
      ]} />
      {[...v.errors, ...v.warnings].length > 0 && (
        <ul className="m-0 grid gap-1 ps-5 text-sm">
          {[...v.errors, ...v.warnings].map((i, n) => (
            <li key={`${i.code}-${n}`} className={i.severity === "error" ? "text-bad" : "text-amber"}><code className="num">{i.code}</code> — {i.message}{i.file ? <> (<code className="num">{i.file}</code>)</> : null}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ExportPanel({ scan }: { scan: ScanRecord }) {
  const list = useAsync(() => api.listExports(scan.id), [scan.id]);
  const [frames, setFrames] = useState(false);
  const [training, setTraining] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canFrames = !!scan.consent?.store_frames;
  const canTraining = !!scan.consent?.training_export && !scan.synthetic;

  const create = async () => {
    setBusy(true); setError(null);
    try {
      await api.createExport(scan.id, { include_frames: frames && canFrames, include_training: training && canTraining });
      list.reload();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid gap-4">
      <p>
        بستهٔ ZIP شامل <code className="num">manifest.json</code> با اندازه و SHA-256 هر فایل، فایل‌های JSON با اسکیما، مدل <code className="num">GLB</code> و <code className="num">PLY</code>،
        گزارش PDF و CSV اندازه‌هاست. بلافاصله پس از ساخت، همان فایل با یک اعتبارسنج مستقل بررسی و نتیجه همین‌جا نشان داده می‌شود.
      </p>
      <div className="grid gap-2 md:grid-cols-2">
        <label className="choice">
          <input type="checkbox" checked={frames && canFrames} disabled={!canFrames} onChange={(e) => setFrames(e.target.checked)} />
          <span>
            <b>همراه با تصاویر خام (فریم‌ها)</b>
            <span className="block text-sm text-ink-2">{canFrames ? "فرد برای ذخیرهٔ تصاویر رضایت جداگانه داده است." : "غیرفعال: برای این اسکن رضایت ذخیرهٔ تصاویر داده نشد و فریمی ذخیره نشده است."}</span>
          </span>
        </label>
        <label className="choice">
          <input type="checkbox" checked={training && canTraining} disabled={!canTraining} onChange={(e) => setTraining(e.target.checked)} />
          <span>
            <b>همراه با داده‌های آموزشی</b>
            <span className="block text-sm text-ink-2">
              {scan.synthetic ? "غیرفعال: داده‌های نمایشی هرگز برای آموزش پذیرفته نمی‌شوند." : canTraining ? "فرد رضایت جداگانه داده است؛ فقط اسکن‌های واجد شرایط وارد می‌شوند." : "غیرفعال: رضایت صدور برای آموزش داده نشد."}
            </span>
          </span>
        </label>
      </div>
      <div><Button variant="primary" onClick={create} busy={busy}>ساخت بستهٔ خروجی و اعتبارسنجی</Button></div>
      {error && <Notice tone="bad" title="ساخت بسته ناموفق بود">{error}</Notice>}
      {list.loading && !list.data ? <Busy /> : (
        <div className="grid gap-3">
          {list.data?.items.length === 0 && <p className="text-ink-2">هنوز بسته‌ای ساخته نشده است.</p>}
          {list.data?.items.map((e) => <ExportCard key={e.id} exp={e} />)}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ delete
export function DeletePanel({ scan, onDeleted }: { scan: ScanRecord; onDeleted: () => void }) {
  const [step, setStep] = useState<"idle" | "confirm">("idle");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const remove = async () => {
    setBusy(true); setError(null);
    try {
      await api.deleteScan(scan.id);
      onDeleted();
    } catch (e) {
      setError(errText(e)); setBusy(false);
    }
  };
  return (
    <div className="grid gap-3">
      <p>حذف، همهٔ چیزهای مربوط به این اسکن را از روی این رایانه پاک می‌کند: نتیجه‌ها، مدل‌ها، پیش‌نمایش‌ها، تصاویر ذخیره‌شده (اگر بوده)، بسته‌های خروجی ساخته‌شده، گزارش رضایت و رویدادها. این کار برگشت‌پذیر نیست.</p>
      {step === "idle" ? (
        <div><Button variant="danger" onClick={() => setStep("confirm")}>حذف این اسکن و همهٔ داده‌هایش</Button></div>
      ) : (
        <div className="flex flex-wrap items-center gap-3" role="alertdialog" aria-label="تأیید حذف">
          <span className="font-bold">مطمئنید؟ اسکن <Num>{shortId(scan.id)}</Num> برای همیشه پاک می‌شود.</span>
          <Button variant="solid-danger" onClick={remove} busy={busy}>بله، برای همیشه حذف کن</Button>
          <Button onClick={() => setStep("idle")} disabled={busy}>انصراف</Button>
        </div>
      )}
      {error && <Notice tone="bad" title="حذف ناموفق بود">{error}</Notice>}
    </div>
  );
}

export { cx, STAGE_FA, stageName };
