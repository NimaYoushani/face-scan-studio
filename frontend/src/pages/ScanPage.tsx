import { type ReactNode, useCallback, useEffect, useState } from "react";
import { Link, navigate } from "../app/router";
import { pairingCache } from "../app/pairingCache";
import { GuidancePanel, LiveFooter, LiveHud, StageList, Viewfinder } from "../components/live";
import { PairingPanel } from "../components/pairing";
import {
  CalibrationPanel, DeletePanel, ExportPanel, MeasurementsTable, PreviewGallery, PrivacyPanel, QualityPanel, SummaryStrip,
} from "../components/results";
import { Band, Busy, Button, Chip, Notice, Num, Plate } from "../components/ui";
import { Viewer3D } from "../components/Viewer3D";
import { ApiError, api } from "../services/api";
import { fmtDateTime, shortId } from "../services/format";
import { SCAN_STATUS_FA, SCAN_STATUS_TONE, endReason } from "../services/labels";
import { useAsync, useDashboardFeed, type LiveState } from "../state/hooks";
import { useInfo } from "../state/info";
import { isActive, type Pairing, type ScanRecord } from "../types/api";

const errText = (e: unknown): string => (e instanceof ApiError || e instanceof Error ? e.message : "خطای نامشخص");

function Section<T>({ state, children }: { state: { data: T | undefined; error: Error | null; loading: boolean }; children: (data: T) => ReactNode }) {
  if (state.error) return <Notice tone="bad">{state.error.message}</Notice>;
  if (!state.data) return <Busy />;
  return <>{children(state.data)}</>;
}

function ResultsView({ scan, onDeleted }: { scan: ScanRecord; onDeleted: () => void }) {
  const measurements = useAsync(() => api.measurements(scan.id), [scan.id]);
  const quality = useAsync(() => api.quality(scan.id), [scan.id]);
  const calibration = useAsync(() => api.calibration(scan.id), [scan.id]);
  const model = useAsync(() => api.model(scan.id), [scan.id]);
  return (
    <div className="pb-10">
      {scan.status === "interrupted" && (
        <div className="mb-5">
          <Notice tone="warn" title="اسکن نیمه‌تمام ماند">
            {endReason(scan.end_reason) ?? endReason(scan.error?.code)} نتیجه فقط از داده‌ای ساخته شده که تا آن لحظه گرفته شده بود؛ بخش «کیفیت» محدودیت‌ها را می‌گوید.
          </Notice>
        </div>
      )}
      {scan.synthetic && (
        <div className="mb-5">
          <Notice tone="warn" title="داده نمایشی (تصنیعی)">این نتیجه از یک چهرهٔ ساختگی ساخته شده و به هیچ فرد واقعی مربوط نیست؛ برای آموزش یا ارزیابی دقت اندازه‌گیری مناسب نیست.</Notice>
        </div>
      )}
      <SummaryStrip scan={scan} quality={quality.data} calibration={calibration.data} />

      <div className="mt-6">
        <Band title="مدل سه‌بعدی" hint="مدل تقریبی از نقاط چهره؛ بچرخانید و از نماهای ثابت استفاده کنید.">
          <div className="grid gap-6">
            <Viewer3D scanId={scan.id} model={model.data} />
            <PreviewGallery scanId={scan.id} />
          </div>
        </Band>
        <Band id="measurements" title="اندازه‌ها" hint="هر مقدار با واحد و وضعیت درست خودش آمده است: میلی‌متر فقط با کالیبراسیون، وگرنه نسبت.">
          <Section state={measurements}>{(doc) => <MeasurementsTable doc={doc} />}</Section>
        </Band>
        <Band id="quality" title="کیفیت داده" hint="شاخص‌ها جدا از هم نمایش داده می‌شوند؛ یک امتیاز کلی ساخته نمی‌شود.">
          <Section state={quality}>{(doc) => <QualityPanel doc={doc} />}</Section>
        </Band>
        <Band id="calibration" title="کالیبراسیون" hint="چه چیزی مقیاس میلی‌متری را تعیین کرده و چقدر می‌شود به آن اعتماد کرد.">
          <Section state={calibration}>{(doc) => <CalibrationPanel doc={doc} />}</Section>
        </Band>
        <Band id="privacy" title="رضایت و داده‌ها" hint="چه چیزی با اجازهٔ چه کسی و کجا ذخیره شده است.">
          <PrivacyPanel scan={scan} />
        </Band>
        <Band id="export" title="خروجی" hint="بستهٔ ZIP با مانیفست، اسکیما و اعتبارسنج مستقل.">
          <ExportPanel scan={scan} />
        </Band>
        <Band id="delete" title="حذف داده‌ها">
          <DeletePanel scan={scan} onDeleted={onDeleted} />
        </Band>
      </div>
    </div>
  );
}

function EndedNotice({ scan }: { scan: ScanRecord }) {
  // cause = why the scan stopped; why = why there is no result. Cancel / expiry are already named by the title.
  const withCause = scan.status === "interrupted" || scan.status === "failed";
  const parts = [withCause ? endReason(scan.end_reason) : null, endReason(scan.error?.code) ?? scan.error?.message ?? null];
  const reason = parts.filter((x, i): x is string => !!x && parts.indexOf(x) === i).join(" ");
  const tone = scan.status === "failed" ? "bad" : "warn";
  const title = { interrupted: "اسکن نیمه‌تمام ماند و نتیجه‌ای ساخته نشد", failed: "اسکن ناموفق بود", cancelled: "اسکن لغو شد", expired: "این اسکن منقضی شد" }[scan.status as string] ?? "اسکن تمام شد";
  return (
    <Notice tone={tone} title={title}>
      {reason}{" "}
      {scan.status === "expired" ? "کد اتصال بدون استفاده ماند؛ یک اسکن تازه بسازید." : "اسکن تازه‌ای بسازید و دوباره امتحان کنید."}
    </Notice>
  );
}

function LiveView({ scan, live, send, onAction, busyAction }: {
  scan: ScanRecord; live: LiveState; send: (c: "skip_stage" | "restart_stage") => boolean; onAction: (a: "stop" | "cancel") => void; busyAction: string | null;
}) {
  const guidance = live.guidance ?? scan.live?.guidance ?? null;
  const current = guidance?.stages[guidance.stage_index];
  const canSkip = !!current && !current.required && current.status === "active";
  const [confirmCancel, setConfirmCancel] = useState(false);
  return (
    <div className="grid gap-5 py-6 lg:grid-cols-[minmax(0,32rem)_minmax(0,1fr)] lg:items-start">
      <div>
        <Viewfinder previewUrl={live.previewUrl} previewFrameId={live.previewFrameId} size={live.previewSize} overlay={live.overlay} showOverlay
          live={live.connection === "open" && !!live.previewUrl}
          emptyText={live.previewEnabled ? "منتظر اولین تصویر از گوشی…" : "پیش‌نمایش برای داشبورد خاموش است (FACESCAN_PREVIEW=0)؛ اسکن ادامه دارد."} />
        <LiveHud metrics={live.metrics} />
        <LiveFooter metrics={live.metrics} />
        {live.connection !== "open" && <p className="mt-2 text-sm text-amber">اتصال زندهٔ داشبورد: {live.connection === "reconnecting" ? "در حال اتصال دوباره…" : live.connection === "connecting" ? "در حال اتصال…" : "قطع است"}</p>}
        {live.lastError && <p className="mt-1 text-sm text-bad">{live.lastError}</p>}
      </div>
      <div className="grid gap-5">
        <Plate title="راهنمای فرد"><GuidancePanel guidance={guidance} frame={live.frame} /></Plate>
        <Plate title="مرحله‌ها"><StageList guidance={guidance} /></Plate>
        <Plate title="فرمان‌ها">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" onClick={() => onAction("stop")} busy={busyAction === "stop"} disabled={!guidance?.ready_to_finish && !live.frame}
              title="اسکن را همین‌جا تمام می‌کند و از داده‌های موجود نتیجه می‌سازد">پایان و ساخت نتیجه</Button>
            <Button onClick={() => send("restart_stage")} disabled={!current || current.status !== "active"}>تکرار این مرحله</Button>
            <Button onClick={() => send("skip_stage")} disabled={!canSkip} title={canSkip ? undefined : "فقط مرحله‌های اختیاری را می‌شود رد کرد"}>رد کردن مرحلهٔ اختیاری</Button>
            {!confirmCancel ? <Button variant="danger" onClick={() => setConfirmCancel(true)}>لغو</Button> : (
              <span className="flex items-center gap-2">
                <span className="text-sm font-bold">داده‌های این اسکن دور ریخته می‌شود.</span>
                <Button variant="solid-danger" size="sm" onClick={() => onAction("cancel")} busy={busyAction === "cancel"}>بله، لغو کن</Button>
                <Button size="sm" onClick={() => setConfirmCancel(false)}>نه</Button>
              </span>
            )}
          </div>
          {guidance?.ready_to_finish && <p className="mt-2 text-sm text-ok">همهٔ مرحله‌های لازم انجام شده؛ به‌زودی خودکار تمام می‌شود یا می‌توانید همین حالا پایان دهید.</p>}
        </Plate>
      </div>
    </div>
  );
}

export function ScanPage({ id }: { id: string }) {
  const { data: info } = useInfo();
  const [scan, setScan] = useState<ScanRecord | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [pairing, setPairing] = useState<Pairing | null>(() => pairingCache.get(id));
  const [rotating, setRotating] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    setScan(null); setLoadError(null); setPairing(pairingCache.get(id));
    let live = true;
    api.getScan(id).then((r) => { if (live) setScan(r.scan); }, (e: unknown) => { if (live) setLoadError(e instanceof ApiError ? e : new ApiError(0, "error", errText(e))); });
    return () => { live = false; };
  }, [id]);

  const onScan = useCallback((s: ScanRecord) => { if (s.id === id) setScan(s); }, [id]);
  const { live, send } = useDashboardFeed(scan, onScan);

  // fallback while the live socket is not open: poll the REST status
  const status = scan?.status;
  useEffect(() => {
    if (!status || !isActive(status) || live.connection === "open") return;
    const t = setInterval(() => { api.getScan(id).then((r) => setScan(r.scan), () => undefined); }, 2000);
    return () => clearInterval(t);
  }, [id, status, live.connection]);

  // the pairing link is consumed once the scan starts
  useEffect(() => {
    if (status && status !== "waiting_for_camera") { pairingCache.clear(id); setPairing(null); }
  }, [id, status]);

  const rotate = async () => {
    setRotating(true); setActionError(null);
    try {
      const r = await api.rotatePairing(id);
      pairingCache.set(id, r.pairing); setPairing(r.pairing); setScan(r.scan);
    } catch (e) { setActionError(errText(e)); } finally { setRotating(false); }
  };

  const act = async (a: "stop" | "cancel") => {
    setBusyAction(a); setActionError(null);
    try {
      const r = a === "stop" ? await api.stopScan(id) : await api.cancelScan(id);
      setScan(r.scan);
    } catch (e) { setActionError(errText(e)); } finally { setBusyAction(null); }
  };

  if (loadError) {
    return (
      <div className="py-10"><Notice tone="bad" title={loadError.status === 404 ? "این اسکن پیدا نشد" : "بارگذاری اسکن ناموفق بود"}>
        {loadError.status === 404 ? "ممکن است حذف شده باشد." : loadError.message} <Link href="/">بازگشت به فهرست</Link>
      </Notice></div>
    );
  }
  if (!scan) return <Busy />;

  const waiting = scan.status === "waiting_for_camera";
  return (
    <div>
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-rule py-4">
        <Link href="/" className="btn btn-sm btn-ghost" aria-label="بازگشت به فهرست اسکن‌ها">‹ فهرست</Link>
        <h1 className="text-xl">اسکن <Num>{shortId(scan.id)}</Num></h1>
        <Chip tone={SCAN_STATUS_TONE[scan.status]} dot={scan.status === "scanning"}>{SCAN_STATUS_FA[scan.status]}</Chip>
        {scan.synthetic && <Chip tone="warn">نمایشی (تصنیعی)</Chip>}
        <span className="text-sm text-ink-2">{fmtDateTime(scan.created_at)}</span>
        <span className="ms-auto flex gap-2">
          {waiting && <Button variant="danger" size="sm" onClick={() => act("cancel")} busy={busyAction === "cancel"}>لغو اسکن</Button>}
        </span>
      </header>

      {actionError && <div className="mt-4"><Notice tone="bad">{actionError}</Notice></div>}

      {waiting && (
        scan.synthetic && !scan.camera_connected && !pairing
          ? <div className="py-6"><Plate title="اسکن نمایشی"><Busy>اسکن نمایشی در حال راه‌اندازی است…</Busy></Plate></div>
          : <div className="py-6"><Plate title="اتصال گوشی"><PairingPanel scan={scan} pairing={pairing} info={info} rotating={rotating} onRotate={rotate} /></Plate></div>
      )}
      {scan.status === "scanning" && <LiveView scan={scan} live={live} send={send} onAction={act} busyAction={busyAction} />}
      {scan.status === "processing" && (
        <div className="py-6"><Plate title="در حال ساخت نتیجه"><Busy>مدل، اندازه‌ها و گزارش کیفیت ساخته می‌شود؛ چند ثانیه صبر کنید…</Busy></Plate></div>
      )}
      {!isActive(scan.status) && (
        scan.has_results
          ? <div className="py-6"><ResultsView scan={scan} onDeleted={() => { pairingCache.clear(id); navigate("/"); }} /></div>
          : <div className="grid gap-5 py-6"><EndedNotice scan={scan} /><Band id="delete" title="حذف داده‌ها"><DeletePanel scan={scan} onDeleted={() => navigate("/")} /></Band></div>
      )}
    </div>
  );
}
