/** Typed REST client. Same origin as the page, so the operator's HttpOnly session cookie is sent automatically. */
import type {
  CalibrationDoc, CameraConfigResponse, Consent, ExportInfo, MeasurementsDoc, ModelDescription, Pairing, QualityDoc,
  ScanRecord, ServerInfo,
} from "../types/api";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail?: string;
  constructor(status: number, code: string, message: string, detail?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

const unauthorizedListeners = new Set<() => void>();
/** The app shows the sign-in screen when any operator call answers 401. Returns an unsubscribe function. */
export function onUnauthorized(fn: () => void): () => void {
  unauthorizedListeners.add(fn);
  return () => { unauthorizedListeners.delete(fn); };
}

interface RequestOptions {
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** false for the phone's token-authenticated calls: a 401 there must not open the operator sign-in screen. */
  operator?: boolean;
}

export async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...(opts.headers ?? {}) };
  let body: string | undefined;
  if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  let res: Response;
  try {
    res = await fetch(path, { method, headers, body, credentials: "same-origin", cache: "no-store", signal: opts.signal });
  } catch (e) {
    if (opts.signal?.aborted) throw e;
    throw new ApiError(0, "network_error", "ارتباط با سرور برقرار نشد. سرور روشن است و دستگاه شما در همان شبکه است؟");
  }
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try { data = JSON.parse(text); } catch { /* not JSON (e.g. a proxy error page) */ }
  }
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; detail?: string } } | null)?.error;
    if (res.status === 401 && opts.operator !== false) unauthorizedListeners.forEach((f) => f());
    throw new ApiError(res.status, err?.code ?? "http_error", err?.message ?? `خطای سرور (${res.status})`, err?.detail);
  }
  return data as T;
}

const enc = encodeURIComponent;

// ------------------------------------------------------------------------------------------------ operator
export const api = {
  health: () => request<{ status: string; provider: { name: string; ready: boolean; synthetic: boolean } }>("GET", "/api/health", { operator: false }),
  info: () => request<ServerInfo>("GET", "/api/info"),
  session: () => request<{ authenticated: boolean }>("GET", "/api/auth/session", { operator: false }),
  login: (key: string) => request<{ ok: true }>("POST", "/api/auth/login", { body: { key }, operator: false }),
  logout: () => request<{ ok: true }>("POST", "/api/auth/logout", { operator: false }),

  listScans: (p: { limit?: number; offset?: number; status?: string } = {}) => {
    const q = new URLSearchParams();
    if (p.limit) q.set("limit", String(p.limit));
    if (p.offset) q.set("offset", String(p.offset));
    if (p.status) q.set("status", p.status);
    const qs = q.toString();
    return request<{ items: ScanRecord[]; total: number; limit: number; offset: number }>("GET", `/api/scans${qs ? `?${qs}` : ""}`);
  },
  createScan: (body: { calibration?: string; demo?: boolean }) =>
    request<{ scan: ScanRecord; pairing: Pairing | null }>("POST", "/api/scans", { body }),
  getScan: (id: string) => request<{ scan: ScanRecord }>("GET", `/api/scans/${enc(id)}`),
  rotatePairing: (id: string) => request<{ scan: ScanRecord; pairing: Pairing | null }>("POST", `/api/scans/${enc(id)}/pairing`),
  stopScan: (id: string) => request<{ scan: ScanRecord }>("POST", `/api/scans/${enc(id)}/stop`),
  cancelScan: (id: string) => request<{ scan: ScanRecord }>("POST", `/api/scans/${enc(id)}/cancel`),
  deleteScan: (id: string) =>
    request<{ deleted: true; scan_id: string; files_removed: number; exports_removed: number; database_rows_removed: boolean }>("DELETE", `/api/scans/${enc(id)}`),

  measurements: (id: string) => request<MeasurementsDoc>("GET", `/api/scans/${enc(id)}/measurements`),
  quality: (id: string) => request<QualityDoc>("GET", `/api/scans/${enc(id)}/quality`),
  calibration: (id: string) => request<CalibrationDoc>("GET", `/api/scans/${enc(id)}/calibration`),
  model: (id: string) => request<ModelDescription>("GET", `/api/scans/${enc(id)}/model`),
  consentLog: (id: string) =>
    request<{ scan_id: string; consent: Consent | null; log: { item: string; granted: boolean; granted_at: string; policy_version: string; source: string }[] }>("GET", `/api/scans/${enc(id)}/consent`),

  createExport: (id: string, body: { include_frames?: boolean; include_training?: boolean } = {}) =>
    request<{ export: ExportInfo }>("POST", `/api/scans/${enc(id)}/export`, { body }),
  listExports: (id: string) => request<{ items: ExportInfo[] }>("GET", `/api/scans/${enc(id)}/exports`),

  // --- URLs used directly by <img>, <a download> and fetch of binary data --------------------------------------------
  urls: {
    qr: (id: string, nonce: string | number) => `/api/scans/${enc(id)}/qr.png?n=${enc(String(nonce))}`,
    preview: (id: string, name: string) => `/api/scans/${enc(id)}/preview/${enc(name)}`,
    glb: (id: string) => `/api/scans/${enc(id)}/model.glb`,
    ply: (id: string) => `/api/scans/${enc(id)}/geometry.ply`,
    exportZip: (exportId: string) => `/api/exports/${enc(exportId)}`,
  },
};

// ------------------------------------------------------------------------------------------------ phone (pairing token)
const bearer = (token: string) => ({ Authorization: `Bearer ${token}` });

export const phoneApi = {
  config: (sessionId: string, token: string) =>
    request<CameraConfigResponse>("GET", `/api/camera/${enc(sessionId)}/config`, { headers: bearer(token), operator: false }),
  consent: (sessionId: string, token: string, flags: { processing: boolean; store_frames: boolean; training_export: boolean; policy_version: string }) =>
    request<{ consent: Consent }>("POST", `/api/camera/${enc(sessionId)}/consent`, { headers: bearer(token), body: flags, operator: false }),
};
