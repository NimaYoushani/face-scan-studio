import { useEffect, useState } from "react";
import { navigate } from "../app/router";
import { pairingCache } from "../app/pairingCache";
import { Busy, Button, Chip, Notice, Num, Plate, cx } from "../components/ui";
import { ApiError, api } from "../services/api";
import { fmtDateTime, fmtDuration, shortId } from "../services/format";
import {
  CALIBRATION_STATUS_FA, CALIBRATION_STATUS_TONE, QUALITY_STATUS_FA, QUALITY_STATUS_TONE, SCAN_STATUS_FA, SCAN_STATUS_TONE,
} from "../services/labels";
import { useAsync } from "../state/hooks";
import { useInfo } from "../state/info";
import { isActive, type CalibrationProvider, type ScanRecord } from "../types/api";

function NewScanPlate() {
  const info = useInfo();
  const [calibration, setCalibration] = useState<CalibrationProvider>("none");
  const [busy, setBusy] = useState<"scan" | "demo" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const provider = info.data?.provider;
  const ready = !!provider?.ready;

  const create = async (demo: boolean) => {
    setBusy(demo ? "demo" : "scan"); setError(null);
    try {
      const r = await api.createScan({ calibration, demo });
      pairingCache.set(r.scan.id, r.pairing);
      navigate(`/scan/${r.scan.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "ساخت اسکن ناموفق بود.");
      setBusy(null);
    }
  };

  return (
    <Plate title="اسکن تازه">
      <div className="grid gap-4">
        {provider && !provider.ready && (
          <Notice tone="bad" title="موتور تشخیص چهره آماده نیست">
            {provider.error ?? "فایل مدل MediaPipe پیدا نشد."} برای دانلود مدل: <bdi className="num">python scripts/download_model.py</bdi>
          </Notice>
        )}
        <fieldset className="m-0 grid gap-2 border-0 p-0">
          <legend className="mb-1 font-bold">مقیاس اندازه‌ها</legend>
          <label className="choice">
            <input type="radio" name="calibration" checked={calibration === "none"} onChange={() => setCalibration("none")} />
            <span><b>بدون کالیبراسیون</b> (پیش‌فرض)<span className="block text-sm text-ink-2">فقط نسبت‌ها و اندازه‌های نسبی به عرض صورت؛ هیچ مقدار میلی‌متری ساخته نمی‌شود.</span></span>
          </label>
          <label className="choice">
            <input type="radio" name="calibration" checked={calibration === "iris_prior"} onChange={() => setCalibration("iris_prior")} />
            <span><b>قطر عنبیه (آزمایشی)</b><span className="block text-sm text-ink-2">مقدار میلی‌متری تخمینی با خطای چند درصد؛ اعتبارسنجی‌نشده و همیشه با برچسب «تخمینی».</span></span>
          </label>
        </fieldset>
        <Button variant="primary" size="lg" busy={busy === "scan"} disabled={!ready || busy !== null} onClick={() => create(false)}>ساخت اسکن و کد اتصال گوشی</Button>
        {provider?.synthetic && (
          <div className="sunk grid gap-2">
            <p className="text-sm">موتور فعلی تصنیعی است: می‌توانید بدون گوشی یک اسکن نمایشی اجرا کنید (داده‌اش ساختگی و برچسب‌خورده است).</p>
            <Button busy={busy === "demo"} disabled={busy !== null} onClick={() => create(true)}>اجرای اسکن نمایشی</Button>
          </div>
        )}
        {error && <Notice tone="bad">{error}</Notice>}
      </div>
    </Plate>
  );
}

function ServerPlate() {
  const { data: info } = useInfo();
  if (!info) return null;
  return (
    <Plate title="سرور">
      <dl className="kv">
        <dt>موتور</dt><dd>{info.provider.name} {info.provider.synthetic ? "(تصنیعی)" : ""}</dd>
        <dt>اتصال</dt><dd>{info.network.tls ? "HTTPS ✓" : "HTTP (دوربین گوشی کار نمی‌کند)"}</dd>
        <dt>نشانی گوشی</dt><dd><bdi className="num">{info.network.phone_origin}</bdi></dd>
        <dt>نسخه</dt><dd><bdi className="num">{info.version}</bdi> · بسته <bdi className="num">{info.package_version}</bdi></dd>
      </dl>
    </Plate>
  );
}

export function HomePage() {
  const { data: info } = useInfo();
  const list = useAsync(() => api.listScans({ limit: 50 }), []);
  const anyActive = !!list.data?.items.some((s) => isActive(s.status));
  useEffect(() => {
    if (!anyActive) return;
    const t = setInterval(list.reload, 4000);
    return () => clearInterval(t);
  }, [anyActive, list.reload]);

  return (
    <div className="grid gap-5 py-6 lg:grid-cols-[minmax(0,24rem)_minmax(0,1fr)] lg:items-start">
      <div className="grid gap-5">
        {info?.warnings.map((w) => <Notice key={w.code} tone={w.severity === "error" ? "bad" : "warn"}>{w.message}</Notice>)}
        <NewScanPlate />
        <ServerPlate />
      </div>
      <Plate title="اسکن‌ها" actions={list.data ? <span className="text-sm text-ink-2"><Num>{list.data.total}</Num> مورد</span> : undefined} className="min-w-0">
        {list.loading && !list.data ? <Busy /> : list.error ? <Notice tone="bad">{list.error.message}</Notice> : list.data && list.data.items.length === 0 ? (
          <p className="py-8 text-center text-ink-2">هنوز اسکنی نیست. از پنل کناری یک اسکن تازه بسازید.</p>
        ) : (
          <div className="scroll-x">
            <table className="tbl tbl-click">
              <caption className="sr-only">فهرست اسکن‌ها</caption>
              <thead><tr><th>زمان</th><th>شناسه</th><th>وضعیت</th><th>کیفیت</th><th>مقیاس</th><th>مدت</th></tr></thead>
              <tbody>
                {list.data?.items.map((s) => <ScanRow key={s.id} s={s} />)}
              </tbody>
            </table>
          </div>
        )}
      </Plate>
    </div>
  );
}

function ScanRow({ s }: { s: ScanRecord }) {
  const dur = s.started_at && s.ended_at ? (Date.parse(s.ended_at) - Date.parse(s.started_at)) / 1000 : null;
  const open = () => navigate(`/scan/${s.id}`);
  return (
    <tr onClick={open}>
      <td className="whitespace-nowrap"><a href={`/scan/${s.id}`} onClick={(e) => { e.preventDefault(); e.stopPropagation(); open(); }} className="font-bold">{fmtDateTime(s.created_at)}</a></td>
      <td><Num>{shortId(s.id)}</Num>{s.synthetic && <> <Chip tone="warn">نمایشی</Chip></>}</td>
      <td><Chip tone={SCAN_STATUS_TONE[s.status]} dot={s.status === "scanning"}>{SCAN_STATUS_FA[s.status]}</Chip></td>
      <td>{s.quality_status ? <Chip tone={QUALITY_STATUS_TONE[s.quality_status]}>{QUALITY_STATUS_FA[s.quality_status]}</Chip> : "—"}</td>
      <td className={cx("whitespace-nowrap")}>{s.calibration_status ? <Chip tone={CALIBRATION_STATUS_TONE[s.calibration_status]}>{CALIBRATION_STATUS_FA[s.calibration_status]}</Chip> : "—"}</td>
      <td className="whitespace-nowrap">{fmtDuration(dur)}</td>
    </tr>
  );
}
