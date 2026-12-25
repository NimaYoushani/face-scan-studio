/** Live scan view: the viewfinder (camera picture + landmark overlay), the readout strip and the guidance panels. */
import { useEffect, useRef } from "react";
import { fmtBytes, fmtNum } from "../services/format";
import { stageName } from "../services/labels";
import type { FrameMessage, Guidance, LiveMetrics } from "../types/api";
import type { OverlayState } from "../state/hooks";
import { Arrow, Chip, Num, Ruler, cx } from "./ui";

// ------------------------------------------------------------------------------------------------ viewfinder
interface ViewfinderProps {
  previewUrl: string | null;
  previewFrameId: number | null;
  size: { w: number; h: number } | null;
  overlay: OverlayState | null;
  showOverlay: boolean;
  live: boolean;
  emptyText: string;
}

/** Fits an image of `iw x ih` into a box of `cw x ch` the way `object-fit: contain` does. */
export function containRect(iw: number, ih: number, cw: number, ch: number): { x: number; y: number; w: number; h: number } {
  const s = Math.min(cw / iw, ch / ih);
  const w = iw * s, h = ih * s;
  return { x: (cw - w) / 2, y: (ch - h) / 2, w, h };
}

export function Viewfinder({ previewUrl, previewFrameId, size, overlay, showOverlay, live, emptyText }: ViewfinderProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const aspect = size && size.w > 0 && size.h > 0 ? size.w / size.h : 9 / 16;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cw = canvas.clientWidth, ch = canvas.clientHeight;
    if (canvas.width !== Math.round(cw * dpr)) canvas.width = Math.round(cw * dpr);
    if (canvas.height !== Math.round(ch * dpr)) canvas.height = Math.round(ch * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    // Draw only when the landmarks belong to (about) the picture on screen: never a misaligned overlay.
    const inSync = overlay && previewFrameId !== null && Math.abs(overlay.frameId - previewFrameId) <= 3;
    if (!showOverlay || !overlay || !size || !inSync) return;
    const r = containRect(size.w, size.h, canvas.width, canvas.height);
    ctx.fillStyle = "rgba(95, 179, 230, 0.95)";
    const radius = Math.max(1.1, r.w / 330) * (dpr > 1 ? 1.2 : 1);
    const pts = overlay.points;
    ctx.beginPath();
    for (let i = 0; i + 1 < pts.length; i += 2) {
      const x = r.x + ((pts[i] as number) / overlay.scale) * r.w;
      const y = r.y + ((pts[i + 1] as number) / overlay.scale) * r.h;
      ctx.moveTo(x + radius, y);
      ctx.arc(x, y, radius, 0, Math.PI * 2);
    }
    ctx.fill();
  }, [overlay, previewFrameId, showOverlay, size]);

  return (
    <div className="viewfinder" style={{ aspectRatio: String(aspect), maxHeight: "74vh", width: "100%", marginInline: "auto" }}>
      {previewUrl ? <img className="vf-img" src={previewUrl} alt="تصویر زندهٔ دوربین گوشی" /> : <div className="vf-empty">{emptyText}</div>}
      <canvas ref={canvasRef} className="vf-overlay" aria-hidden="true" />
      {live && <div className="vf-oval" aria-hidden="true" />}
      <span className="vf-corner vf-tl" /><span className="vf-corner vf-tr" /><span className="vf-corner vf-bl" /><span className="vf-corner vf-br" />
      <div className="vf-tag">
        {live ? <Chip tone="live" dot>زنده</Chip> : <Chip tone="neutral">بدون تصویر</Chip>}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ readout strip
function Cell({ label, value, sub, bad }: { label: string; value: string; sub?: string; bad?: boolean }) {
  return (
    <div className={cx(bad && "hud-bad")}>
      <span className="hud-label">{label}</span>
      <span className="hud-value">{value}</span>
      {sub && <span className="hud-sub">{sub}</span>}
    </div>
  );
}

/** FPS, latency, dropped frames and queue depth are always visible while scanning (spec §26.4, §35.1). */
export function LiveHud({ metrics }: { metrics: LiveMetrics | null }) {
  const m = metrics;
  const q = m?.queue;
  return (
    <div className="hud hud-wide" aria-label="شاخص‌های زندهٔ جریان تصویر">
      <Cell label="ورودی (فریم/ثانیه)" value={fmtNum(m?.fps_in, 1)} />
      <Cell label="پردازش‌شده (فریم/ثانیه)" value={fmtNum(m?.fps_processed, 1)} />
      <Cell label="تأخیر p50 / p95" value={m ? `${fmtNum(m.latency_ms.p50, 0)} / ${fmtNum(m.latency_ms.p95, 0)}` : "—"} sub="ms" />
      <Cell label="زمان استنتاج (میانگین)" value={fmtNum(m?.inference_ms.avg, 1)} sub="ms" />
      <Cell label="فریم‌های حذف‌شده" value={m ? String(m.totals.frames_dropped) : "—"} sub={m ? `(${(m.drop_ratio * 100).toFixed(1)}%)` : undefined} />
      <Cell label="صف انتظار (حداکثر ۱)" value={q ? `${q.waiting} / ${q.max_waiting_allowed}` : "—"} sub={q ? `دیده‌شده ${q.max_waiting_observed}` : undefined}
        bad={!!q && q.max_waiting_observed > q.max_waiting_allowed} />
    </div>
  );
}

export function LiveFooter({ metrics }: { metrics: LiveMetrics | null }) {
  if (!metrics) return null;
  return (
    <p className="mt-2 text-sm text-ink-2">
      دریافت‌شده <Num>{metrics.totals.frames_received}</Num> · پردازش‌شده <Num>{metrics.totals.frames_processed}</Num> · با چهرهٔ تشخیص‌داده‌شده <Num>{metrics.totals.frames_face_detected}</Num> · حجم جریان <Num>{fmtBytes(metrics.bytes_per_s)}/s</Num>
    </p>
  );
}

// ------------------------------------------------------------------------------------------------ guidance
const FRAME_STATUS_FA: Record<string, string> = { acceptable: "قابل‌قبول", warning: "قابل‌قبول با هشدار", rejected: "رد شد", no_face: "چهره‌ای دیده نمی‌شود" };
const FRAME_STATUS_TONE: Record<string, "ok" | "warn" | "bad" | "neutral"> = { acceptable: "ok", warning: "warn", rejected: "bad", no_face: "bad" };

export function GuidancePanel({ guidance, frame }: { guidance: Guidance | null; frame: FrameMessage | null }) {
  if (!guidance) return <p className="text-ink-2">منتظر شروع اسکن روی گوشی…</p>;
  const arrow = guidance.instruction.arrow;
  const hold = guidance.hold;
  const q = frame?.quality;
  return (
    <div className="grid gap-3">
      <div className="flex items-center gap-3">
        {arrow && <span className="text-cyano" title="جهتی که فرد باید بچرخد (از دید خود فرد)"><Arrow dir={arrow} size={40} /></span>}
        <p className="text-xl font-extrabold leading-snug" aria-live="polite">{guidance.instruction.text}</p>
      </div>
      {guidance.hint && <p className="text-amber font-bold">{guidance.hint.text}</p>}
      {hold.required > 0 && (
        <div>
          <div className="mb-1 flex justify-between text-sm text-ink-2">
            <span>ثبات در حالت درست</span><Num>{Math.min(hold.current, hold.required)} / {hold.required}</Num>
          </div>
          <Ruler value={hold.required ? hold.current / hold.required : 0} label="ثبات در حالت درست" />
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {frame ? (
          <>
            <Chip tone={frame.face_detected ? "ok" : "bad"}>{frame.face_detected ? "چهره دیده می‌شود" : "چهره دیده نمی‌شود"}</Chip>
            {q && <Chip tone={FRAME_STATUS_TONE[q.status] ?? "neutral"}>کیفیت فریم: {FRAME_STATUS_FA[q.status] ?? q.status}</Chip>}
          </>
        ) : <Chip tone="neutral">هنوز فریمی پردازش نشده</Chip>}
      </div>
      {q && q.warnings.length > 0 && (
        <ul className="m-0 grid list-none gap-1 p-0 text-sm">
          {q.warnings.map((w) => (
            <li key={w.code} className={w.severity === "blocking" ? "text-bad" : "text-amber"}>{w.message}</li>
          ))}
        </ul>
      )}
      {frame?.pose && (
        <p className="text-sm text-ink-2" title="چرخش به چپِ فرد = مثبت · بالا = مثبت · کج‌شدن خلاف جهت عقربه‌ها = مثبت">
          زاویهٔ سر: چرخش <Num>{fmtNum(frame.pose.yaw, 1)}°</Num> · شیب <Num>{fmtNum(frame.pose.pitch, 1)}°</Num> · کجی <Num>{fmtNum(frame.pose.roll, 1)}°</Num>
        </p>
      )}
    </div>
  );
}

export function StageList({ guidance }: { guidance: Guidance | null }) {
  if (!guidance) return null;
  const { stages, hold } = guidance;
  return (
    <ol className="m-0 list-none p-0" aria-label="مرحله‌های اسکن">
      {stages.map((s) => (
        <li key={s.key} className={cx("stage", `stage-${s.status}`)} aria-current={s.status === "active" ? "step" : undefined}>
          <span className="stage-glyph" aria-hidden="true">{s.status === "done" ? "✓" : ""}</span>
          <span>
            {stageName(s.key)}
            {!s.required && <span className="ms-2 text-xs font-normal text-ink-3">اختیاری</span>}
            {s.status === "active" && hold.required > 0 && (
              <span className="mt-1 block"><Ruler value={hold.current / hold.required} label={`ثبات در مرحلهٔ ${stageName(s.key)}`} /></span>
            )}
          </span>
          <span className="text-xs text-ink-3">{s.status === "done" ? "انجام شد" : s.status === "skipped" ? "رد شد" : s.status === "active" ? "جاری" : ""}</span>
        </li>
      ))}
    </ol>
  );
}

