/**
 * Application shell.
 *  - `/mobile`  : the phone camera page. Public by design: the phone holds only a one-scan pairing token.
 *  - the rest   : the operator dashboard; needs the admin session (HttpOnly cookie), otherwise the login page.
 */
import { useCallback, useEffect, useState } from "react";
import { Button, Busy, Mark, Notice } from "../components/ui";
import { HomePage } from "../pages/HomePage";
import { LoginPage } from "../pages/LoginPage";
import { MobilePage } from "../pages/MobilePage";
import { ScanPage } from "../pages/ScanPage";
import { ApiError, api, onUnauthorized } from "../services/api";
import { InfoProvider } from "../state/info";
import { type Route, Link, matchRoute, navigate, usePath } from "./router";

type Auth = "checking" | "in" | "out" | "unreachable";

export function App() {
  const route = matchRoute(usePath());
  if (route.name === "mobile") return <MobilePage />;
  return <Operator route={route} />;
}

function Operator({ route }: { route: Route }) {
  const [auth, setAuth] = useState<Auth>("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    setAuth("checking");
    api.session().then(
      (s) => { if (live) setAuth(s.authenticated ? "in" : "out"); },
      (e: unknown) => { if (live) setAuth(e instanceof ApiError && e.status === 401 ? "out" : "unreachable"); },
    );
    return () => { live = false; };
  }, [attempt]);

  useEffect(() => onUnauthorized(() => setAuth("out")), []);

  useEffect(() => {
    document.title = route.name === "scan" ? "اسکن · FaceScan Studio" : "FaceScan Studio";
  }, [route.name]);

  const logout = useCallback(async () => {
    try { await api.logout(); } catch { /* the cookie may already be gone; the login page is the right place either way */ }
    setAuth("out");
    navigate("/", { replace: true });
  }, []);

  if (auth === "checking") {
    return <main className="grid min-h-dvh place-items-center"><Busy>در حال بررسی نشست…</Busy></main>;
  }
  if (auth === "unreachable") {
    return (
      <main className="mx-auto grid min-h-dvh max-w-md content-center gap-4 px-4">
        <Notice tone="bad" title="به سرور وصل نشدیم">سرور FaceScan روشن است؟ اگر از رایانهٔ دیگری وارد شده‌اید، آدرس و شبکه را بررسی کنید.</Notice>
        <Button variant="primary" onClick={() => setAttempt((n) => n + 1)}>تلاش دوباره</Button>
      </main>
    );
  }
  if (auth === "out") return <LoginPage onLoggedIn={() => setAuth("in")} />;

  return (
    <InfoProvider>
      <a className="skip-link" href="#main">رفتن به محتوا</a>
      <header className="topbar">
        <div className="shell flex items-center gap-3 py-3">
          <Link href="/" className="flex items-center gap-3" aria-label="FaceScan Studio، صفحهٔ اصلی">
            <Mark size={30} />
            <b className="text-lg">FaceScan Studio</b>
          </Link>
          <span className="hidden text-sm text-lens-dim sm:inline">اسکن راهنمایی‌شدهٔ چهره روی شبکهٔ محلی</span>
          <span className="ms-auto"><Button size="sm" onClick={logout}>خروج</Button></span>
        </div>
      </header>
      <main id="main" className="shell pb-20" tabIndex={-1}>
        {route.name === "home" && <HomePage />}
        {route.name === "scan" && <ScanPage key={route.id} id={route.id} />}
        {route.name === "notfound" && (
          <section className="plate mt-8 grid gap-3">
            <h1 className="text-xl">صفحه پیدا نشد</h1>
            <p className="text-ink-2">این نشانی در FaceScan Studio وجود ندارد.</p>
            <div><Link href="/" className="btn">بازگشت به فهرست اسکن‌ها</Link></div>
          </section>
        )}
      </main>
    </InfoProvider>
  );
}
