/** Pairing: QR code + link for the phone, the phone's connection / consent state, and the HTTPS warning. */
import { api } from "../services/api";
import { fmtCountdown } from "../services/labels";
import type { Pairing, ScanRecord, ServerInfo } from "../types/api";
import { useNow } from "../state/hooks";
import { Button, Chip, CopyButton, Notice } from "./ui";

const STEPS = [
  "گوشی و رایانه باید به یک شبکهٔ Wi-Fi وصل باشند.",
  "QR را با دوربین گوشی بخوانید و پیوند را باز کنید (اگر گوشی هشدار گواهی داد، راهنمای HTTPS در README را ببینید).",
  "متن رضایت را بخوانید؛ فقط پس از پذیرفتن آن دوربین روشن می‌شود.",
  "گوشی را روبه‌روی صورت نگه دارید و دستورها را دنبال کنید.",
];

function isLoopbackUrl(url: string): boolean {
  try {
    const h = new URL(url).hostname;
    return h === "localhost" || h.startsWith("127.") || h === "[::1]";
  } catch {
    return false;
  }
}

export function PairingPanel({ scan, pairing, info, rotating, onRotate }: {
  scan: ScanRecord; pairing: Pairing | null; info: ServerInfo | undefined; rotating: boolean; onRotate: () => void;
}) {
  const now = useNow(1000, !!pairing);
  const remaining = pairing ? Math.floor((Date.parse(pairing.expires_at) - now) / 1000) : 0;
  const expired = !!pairing && remaining <= 0;
  const consent = scan.consent;
  const insecure = info ? !info.network.tls : false;

  return (
    <div className="grid gap-4">
      {insecure && (
        <Notice tone="bad" title="این داشبورد با HTTP باز شده است">
          مرورگر گوشی روی HTTP ساده اجازهٔ دوربین نمی‌دهد. سرور را با HTTPS اجرا کنید (راهنمای mkcert در README.md) و اسکن تازه بسازید.
        </Notice>
      )}

      <div className="grid gap-5 md:grid-cols-[auto_1fr] md:items-start">
        <div className="mx-auto w-[15rem] max-w-full">
          {pairing && !expired ? (
            <img src={api.urls.qr(scan.id, pairing.token.slice(0, 8))} alt="کد QR برای اتصال گوشی" width={240} height={240}
              className="h-auto w-full border border-rule bg-white" style={{ imageRendering: "pixelated" }} />
          ) : (
            <div className="grid aspect-square w-full place-items-center border border-dashed border-ink-3 p-4 text-center text-sm text-ink-2">
              {expired ? "کد اتصال منقضی شد." : "کد اتصال فعالی روی این صفحه نیست."}
            </div>
          )}
          {pairing && !expired && <p className="mt-2 text-center text-sm text-ink-2">اعتبار: <bdi className="num font-bold">{fmtCountdown(remaining)}</bdi></p>}
        </div>

        <div className="grid min-w-0 gap-3">
          <ol className="m-0 grid gap-1 ps-5 text-[.95rem]">
            {STEPS.map((s) => <li key={s}>{s}</li>)}
          </ol>
          {pairing && !expired && (
            <div className="grid gap-1">
              <label className="text-sm text-ink-2" htmlFor="pair-url">پیوند اتصال (فقط برای همین اسکن؛ پیش از شروع اسکن معتبر است)</label>
              <div className="flex gap-2">
                <input id="pair-url" className="input input-ltr min-w-0 text-sm" readOnly value={pairing.url} onFocus={(e) => e.currentTarget.select()} />
                <CopyButton text={pairing.url} />
              </div>
              {isLoopbackUrl(pairing.url) && (
                <p className="text-sm text-bad">این نشانی فقط روی همین رایانه کار می‌کند. داشبورد را با نشانی شبکهٔ محلی باز کنید یا FACESCAN_PUBLIC_HOST را تنظیم کنید.</p>
              )}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={onRotate} busy={rotating} variant={pairing && !expired ? "default" : "primary"}>
              {pairing && !expired ? "ساخت کد تازه" : "نمایش کد اتصال"}
            </Button>
            {scan.camera_connected && !pairing && (
              <span className="text-sm text-amber">گوشی همین حالا وصل است؛ کد تازه فقط پیوند قبلی را باطل می‌کند.</span>
            )}
          </div>
        </div>
      </div>

      <div className="sunk flex flex-wrap items-center gap-x-5 gap-y-2" aria-label="وضعیت گوشی">
        <Chip tone={scan.camera_connected ? "ok" : "neutral"} dot>{scan.camera_connected ? "گوشی وصل است" : "منتظر اتصال گوشی"}</Chip>
        <Chip tone={consent?.processing ? "ok" : "neutral"}>{consent?.processing ? "رضایت پردازش ثبت شد" : "رضایت هنوز ثبت نشده"}</Chip>
        {consent?.processing && (
          <>
            <Chip tone="neutral">ذخیرهٔ تصاویر خام: {consent.store_frames ? "بله" : "خیر"}</Chip>
            <Chip tone="neutral">صدور برای آموزش: {consent.training_export ? "بله" : "خیر"}</Chip>
          </>
        )}
        <span className="text-sm text-ink-2">اسکن وقتی شروع می‌شود که فرد روی گوشی رضایت را بپذیرد و «شروع» را بزند.</span>
      </div>
    </div>
  );
}
