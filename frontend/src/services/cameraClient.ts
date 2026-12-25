/**
 * The phone's camera stream (spec §26). Framework-free, so it can be unit-tested with a fake socket.
 *
 * Flow:  open socket -> hello{token} -> hello_ack -> start_scan -> scan_started -> frames (binary envelope, one in
 * flight) -> ack per frame; frame_result carries guidance; scan_finished ends the session.
 *
 * Back-pressure (spec §26.4, §35.1): at most `maxInFlight` unacknowledged frames; additionally nothing is sent while the
 * socket's own send buffer still holds more than `maxBuffered` bytes. The camera never builds a queue - when the link is
 * slow, frames are simply skipped (and counted).
 */
import type { CameraServerMessage, CaptureConfig, Guidance } from "../types/api";
import { encodeFrame } from "./envelope";

export interface SocketLike {
  binaryType: string;
  readyState: number;
  bufferedAmount: number;
  send(data: string | ArrayBufferLike | ArrayBufferView): void;
  close(code?: number, reason?: string): void;
  onopen: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  onclose: ((ev: { code: number; reason: string; wasClean: boolean }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
}
export type SocketFactory = (url: string) => SocketLike;

export const WS_OPEN = 1;

export class CameraError extends Error {
  readonly code: string;
  readonly closeCode?: number;
  constructor(code: string, message: string, closeCode?: number) {
    super(message);
    this.name = "CameraError";
    this.code = code;
    this.closeCode = closeCode;
  }
}

export interface CameraClientOptions {
  url: string;
  token: string;
  protocol: number;
  socketFactory?: SocketFactory;
  now?: () => number;
  helloTimeoutMs?: number;
  startTimeoutMs?: number;
  ackTimeoutMs?: number;
  maxInFlight?: number;
  maxBufferedBytes?: number;
}

export interface CameraStats {
  sent: number;
  acked: number;
  skippedInFlight: number;
  skippedBuffered: number;
  ackTimeouts: number;
  replacedOlder: number;
  bytesSent: number;
  lastRttMs: number | null;
  rttP50Ms: number | null;
  inFlight: number;
}

export interface CameraHandlers {
  onFrameResult?: (msg: Extract<CameraServerMessage, { type: "frame_result" }>) => void;
  onGuidance?: (g: Guidance) => void;
  onError?: (msg: Extract<CameraServerMessage, { type: "error" }>) => void;
  onFinished?: (msg: Extract<CameraServerMessage, { type: "scan_finished" }>) => void;
  onClose?: (info: { code: number; reason: string; wasClean: boolean }) => void;
}

type Waiter = { types: string[]; resolve: (m: CameraServerMessage) => void; reject: (e: Error) => void; timer: ReturnType<typeof setTimeout> };

/** Human-readable reasons for the WebSocket close codes the server uses (docs/API_CONTRACT.md). */
export const CLOSE_REASON_FA: Record<number, string> = {
  4400: "درخواست نامعتبر بود.",
  4401: "کد اتصال معتبر نیست.",
  4403: "اتصال از مبدأ نامعتبر رد شد.",
  4404: "این اسکن پیدا نشد.",
  4408: "پیام اولیه به‌موقع نرسید.",
  4409: "یک گوشی دیگر از قبل به این اسکن وصل است.",
  4410: "این اسکن دیگر فعال نیست یا کد اتصال منقضی شده است.",
  4413: "پیام بیش از حد بزرگ بود.",
  4429: "تعداد درخواست‌ها بیش از حد مجاز بود.",
  1011: "خطای داخلی سرور.",
};

export class CameraClient {
  private readonly opts: Required<Pick<CameraClientOptions, "helloTimeoutMs" | "startTimeoutMs" | "ackTimeoutMs" | "maxInFlight" | "maxBufferedBytes">> & CameraClientOptions;
  private ws: SocketLike | null = null;
  private waiters: Waiter[] = [];
  private seq = 0;
  private readonly inflight = new Map<number, number>();
  private readonly rtts: number[] = [];
  private closed = false;
  private readonly now: () => number;
  handlers: CameraHandlers = {};
  readonly stats: CameraStats = {
    sent: 0, acked: 0, skippedInFlight: 0, skippedBuffered: 0, ackTimeouts: 0, replacedOlder: 0, bytesSent: 0,
    lastRttMs: null, rttP50Ms: null, inFlight: 0,
  };

  constructor(opts: CameraClientOptions) {
    this.opts = { helloTimeoutMs: 10_000, startTimeoutMs: 30_000, ackTimeoutMs: 4_000, maxInFlight: 1, maxBufferedBytes: 512 * 1024, ...opts };
    this.now = opts.now ?? (() => performance.now());
  }

  get isOpen(): boolean { return !!this.ws && this.ws.readyState === WS_OPEN && !this.closed; }

  // ------------------------------------------------------------------------------------------------ connect
  connect(): Promise<Extract<CameraServerMessage, { type: "hello_ack" }>> {
    return new Promise((resolve, reject) => {
      let ws: SocketLike;
      try {
        ws = (this.opts.socketFactory ?? defaultFactory)(this.opts.url);
      } catch (e) {
        reject(new CameraError("socket_failed", "ساخت اتصال WebSocket ممکن نشد."));
        return;
      }
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      ws.onopen = () => {
        this.sendJson({ type: "hello", protocol: this.opts.protocol, token: this.opts.token });
        this.expect(["hello_ack"], this.opts.helloTimeoutMs, "hello_timeout").then(
          (m) => resolve(m as Extract<CameraServerMessage, { type: "hello_ack" }>), reject);
      };
      ws.onmessage = (ev) => this.onMessage(ev.data);
      ws.onerror = () => { /* the close event follows with the details */ };
      ws.onclose = (ev) => this.onClose(ev, reject);
    });
  }

  startScan(msg: {
    scan_id: string; requested_resolution: string; requested_fps: number; jpeg_quality: number;
    actual: { width: number | null; height: number | null; frame_rate: number | null; facing_mode: string | null };
  }): Promise<Extract<CameraServerMessage, { type: "scan_started" }>> {
    this.sendJson({ type: "start_scan", device: "mobile-camera-client", encoding: "jpeg", ...msg });
    return this.expect(["scan_started"], this.opts.startTimeoutMs, "start_timeout") as Promise<Extract<CameraServerMessage, { type: "scan_started" }>>;
  }

  stop(): void { this.sendJson({ type: "stop_scan" }); }
  ping(): void { this.sendJson({ type: "ping", t: Math.round(this.now()) }); }

  close(code = 1000): void {
    this.closed = true;
    this.clearWaiters(new CameraError("closed", "اتصال بسته شد."));
    try { this.ws?.close(code); } catch { /* already closed */ }
  }

  // ------------------------------------------------------------------------------------------------ frames
  /** True when a frame could be sent right now (nothing unacknowledged, socket not backed up). Lets the caller skip the
   *  expensive grab + JPEG encode while the link is busy. */
  canSend(): boolean {
    const ws = this.ws;
    if (!ws || ws.readyState !== WS_OPEN || this.closed) return false;
    this.purgeTimedOut();
    return this.inflight.size < this.opts.maxInFlight && ws.bufferedAmount <= this.opts.maxBufferedBytes;
  }

  private purgeTimedOut(): void {
    const t = this.now();
    for (const [s, sentAt] of this.inflight) {                    // an ack that never came must not freeze the stream
      if (t - sentAt > this.opts.ackTimeoutMs) { this.inflight.delete(s); this.stats.ackTimeouts++; }
    }
    this.stats.inFlight = this.inflight.size;
  }

  /** Sends one frame unless a frame is still unacknowledged or the socket is backed up. Never queues. */
  trySendFrame(jpeg: Uint8Array, width: number, height: number, tMs: number | null): "sent" | "in_flight" | "buffered" | "closed" {
    const ws = this.ws;
    if (!ws || ws.readyState !== WS_OPEN || this.closed) return "closed";
    this.purgeTimedOut();
    const t = this.now();
    if (this.inflight.size >= this.opts.maxInFlight) { this.stats.skippedInFlight++; return "in_flight"; }
    if (ws.bufferedAmount > this.opts.maxBufferedBytes) { this.stats.skippedBuffered++; return "buffered"; }
    const seq = this.seq++;
    const data = encodeFrame(jpeg, { seq, t_ms: tMs, w: width, h: height });
    ws.send(data);
    this.inflight.set(seq, t);
    this.stats.sent++;
    this.stats.bytesSent += data.length;
    this.stats.inFlight = this.inflight.size;
    return "sent";
  }

  // ------------------------------------------------------------------------------------------------ internals
  private sendJson(obj: unknown): void {
    if (this.ws && this.ws.readyState === WS_OPEN) this.ws.send(JSON.stringify(obj));
  }

  private expect(types: string[], timeoutMs: number, timeoutCode: string): Promise<CameraServerMessage> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.waiters = this.waiters.filter((w) => w.timer !== timer);
        reject(new CameraError(timeoutCode, "پاسخی از سرور نرسید."));
      }, timeoutMs);
      this.waiters.push({ types, resolve, reject, timer });
    });
  }

  private clearWaiters(err: Error): void {
    const w = this.waiters;
    this.waiters = [];
    for (const x of w) { clearTimeout(x.timer); x.reject(err); }
  }

  private onMessage(data: unknown): void {
    if (typeof data !== "string") return;                         // the server never sends binary to the phone
    let msg: CameraServerMessage;
    try { msg = JSON.parse(data) as CameraServerMessage; } catch { return; }
    if (!msg || typeof msg.type !== "string") return;

    if (msg.type === "error" && this.waiters.length) {
      const w = this.waiters.shift() as Waiter;
      clearTimeout(w.timer);
      w.reject(new CameraError(msg.code, msg.message));
      return;
    }
    const idx = this.waiters.findIndex((w) => w.types.includes(msg.type));
    if (idx >= 0) {
      const [w] = this.waiters.splice(idx, 1) as [Waiter];
      clearTimeout(w.timer);
      w.resolve(msg);
    }
    switch (msg.type) {
      case "ack": {
        const sentAt = this.inflight.get(msg.seq);
        if (sentAt !== undefined) {
          this.inflight.delete(msg.seq);
          const rtt = this.now() - sentAt;
          this.stats.lastRttMs = rtt;
          this.rtts.push(rtt);
          if (this.rtts.length > 40) this.rtts.shift();
          const sorted = [...this.rtts].sort((a, b) => a - b);
          this.stats.rttP50Ms = sorted[Math.floor(sorted.length / 2)] ?? null;
        }
        this.stats.acked++;
        if (msg.replaced_older) this.stats.replacedOlder++;
        this.stats.inFlight = this.inflight.size;
        break;
      }
      case "frame_result":
        this.handlers.onFrameResult?.(msg);
        this.handlers.onGuidance?.(msg.guidance);
        break;
      case "error":
        this.handlers.onError?.(msg);
        break;
      case "scan_finished":
        this.handlers.onFinished?.(msg);
        break;
      default:
        break;
    }
  }

  private onClose(ev: { code: number; reason: string; wasClean: boolean }, rejectConnect: (e: Error) => void): void {
    this.closed = true;
    const reason = CLOSE_REASON_FA[ev.code] ?? "اتصال با رایانه قطع شد.";
    this.clearWaiters(new CameraError("closed", reason, ev.code));
    rejectConnect(new CameraError("closed", reason, ev.code));    // no-op when connect() already resolved
    this.handlers.onClose?.(ev);
  }
}

function defaultFactory(url: string): SocketLike {
  return new WebSocket(url) as unknown as SocketLike;
}

/** ws:// or wss:// URL on the page's own origin (the pairing page is always opened from the PC's address). */
export function wsUrl(path: string, loc: Pick<Location, "protocol" | "host"> = window.location): string {
  return `${loc.protocol === "https:" ? "wss:" : "ws:"}//${loc.host}${path}`;
}

export type { CaptureConfig };
