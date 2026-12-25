/**
 * Live feed for the operator's dashboard: `/ws/dashboard/{session_id}`.
 *
 * Text messages are JSON (snapshot, scan_update, guidance, frame, metrics, error, pong); binary messages are preview
 * JPEGs in the same envelope as camera frames (seq = frame_id). The server coalesces ("latest wins") for slow
 * browsers, so this class simply renders whatever arrives. It reconnects with a short back-off while the scan is live.
 */
import type { DashboardMessage } from "../types/api";
import { decodeFrame } from "./envelope";
import { type SocketFactory, type SocketLike, wsUrl } from "./cameraClient";

export type DashboardConnection = "connecting" | "open" | "reconnecting" | "closed";
export type DashboardCommand = "stop_scan" | "cancel_scan" | "skip_stage" | "restart_stage" | "ping";

export interface DashboardSocketOptions {
  sessionId: string;
  onMessage: (msg: DashboardMessage) => void;
  onPreview?: (jpeg: Uint8Array, frameId: number, size: { w: number; h: number }) => void;
  onConnection?: (state: DashboardConnection, closeCode?: number) => void;
  /** return false once the scan is over: no further reconnects */
  shouldReconnect?: () => boolean;
  socketFactory?: SocketFactory;
  url?: string;
}

const NO_RECONNECT_CODES = new Set([4401, 4403, 4404, 1008]);

export class DashboardSocket {
  private ws: SocketLike | null = null;
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;

  constructor(private readonly o: DashboardSocketOptions) {}

  open(): void {
    this.stopped = false;
    this.connect();
  }

  private connect(): void {
    const url = this.o.url ?? wsUrl(`/ws/dashboard/${encodeURIComponent(this.o.sessionId)}`);
    this.o.onConnection?.(this.attempt === 0 ? "connecting" : "reconnecting");
    let ws: SocketLike;
    try {
      ws = (this.o.socketFactory ?? ((u: string) => new WebSocket(u) as unknown as SocketLike))(url);
    } catch {
      this.scheduleReconnect();
      return;
    }
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => { this.attempt = 0; this.o.onConnection?.("open"); };
    ws.onmessage = (ev) => this.onData(ev.data);
    ws.onerror = () => { /* close follows */ };
    ws.onclose = (ev) => {
      if (this.ws === ws) this.ws = null;
      if (this.stopped) { this.o.onConnection?.("closed", ev.code); return; }
      if (NO_RECONNECT_CODES.has(ev.code) || this.o.shouldReconnect?.() === false) { this.o.onConnection?.("closed", ev.code); return; }
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    if (this.stopped) return;
    const delay = Math.min(4000, 400 * 2 ** this.attempt);
    this.attempt++;
    this.o.onConnection?.("reconnecting");
    this.timer = setTimeout(() => { this.timer = null; if (!this.stopped) this.connect(); }, delay);
  }

  private onData(data: unknown): void {
    if (typeof data === "string") {
      try { this.o.onMessage(JSON.parse(data) as DashboardMessage); } catch { /* ignore a malformed message */ }
      return;
    }
    if (data instanceof ArrayBuffer && this.o.onPreview) {
      try {
        const { header, jpeg } = decodeFrame(data);
        this.o.onPreview(jpeg, header.seq, { w: header.w, h: header.h });
      } catch { /* ignore a malformed preview */ }
    }
  }

  send(type: DashboardCommand): boolean {
    if (!this.ws || this.ws.readyState !== 1) return false;
    this.ws.send(JSON.stringify({ type }));
    return true;
  }

  close(): void {
    this.stopped = true;
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
    try { this.ws?.close(1000); } catch { /* already closed */ }
    this.ws = null;
  }
}
