/**
 * The phone page (`/mobile#s=<session>&t=<token>`): a camera client and nothing else (spec §3, §26).
 *
 * Order matters for privacy: read pairing link -> show the consent text -> record consent on the PC -> ONLY THEN ask the
 * browser for the camera. Frames go to the PC over WSS as binary envelopes, one in flight; nothing is stored on the phone.
 * The preview is mirrored by CSS for the person's comfort; the frames that are sent are never mirrored.
 */
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Arrow, Button, Chip, Mark, Notice, Num, Ruler } from "../components/ui";
import { ApiError, phoneApi } from "../services/api";
import { CameraClient, CameraError, wsUrl } from "../services/cameraClient";
import { CameraAccessError, FrameGrabber, cameraAvailability, keepScreenAwake, openFrontCamera, readTrackSettings } from "../services/capture";
import { endReason, stageName } from "../services/labels";
import {
  type Explained, type KeyValueStore, type LinkSource, type PairingParams, type PairingRead,
  explainLinkProblem, explainPairingError, forgetParams, parsePastedLink, readPairing, saveParams, techLine,
} from "../services/pairingLink";
import type { CameraConfigResponse, FrameQualityPublic, Guidance, ScanStatus } from "../types/api";

// ------------------------------------------------------------------------------------------------ pairing link
let firstPairingRead: PairingRead | undefined;

/** `sessionStorage` can throw just by being touched (storage blocked); the page then simply works without the reload feature. */
function tabStorage(): KeyValueStore | null {
  try { return window.sessionStorage; } catch { return null; }
}

/**
 * The link carries the secret in the URL FRAGMENT (never sent to a server, absent from logs and Referer). It is read once
 * and removed from the address bar. A copy stays in this tab's sessionStorage so a reload does not lose it (see
 * services/pairingLink.ts); that copy is erased when the link is dead or the scan is over.
 */
function readLinkOnce(): PairingRead {
  if (firstPairingRead === undefined) {
    firstPairingRead = readPairing(window.location.hash, tabStorage());
    if (window.location.hash) window.history.replaceState(null, "", window.location.pathname);
  }
  return firstPairingRead;
}

type Phase =
  | { name: "loading" }
  | { name: "invalid"; title: string; message: string; tech: string }
  | { name: "consent" }
  | { name: "starting"; step: string }
  | { name: "scanning" }
  | { name: "finishing" }
  | { name: "done"; status: ScanStatus | "disconnected"; reason: string | null; hasResults: boolean }
  | { name: "error"; message: string; tech: string };

type Failure = Explained & { code: string; http?: number };

function explainFailure(e: unknown): Failure {
  if (e instanceof ApiError) return { ...explainPairingError(e), code: e.code, http: e.status };
  return { title: "اتصال ممکن نیست", text: "خطای نامشخص.", terminal: false, code: "unknown" };
}

/** The small technical line under an error: what the page saw, never the link's secrets. Lets "it says QR again" be told apart. */
function TechLine({ line }: { line: string }) {
  return (
    <p className="text-sm text-ink-2">
      جزئیات فنی (اگر مشکل ماند این خط را بفرستید):
      <bdi className="num block" dir="ltr" style={{ overflowWrap: "anywhere" }}>{line}</bdi>
    </p>
  );
}

/** The fallback when the QR cannot carry the link into this page: paste the whole link by hand. */
function PasteLink({ onLink }: { onLink: (text: string) => string | null }) {
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <details className="grid gap-2">
      <summary className="cursor-pointer font-bold">پیوند را دستی وارد کنید</summary>
      <div className="mt-2 grid gap-2">
        <p className="text-sm text-ink-2">پیوند کامل را از کادر «نشانی اتصال» داشبورد رایانه کپی کنید، برای گوشی بفرستید (مثلاً در پیام‌رسان) و اینجا بچسبانید.</p>
        <textarea
          className="input input-ltr min-w-0 text-sm" rows={3} dir="ltr" value={text} placeholder="https://…/mobile#s=…&t=…"
          autoCapitalize="off" autoCorrect="off" spellCheck={false}
          onChange={(e) => { setText(e.target.value); setProblem(null); }}
        />
        {problem && <p className="text-sm text-bad" role="alert">{problem}</p>}
        <Button variant="primary" size="lg" className="btn-phone" disabled={!text.trim()} onClick={() => setProblem(onLink(text))}>ادامه با این پیوند</Button>
      </div>
    </details>
  );
}

const FRAME_STATUS_FA: Record<string, string> = { acceptable: "کیفیت خوب", warning: "کیفیت متوسط", rejected: "کیفیت پایین", no_face: "چهره دیده نمی‌شود" };

function Shell({ children }: { children: ReactNode }) {
  return (
    <main className="phone">
      <header className="mb-4 flex items-center gap-3">
        <Mark size={36} />
        <b className="text-lg">FaceScan Studio</b>
      </header>
      <div className="flex flex-1 flex-col gap-4">{children}</div>
    </main>
  );
}

// ------------------------------------------------------------------------------------------------ page
export function MobilePage() {
  const first = readLinkOnce();
  const sourceRef = useRef<LinkSource>(first.source);
  /** What the page saw, as one line for the person to read out; the link's secrets are never in it. */
  const diag = useCallback((code: string, http?: number): string => techLine({
    code, http, scheme: window.location.protocol, secure: typeof window.isSecureContext === "boolean" ? window.isSecureContext : null,
    hadFragment: first.hadFragment, source: sourceRef.current,
  }), [first]);
  const [params, setParams] = useState<PairingParams | null>(first.params);
  const [phase, setPhase] = useState<Phase>(() => {
    if (first.params) return { name: "loading" };
    const x = explainLinkProblem(first.problem);
    return { name: "invalid", title: x.title, message: x.text, tech: diag("link_incomplete") };
  });
  const [cfg, setCfg] = useState<CameraConfigResponse | null>(null);
  const [agree, setAgree] = useState(false);
  const [storeFrames, setStoreFrames] = useState(false);
  const [training, setTraining] = useState(false);
  const [busy, setBusy] = useState(false);
  const [guidance, setGuidance] = useState<Guidance | null>(null);
  const [face, setFace] = useState<{ detected: boolean; quality: FrameQualityPublic | null }>({ detected: false, quality: null });
  const [notice, setNotice] = useState<string | null>(null);
  const [link, setLink] = useState<{ rtt: number | null; sent: number; skipped: number }>({ rtt: null, sent: 0, skipped: 0 });
  const [wasHidden, setWasHidden] = useState(false);

  const videoRef = useRef<HTMLVideoElement>(null);
  const clientRef = useRef<CameraClient | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const wakeRef = useRef<{ release: () => void } | null>(null);
  const finishedRef = useRef(false);
  const phaseRef = useRef(phase);
  phaseRef.current = phase;

  const avail = cameraAvailability();

  const releaseAll = useCallback(() => {
    wakeRef.current?.release(); wakeRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop()); streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    clientRef.current?.close(); clientRef.current = null;
  }, []);
  useEffect(() => releaseAll, [releaseAll]);

  /** The link can never work again (the server said so): show why, and do not keep a dead secret in the tab. */
  const showInvalid = useCallback((f: Failure) => {
    if (f.terminal) forgetParams(tabStorage());
    setPhase({ name: "invalid", title: f.title, message: f.text, tech: diag(f.code, f.http) });
  }, [diag]);

  // 1) load the pairing configuration
  useEffect(() => {
    if (!params) return;
    let live = true;
    phoneApi.config(params.sessionId, params.token).then((c) => {
      if (!live) return;
      if (c.status !== "waiting_for_camera") { showInvalid({ ...explainPairingError({ status: 409, code: "session_closed", message: "" }), code: "session_closed", http: 200 }); return; }
      setCfg(c); setPhase({ name: "consent" });
    }, (e: unknown) => { if (live) showInvalid(explainFailure(e)); });
    return () => { live = false; };
  }, [params, showInvalid]);

  /** The person pasted the whole link by hand (the QR scanner had dropped the part after '#'). Returns a problem text, or null when accepted. */
  const acceptPastedLink = (text: string): string | null => {
    const r = parsePastedLink(text);
    if (!r.ok) return "این متن یک پیوند اتصال کامل نیست؛ باید شامل «#s=…&t=…» باشد. دوباره از کادر «نشانی اتصال» داشبورد کپی کنید.";
    sourceRef.current = "pasted";
    saveParams(tabStorage(), r.params);
    setCfg(null); setParams(r.params); setPhase({ name: "loading" });
    return null;
  };

  // 2) consent -> camera
  const accept = async () => {
    if (!params || !cfg || !agree) return;
    setBusy(true);
    try {
      await phoneApi.consent(params.sessionId, params.token, { processing: true, store_frames: storeFrames, training_export: training, policy_version: cfg.policy_version });
      setPhase({ name: "starting", step: "در حال روشن کردن دوربین…" });
    } catch (e) {
      const f = explainFailure(e);
      if (f.terminal) showInvalid(f);
      else setPhase({ name: "error", message: f.text, tech: diag(f.code, f.http) });
    } finally {
      setBusy(false);
    }
  };

  const begin = useCallback(async () => {
    if (!params || !cfg) return;
    try {
      const stream = await openFrontCamera(cfg.capture);
      streamRef.current = stream;
      const video = videoRef.current;
      if (!video) throw new CameraAccessError("unknown", "عنصر ویدیو آماده نیست.");
      video.srcObject = stream;
      await video.play();
      for (let i = 0; i < 80 && video.videoWidth === 0; i++) await new Promise((r) => setTimeout(r, 50));
      if (video.videoWidth === 0) throw new CameraAccessError("unknown", "تصویر دوربین آماده نشد.");
      wakeRef.current = await keepScreenAwake();

      setPhase({ name: "starting", step: "در حال اتصال به رایانه…" });
      const client = new CameraClient({ url: wsUrl(cfg.websocket), token: params.token, protocol: cfg.protocol });
      clientRef.current = client;
      finishedRef.current = false;
      client.handlers = {
        onFrameResult: (m) => { setGuidance(m.guidance); setFace({ detected: m.face_detected, quality: m.quality }); },
        onError: (m) => { setNotice(m.message); },
        onFinished: (m) => {
          finishedRef.current = true;
          releaseAll();
          forgetParams(tabStorage());                                // the single-use link is spent
          setPhase({ name: "done", status: m.status, reason: endReason(m.error?.code) ?? endReason(m.reason), hasResults: m.has_results });
        },
        onClose: () => {
          if (finishedRef.current) return;
          const p = phaseRef.current.name;
          if (p === "scanning" || p === "finishing") {
            releaseAll();
            forgetParams(tabStorage());
            setPhase({ name: "done", status: "disconnected", reason: "اتصال با رایانه قطع شد. اسکن متوقف شد.", hasResults: false });
          }
        },
      };
      await client.connect();
      setPhase({ name: "starting", step: "در حال شروع اسکن…" });
      const s = readTrackSettings(stream);
      await client.startScan({
        scan_id: cfg.scan_id, requested_resolution: cfg.capture.requested_resolution, requested_fps: cfg.capture.requested_fps,
        jpeg_quality: cfg.capture.jpeg_quality,
        actual: { width: video.videoWidth, height: video.videoHeight, frame_rate: s.frame_rate, facing_mode: s.facing_mode },
      });
      setPhase({ name: "scanning" });
    } catch (e) {
      releaseAll();
      if (e instanceof CameraAccessError) setPhase({ name: "error", message: e.message, tech: diag(e.problem) });
      else if (e instanceof CameraError) setPhase({ name: "error", message: e.message, tech: diag(e.closeCode ? `${e.code}_ws${e.closeCode}` : e.code) });
      else { const f = explainFailure(e); setPhase({ name: "error", message: f.text, tech: diag(f.code, f.http) }); }
    }
  }, [params, cfg, releaseAll, diag]);

  const startedRef = useRef(false);
  useEffect(() => {
    if (phase.name === "starting" && phase.step === "در حال روشن کردن دوربین…" && !startedRef.current) { startedRef.current = true; void begin(); }
    if (phase.name !== "starting" && phase.name !== "scanning") startedRef.current = false;
  }, [phase, begin]);

  // 3) capture loop: one frame in flight, never a queue
  useEffect(() => {
    if (phase.name !== "scanning") return;
    const client = clientRef.current, video = videoRef.current;
    if (!client || !video || !cfg) return;
    const grabber = new FrameGrabber(video, { maxSide: Math.min(1280, cfg.limits.max_dimension), quality: cfg.capture.jpeg_quality });
    const period = 1000 / Math.max(1, cfg.capture.send_fps);
    let stopped = false;
    let next = performance.now();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (stopped) return;
      if (client.canSend()) {
        const f = await grabber.grab().catch(() => null);
        if (f && !stopped) client.trySendFrame(f.jpeg, f.width, f.height, Math.round(performance.now()));
      }
      const now = performance.now();
      next += period;
      if (next < now - period) next = now;                       // fell behind: never burst to catch up
      timer = setTimeout(tick, Math.max(4, next - performance.now()));
    };
    timer = setTimeout(tick, 0);
    const stats = setInterval(() => {
      const st = client.stats;
      setLink({ rtt: st.rttP50Ms, sent: st.sent, skipped: st.skippedInFlight + st.skippedBuffered });
    }, 1000);
    return () => { stopped = true; if (timer) clearTimeout(timer); clearInterval(stats); };
  }, [phase.name, cfg]);

  // 4) the page was in the background while scanning
  useEffect(() => {
    const onVis = () => { if (document.visibilityState === "hidden" && phaseRef.current.name === "scanning") setWasHidden(true); };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  const stop = () => {
    clientRef.current?.stop();
    setPhase({ name: "finishing" });
    setTimeout(() => {
      if (!finishedRef.current && phaseRef.current.name === "finishing") {
        releaseAll();
        setPhase({ name: "done", status: "completed", reason: "پاسخی از رایانه نرسید؛ نتیجه را روی داشبورد ببینید.", hasResults: false });
      }
    }, 60_000);
  };

  // ---------------------------------------------------------------------------------------------- screens
  const showVideo = phase.name === "starting" || phase.name === "scanning" || phase.name === "finishing";
  const video = <video ref={videoRef} className="phone-video" playsInline muted autoPlay aria-hidden="true" style={{ opacity: phase.name === "scanning" ? 1 : 0 }} />;

  if (phase.name === "loading") return <Shell><p className="py-10 text-center text-ink-2" role="status">در حال بررسی پیوند…</p></Shell>;
  if (phase.name === "invalid") {
    return (
      <Shell>
        <Notice tone="bad" title={phase.title}>{phase.message}</Notice>
        <PasteLink onLink={acceptPastedLink} />
        <TechLine line={phase.tech} />
      </Shell>
    );
  }
  if (phase.name === "error") {
    return (
      <Shell>
        <Notice tone="bad" title="شروع نشد">{phase.message}</Notice>
        <TechLine line={phase.tech} />
        <Button size="lg" className="btn-phone" onClick={() => { startedRef.current = false; setPhase({ name: "consent" }); }}>برگشت و تلاش دوباره</Button>
      </Shell>
    );
  }
  if (phase.name === "done") {
    const ok = phase.status === "completed";
    return (
      <Shell>
        <Notice tone={ok ? "ok" : "warn"} title={ok ? "اسکن تمام شد" : phase.status === "disconnected" ? "اتصال قطع شد" : "اسکن نیمه‌تمام ماند"}>
          {phase.reason ?? ""} {phase.hasResults ? "نتیجه را روی داشبورد رایانه ببینید." : ""}
        </Notice>
        <p className="text-ink-2">می‌توانید این صفحه را ببندید. تصویری روی گوشی ذخیره نشده است.</p>
      </Shell>
    );
  }
  if (phase.name === "consent" && cfg) {
    return (
      <Shell>
        <div>
          <h1 className="text-2xl">پیش از روشن شدن دوربین</h1>
          <p className="mt-1 text-ink-2">لطفاً بخوانید و اگر موافقید بپذیرید. تا موافقت نکنید، دوربین روشن نمی‌شود.</p>
        </div>
        {cfg.synthetic && <Notice tone="warn" title="حالت نمایشی">در این حالت تصویر دوربین پردازش نمی‌شود؛ سرور داده‌ای ساختگی می‌سازد.</Notice>}
        {!avail.ok && <Notice tone="bad" title="دوربین در این صفحه کار نمی‌کند">{avail.message}</Notice>}
        {!avail.ok && <TechLine line={diag(avail.problem)} />}
        <ul className="m-0 grid gap-2 ps-5">
          <li><b>چه می‌شود:</b> تصویر زندهٔ دوربین جلو، از طریق Wi-Fi محلی، فقط به رایانهٔ اپراتور فرستاده و همان‌جا پردازش می‌شود تا چهره راهنمایی و اندازه‌گیری شود.</li>
          <li><b>چه چیزی ذخیره می‌شود:</b> نقاط چهره، اندازه‌ها، مدل تقریبی و گزارش کیفیت. خودِ تصویرها ذخیره <b>نمی‌شوند</b>، مگر گزینهٔ جداگانهٔ زیر را بزنید.</li>
          <li><b>کجا نمی‌رود:</b> هیچ چیز به اینترنت یا فضای ابری فرستاده نمی‌شود و روی گوشی هم تصویر یا نتیجه‌ای از اسکن ذخیره نمی‌شود.</li>
          <li><b>اختیار شما:</b> هر لحظه می‌توانید «پایان» را بزنید یا صفحه را ببندید؛ اپراتور می‌تواند همهٔ داده‌ها را حذف کند.</li>
          <li>این ابزار برای تشخیص پزشکی یا ارزیابی ظاهر نیست و اندازه‌هایش تقریبی‌اند.</li>
        </ul>
        <div className="grid gap-2">
          <label className="choice"><input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
            <span><b>موافقم</b> که تصویر دوربین برای ساخت مدل و اندازه‌گیری روی رایانهٔ اپراتور پردازش شود. <span className="text-bad">(لازم)</span></span></label>
          <label className="choice"><input type="checkbox" checked={storeFrames} onChange={(e) => setStoreFrames(e.target.checked)} />
            <span>اجازه می‌دهم تصاویر خام اسکن روی رایانه ذخیره شود. <span className="text-ink-2">(اختیاری؛ پیش‌فرض: خیر)</span></span></label>
          <label className="choice"><input type="checkbox" checked={training} onChange={(e) => setTraining(e.target.checked)} />
            <span>اجازه می‌دهم داده‌های این اسکن برای آموزش مدل صادر شود. <span className="text-ink-2">(اختیاری؛ پیش‌فرض: خیر)</span></span></label>
        </div>
        <Button variant="primary" size="lg" className="btn-phone" onClick={accept} busy={busy} disabled={!agree || !avail.ok}>موافقم؛ دوربین را روشن کن</Button>
        <p className="text-sm text-ink-2">نسخهٔ متن رضایت: <Num>{cfg.policy_version}</Num></p>
      </Shell>
    );
  }

  // starting / scanning / finishing: the camera screen
  const stages = guidance?.stages ?? [];
  const doneCount = stages.filter((s) => s.status === "done" || s.status === "skipped").length;
  const hold = guidance?.hold;
  const q = face.quality;
  const stageLabel = !guidance ? "…"
    : guidance.phase === "prepare" ? "آماده‌سازی"
    : guidance.phase === "done" ? "همهٔ مرحله‌ها تمام شد"
    : `مرحلهٔ ${guidance.stage_index + 1} از ${guidance.stage_count}: ${stageName(stages[guidance.stage_index]?.key ?? "")}`;
  return (
    <main className="phone phone-scan relative">
      {showVideo && video}
      {phase.name === "scanning" && <div className="vf-oval" aria-hidden="true" />}
      <div className="phone-top">
        {phase.name === "scanning" ? <Chip tone="live" dot>در حال اسکن</Chip> : <Chip tone="info">{phase.name === "finishing" ? "در حال ساخت نتیجه…" : "آماده‌سازی…"}</Chip>}
        {phase.name === "scanning" && (
          <span className="text-sm text-lens-dim">
            <Num>{link.rtt === null ? "—" : `${Math.round(link.rtt)} ms`}</Num> · ارسال <Num>{link.sent}</Num>
          </span>
        )}
      </div>

      {phase.name === "starting" && (
        <div className="absolute inset-0 grid place-items-center bg-lens p-8 text-center"><p className="text-xl font-bold">{phase.step}</p></div>
      )}
      {phase.name === "finishing" && (
        <div className="absolute inset-0 grid place-items-center bg-lens p-8 text-center"><p className="text-xl font-bold">اسکن تمام شد. در حال ساخت نتیجه روی رایانه…</p></div>
      )}

      {phase.name === "scanning" && (
        <div className="phone-hud grid gap-2">
          {wasHidden && <p className="text-sm text-[#f5d27a]">صفحه مدتی در پس‌زمینه بود؛ اگر اسکن قطع شد، دوباره شروع کنید.</p>}
          <div className="flex items-center gap-3">
            {guidance?.instruction.arrow && <span className="text-lens-line"><Arrow dir={guidance.instruction.arrow} size={48} /></span>}
            <p className="phone-instruction" aria-live="polite">{guidance?.instruction.text ?? "صورت را وسط قاب نگه دارید."}</p>
          </div>
          <p className="phone-hint">{guidance?.hint?.text ?? (notice ?? "")}</p>
          {hold && hold.required > 0 && <Ruler dark value={hold.current / hold.required} label="ثبات در حالت درست" />}
          <div className="flex items-center justify-between text-sm text-lens-dim">
            <span>{stageLabel}</span>
            <span>{face.detected ? (q ? FRAME_STATUS_FA[q.status] ?? "" : "") : "چهره دیده نمی‌شود"}</span>
          </div>
          {stages.length > 0 && <Ruler dark value={doneCount / stages.length} label="پیشرفت اسکن" />}
          <Button variant="solid-danger" size="lg" className="btn-phone mt-1" onClick={stop}>پایان</Button>
        </div>
      )}
    </main>
  );
}
