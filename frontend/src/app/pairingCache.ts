import type { Pairing } from "../types/api";

/**
 * The pairing link (with its secret token) is only known right after it is created. It is kept in memory - never in
 * storage - so the dashboard can show the QR while the operator stays on the page; a reload asks for a fresh link.
 */
const cache = new Map<string, Pairing>();
export const pairingCache = {
  get: (scanId: string): Pairing | null => cache.get(scanId) ?? null,
  set: (scanId: string, p: Pairing | null): void => { if (p) cache.set(scanId, p); else cache.delete(scanId); },
  clear: (scanId: string): void => { cache.delete(scanId); },
};
