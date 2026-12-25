import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { DashboardSocket, type DashboardCommand, type DashboardConnection } from "../services/dashboardSocket";
import { isActive } from "../types/api";
import type { DashboardMessage, FrameMessage, Guidance, LiveMetrics, ScanRecord } from "../types/api";

/** Re-renders every `ms` milliseconds and returns the current time (countdowns). */
export function useNow(ms = 1000, enabled = true): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!enabled) return;
    setNow(Date.now());
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms, enabled]);
  return now;
}

export interface AsyncState<T> { data: T | undefined; error: Error | null; loading: boolean; reload: () => void }

/** Runs `fn` on mount and whenever `deps` change; stale answers are ignored. */
export function useAsync<T>(fn: () => Promise<T>, deps: readonly unknown[]): AsyncState<T> {
  const [state, setState] = useState<{ data: T | undefined; error: Error | null; loading: boolean }>({ data: undefined, error: null, loading: true });
  const [tick, setTick] = useState(0);
  const seq = useRef(0);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  useEffect(() => {
    const mine = ++seq.current;
    setState((s) => ({ ...s, loading: true, error: null }));
    fnRef.current().then(
      (data) => { if (seq.current === mine) setState({ data, error: null, loading: false }); },
      (error: Error) => { if (seq.current === mine) setState({ data: undefined, error, loading: false }); },
    );
    return () => { seq.current++; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { ...state, reload };
}

export interface OverlayState { frameId: number; points: number[]; scale: number }

export interface LiveState {
  connection: DashboardConnection;
  guidance: Guidance | null;
  metrics: LiveMetrics | null;
  frame: FrameMessage | null;
  overlay: OverlayState | null;
  previewUrl: string | null;
  previewFrameId: number | null;
  previewSize: { w: number; h: number } | null;
  previewEnabled: boolean;
  lastError: string | null;
}

const EMPTY_LIVE: LiveState = {
  connection: "connecting", guidance: null, metrics: null, frame: null, overlay: null, previewUrl: null, previewFrameId: null,
  previewSize: null, previewEnabled: true, lastError: null,
};

/**
 * Subscribes to /ws/dashboard/{session} while the scan is active and keeps the live view state.
 * `onScan` receives every scan snapshot / update the server pushes (status changes, camera connect, consent, results).
 */
export function useDashboardFeed(scan: ScanRecord | null, onScan: (s: ScanRecord) => void): { live: LiveState; send: (c: DashboardCommand) => boolean } {
  const [live, setLive] = useState<LiveState>(EMPTY_LIVE);
  const socketRef = useRef<DashboardSocket | null>(null);
  const statusRef = useRef(scan?.status);
  statusRef.current = scan?.status;
  const onScanRef = useRef(onScan);
  onScanRef.current = onScan;

  const sessionId = scan?.session_id;
  const active = scan ? isActive(scan.status) : false;

  useEffect(() => {
    if (!sessionId || !active) return;
    setLive((l) => ({ ...EMPTY_LIVE, previewEnabled: l.previewEnabled }));
    const handle = (m: DashboardMessage) => {
      switch (m.type) {
        case "snapshot":
          onScanRef.current(m.scan);
          setLive((l) => ({ ...l, guidance: m.live?.guidance ?? m.scan.live?.guidance ?? l.guidance, metrics: m.live?.metrics ?? l.metrics, previewEnabled: m.preview_enabled }));
          break;
        case "scan_update":
          onScanRef.current(m.scan);
          if (m.scan.live?.guidance) { const g = m.scan.live.guidance; setLive((l) => ({ ...l, guidance: g })); }
          break;
        case "guidance": setLive((l) => ({ ...l, guidance: m.guidance })); break;
        case "metrics": setLive((l) => ({ ...l, metrics: m.metrics })); break;
        case "frame":
          setLive((l) => ({
            ...l, frame: m,
            overlay: m.overlay ? { frameId: m.frame_id, points: m.overlay.points, scale: m.overlay.scale } : null,
          }));
          break;
        case "error": setLive((l) => ({ ...l, lastError: m.message })); break;
        default: break;
      }
    };
    const sock = new DashboardSocket({
      sessionId,
      onMessage: handle,
      onPreview: (jpeg, frameId, size) => {
        const url = URL.createObjectURL(new Blob([jpeg as BlobPart], { type: "image/jpeg" }));
        setLive((l) => { if (l.previewUrl) URL.revokeObjectURL(l.previewUrl); return { ...l, previewUrl: url, previewFrameId: frameId, previewSize: size }; });
      },
      onConnection: (connection) => setLive((l) => ({ ...l, connection })),
      shouldReconnect: () => { const s = statusRef.current; return s !== undefined && isActive(s); },
    });
    socketRef.current = sock;
    sock.open();
    return () => {
      sock.close();
      socketRef.current = null;
      setLive((l) => { if (l.previewUrl) URL.revokeObjectURL(l.previewUrl); return { ...l, previewUrl: null }; });
    };
  }, [sessionId, active]);

  const send = useCallback((c: DashboardCommand) => socketRef.current?.send(c) ?? false, []);
  return useMemo(() => ({ live, send }), [live, send]);
}
