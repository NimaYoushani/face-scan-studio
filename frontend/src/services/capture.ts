/** Camera access + frame grabbing for the phone page (DOM only; the network side lives in cameraClient.ts). */
import type { CaptureConfig } from "../types/api";

export type CameraProblem = "insecure_context" | "unsupported" | "denied" | "not_found" | "busy" | "constraints" | "unknown";

export class CameraAccessError extends Error {
  readonly problem: CameraProblem;
  constructor(problem: CameraProblem, message: string) {
    super(message);
    this.name = "CameraAccessError";
    this.problem = problem;
  }
}

/**
 * True when the browser may use the camera on this page (HTTPS or localhost, and the API exists).
 * The texts are read ON THE PHONE by someone who has just scanned a QR, so they say what is wrong with THIS page and
 * what to do on the phone. A new QR does not change any of these situations, so none of them asks for one.
 */
export function cameraAvailability(): { ok: true } | { ok: false; problem: CameraProblem; message: string } {
  if (typeof window !== "undefined" && window.isSecureContext === false) {
    if (window.location.protocol !== "https:") {
      return {
        ok: false, problem: "insecure_context",
        message: "این صفحه با http باز شده، نه https؛ مرورگر در این حالت دوربین را نمی‌دهد. همان پیوند را با https:// باز کنید (نشانی QR داشبورد با https شروع می‌شود).",
      };
    }
    return {
      ok: false, problem: "insecure_context",
      message: "مرورگر این صفحه را «امن» نمی‌داند و دوربین را نمی‌دهد؛ معمولاً چون گوشی به گواهی HTTPS رایانه اعتماد ندارد. فایل certificates/facescan-ca.crt را روی گوشی نصب و معتمد کنید (README ← «نصب گواهی ریشه روی گوشی»؛ در iPhone بعد از نصب باید در Settings ← General ← About ← Certificate Trust Settings هم روشنش کنید) و این صفحه را دوباره باز کنید. QR تازه لازم نیست.",
    };
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    return {
      ok: false, problem: "unsupported",
      message: "دوربین در این مرورگر یا این حالت در دسترس نیست. اگر پیوند را از داخل پیام‌رسان (تلگرام، اینستاگرام و…) باز کرده‌اید، آن را در Chrome یا Safari باز کنید. در iPhone معمولاً لازم است گواهی facescan-ca.crt نصب شده و در Certificate Trust Settings روشن باشد (README ← «نصب گواهی ریشه روی گوشی»).",
    };
  }
  return { ok: true };
}

export function parseResolution(s: string): { width: number; height: number } {
  const m = /^(\d{2,5})x(\d{2,5})$/.exec(s);
  return m ? { width: Number(m[1]), height: Number(m[2]) } : { width: 1280, height: 720 };
}

/** Front camera, no audio. The requested size is only a hint: the REAL settings are read back from the track. */
export async function openFrontCamera(capture: CaptureConfig): Promise<MediaStream> {
  const avail = cameraAvailability();
  if (!avail.ok) throw new CameraAccessError(avail.problem, avail.message);
  const { width, height } = parseResolution(capture.requested_resolution);
  const long = Math.max(width, height), short = Math.min(width, height);
  const attempts: MediaStreamConstraints[] = [
    { audio: false, video: { facingMode: "user", width: { ideal: long }, height: { ideal: short }, frameRate: { ideal: capture.requested_fps } } },
    { audio: false, video: { facingMode: "user" } },
    { audio: false, video: true },
  ];
  let last: unknown = null;
  for (const constraints of attempts) {
    try {
      return await navigator.mediaDevices.getUserMedia(constraints);
    } catch (e) {
      last = e;
      const name = (e as DOMException)?.name;
      if (name === "NotAllowedError" || name === "SecurityError" || name === "NotFoundError" || name === "NotReadableError") break;
    }
  }
  throw explainCameraError(last);
}

export function explainCameraError(e: unknown): CameraAccessError {
  const name = (e as DOMException | undefined)?.name;
  switch (name) {
    case "NotAllowedError":
    case "SecurityError":
      return new CameraAccessError("denied", "اجازهٔ دوربین داده نشد. در تنظیمات مرورگر، دسترسی دوربین را برای این سایت مجاز کنید و دوباره امتحان کنید. اگر مجاز است و باز هم رد می‌شود، معمولاً گوشی به گواهی HTTPS رایانه اعتماد ندارد (README ← «نصب گواهی ریشه روی گوشی»).");
    case "NotFoundError":
    case "DevicesNotFoundError":
      return new CameraAccessError("not_found", "دوربینی روی این دستگاه پیدا نشد.");
    case "NotReadableError":
    case "TrackStartError":
      return new CameraAccessError("busy", "دوربین در اختیار برنامهٔ دیگری است. آن را ببندید و دوباره امتحان کنید.");
    case "OverconstrainedError":
    case "ConstraintNotSatisfiedError":
      return new CameraAccessError("constraints", "دوربین تنظیمات درخواستی را پشتیبانی نمی‌کند.");
    default:
      return new CameraAccessError("unknown", "روشن کردن دوربین ناموفق بود.");
  }
}

export interface TrackSettings { width: number | null; height: number | null; frame_rate: number | null; facing_mode: string | null }

export function readTrackSettings(stream: MediaStream): TrackSettings {
  const s = stream.getVideoTracks()[0]?.getSettings?.() ?? {};
  return {
    width: typeof s.width === "number" ? s.width : null,
    height: typeof s.height === "number" ? s.height : null,
    frame_rate: typeof s.frameRate === "number" ? Math.round(s.frameRate * 10) / 10 : null,
    facing_mode: typeof s.facingMode === "string" ? s.facingMode : null,
  };
}

/**
 * Draws the current video frame to a canvas (NEVER mirrored) and encodes it as JPEG. One grab at a time: a call while
 * another one is running returns null. A frame is skipped when the video has not advanced since the last grab.
 */
export class FrameGrabber {
  private readonly canvas = document.createElement("canvas");
  private readonly ctx = this.canvas.getContext("2d", { alpha: false });
  private busy = false;
  private lastVideoTime = -1;

  constructor(private readonly video: HTMLVideoElement, private readonly opts: { maxSide: number; quality: number }) {}

  async grab(): Promise<{ jpeg: Uint8Array; width: number; height: number } | null> {
    const v = this.video;
    if (this.busy || !this.ctx || v.readyState < 2 || v.videoWidth === 0 || v.videoHeight === 0) return null;
    if (v.currentTime === this.lastVideoTime) return null;
    this.lastVideoTime = v.currentTime;
    this.busy = true;
    try {
      const scale = Math.min(1, this.opts.maxSide / Math.max(v.videoWidth, v.videoHeight));
      const w = Math.max(2, Math.round(v.videoWidth * scale)), h = Math.max(2, Math.round(v.videoHeight * scale));
      if (this.canvas.width !== w) this.canvas.width = w;
      if (this.canvas.height !== h) this.canvas.height = h;
      this.ctx.drawImage(v, 0, 0, w, h);
      const blob = await new Promise<Blob | null>((resolve) => this.canvas.toBlob(resolve, "image/jpeg", this.opts.quality));
      if (!blob) return null;
      return { jpeg: new Uint8Array(await blob.arrayBuffer()), width: w, height: h };
    } finally {
      this.busy = false;
    }
  }
}

/** Keeps the phone screen on while scanning (best effort; ignored where unsupported). */
export async function keepScreenAwake(): Promise<{ release: () => void }> {
  try {
    const nav = navigator as Navigator & { wakeLock?: { request(type: "screen"): Promise<{ release(): Promise<void> }> } };
    const lock = await nav.wakeLock?.request("screen");
    return { release: () => { void lock?.release().catch(() => undefined); } };
  } catch {
    return { release: () => undefined };
  }
}
