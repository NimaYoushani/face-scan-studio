import { type FormEvent, useState } from "react";
import { ApiError, api } from "../services/api";
import { Button, Notice } from "../components/ui";

export function LoginPage({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!key.trim()) return;
    setBusy(true); setError(null);
    try {
      await api.login(key.trim());
      onLoggedIn();
    } catch (err) {
      setError(err instanceof ApiError ? (err.status === 429 ? "تلاش‌های ناموفق زیاد بود. چند دقیقه صبر کنید و دوباره امتحان کنید." : err.message) : "ورود ناموفق بود.");
      setBusy(false);
    }
  };

  return (
    <main className="mx-auto grid min-h-dvh max-w-md content-center gap-6 px-4 py-10">
      <div className="viewfinder grid place-items-center px-6 py-10 text-center" style={{ minHeight: "11rem" }}>
        <span className="vf-corner vf-tl" /><span className="vf-corner vf-tr" /><span className="vf-corner vf-bl" /><span className="vf-corner vf-br" />
        <div>
          <h1 className="text-3xl text-lens-ink">FaceScan Studio</h1>
          <p className="mt-1 text-lens-dim">اسکن راهنمایی‌شدهٔ چهره روی شبکهٔ محلی</p>
        </div>
      </div>
      <form className="plate grid gap-4" onSubmit={submit}>
        <div>
          <h2 className="text-lg">ورود اپراتور</h2>
          <p className="mt-1 text-sm text-ink-2">
            کلید مدیر هنگام روشن شدن سرور در پنجرهٔ ترمینال چاپ می‌شود و در فایل <bdi className="num">data/admin_key</bdi> هم ذخیره است.
          </p>
        </div>
        <div className="grid gap-1">
          <label htmlFor="admin-key" className="font-bold">کلید مدیر</label>
          <input id="admin-key" className="input input-ltr" type="password" autoComplete="off" autoCapitalize="off" spellCheck={false}
            value={key} onChange={(e) => setKey(e.target.value)} autoFocus />
        </div>
        {error && <Notice tone="bad">{error}</Notice>}
        <Button type="submit" variant="primary" size="lg" busy={busy} disabled={!key.trim()}>ورود</Button>
      </form>
      <p className="text-center text-sm text-ink-2">این صفحه فقط روی رایانهٔ اپراتور لازم است. گوشی با QR و بدون کلید وصل می‌شود.</p>
    </main>
  );
}
