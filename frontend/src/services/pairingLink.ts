/**
 * The phone's pairing link: `https://<pc>:8000/mobile#s=<session id>&t=<token>`.
 *
 * The secret sits in the URL FRAGMENT, so the browser never sends it to the server and it is not in access logs or
 * Referer headers. The phone page reads it once and removes it from the address bar. A reload (pull-to-refresh, the
 * browser restoring a tab, coming back from the camera or certificate settings) would then lose it and the page would
 * claim "the link is incomplete" - so the pair {session id, token} is ALSO kept in this tab's sessionStorage.
 * That copy is per tab, never leaves the phone, disappears when the tab is closed, is ignored after 30 minutes and is
 * erased as soon as the server says the link is dead or the scan is over. (The token is single-use and expires in 15 min.)
 *
 * Plain functions over a tiny storage interface: testable in Node, no DOM needed.
 */
export interface PairingParams { sessionId: string; token: string }

export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

const SESSION_RE = /^[0-9a-fA-F-]{36}$/;
const TOKEN_RE = /^[A-Za-z0-9_-]{16,200}$/;
export const STORAGE_KEY = "facescan.pairing.v1";
export const STORED_MAX_AGE_MS = 30 * 60_000;

export type LinkProblem = "no_fragment" | "missing_part" | "bad_session_id" | "bad_token_format";
export type Parsed = { ok: true; params: PairingParams } | { ok: false; problem: LinkProblem };
export type LinkSource = "fragment" | "saved" | "pasted" | "none";

/** Parses `s=<id>&t=<token>`, with or without the leading `#`. */
export function parseFragment(fragment: string): Parsed {
  const body = fragment.replace(/^#/, "");
  if (body === "") return { ok: false, problem: "no_fragment" };
  const q = new URLSearchParams(body);
  const s = q.get("s"), t = q.get("t");
  if (!s || !t) return { ok: false, problem: "missing_part" };
  if (!SESSION_RE.test(s)) return { ok: false, problem: "bad_session_id" };
  if (!TOKEN_RE.test(t)) return { ok: false, problem: "bad_token_format" };
  return { ok: true, params: { sessionId: s.toLowerCase(), token: t } };
}

/**
 * Accepts what a person pastes: the whole link, or only the part from `#` on. A link that a messenger wrapped onto several
 * lines, or that picked up invisible direction marks (common in Persian text), is put back together first.
 */
export function parsePastedLink(text: string): Parsed {
  const cleaned = text
    .replace(/[\s​-‏‪-‮⁦-⁩﻿]+/g, "")
    .replace(/&amp;/gi, "&")
    .replace(/^[<"'«]+|[>"'»]+$/g, "");
  const i = cleaned.indexOf("#");
  if (i >= 0) return parseFragment(cleaned.slice(i + 1));
  return cleaned.includes("=") ? parseFragment(cleaned) : { ok: false, problem: "no_fragment" };
}

// ------------------------------------------------------------------------------------------------ tab storage
interface Stored { v: 1; s: string; t: string; at: number }

export function saveParams(store: KeyValueStore | null, p: PairingParams, now: number = Date.now()): void {
  try {
    const d: Stored = { v: 1, s: p.sessionId, t: p.token, at: now };
    store?.setItem(STORAGE_KEY, JSON.stringify(d));
  } catch { /* storage disabled (private mode, quota): the link then lives in memory only, as before */ }
}

export function forgetParams(store: KeyValueStore | null): void {
  try { store?.removeItem(STORAGE_KEY); } catch { /* nothing to do */ }
}

export function loadParams(store: KeyValueStore | null, now: number = Date.now()): PairingParams | null {
  try {
    const raw = store?.getItem(STORAGE_KEY);
    if (!raw) return null;
    const d = JSON.parse(raw) as Partial<Stored> | null;
    const sane = !!d && d.v === 1 && typeof d.s === "string" && typeof d.t === "string" && typeof d.at === "number"
      && SESSION_RE.test(d.s) && TOKEN_RE.test(d.t) && d.at <= now + 60_000 && now - d.at <= STORED_MAX_AGE_MS;
    if (!sane || !d) { forgetParams(store); return null; }
    return { sessionId: d.s!.toLowerCase(), token: d.t! };
  } catch {
    forgetParams(store);
    return null;
  }
}

export interface PairingRead {
  params: PairingParams | null;
  source: LinkSource;
  /** why there is no usable link (only when `params` is null) */
  problem: LinkProblem | null;
  /** whether the address had a `#…` part at all - for the diagnostics line; its content is never shown */
  hadFragment: boolean;
}

/**
 * The address first; when it has no `#…` part at all (a reload) the copy saved by this tab. A NEW link that is broken
 * erases the older saved one, so the page never carries on with a link the person did not just open.
 */
export function readPairing(hash: string, store: KeyValueStore | null, now: number = Date.now()): PairingRead {
  const hadFragment = hash.replace(/^#/, "") !== "";
  const parsed = parseFragment(hash);
  if (parsed.ok) {
    saveParams(store, parsed.params, now);
    return { params: parsed.params, source: "fragment", problem: null, hadFragment };
  }
  if (!hadFragment) {
    const saved = loadParams(store, now);
    if (saved) return { params: saved, source: "saved", problem: null, hadFragment };
  } else {
    forgetParams(store);
  }
  return { params: null, source: "none", problem: parsed.problem, hadFragment };
}

// ------------------------------------------------------------------------------------------------ what the phone says
export interface Explained { title: string; text: string; /** the link can never work again: forget it */ terminal: boolean }

export function explainLinkProblem(problem: LinkProblem | null): Explained {
  if (problem === null || problem === "no_fragment") {
    return {
      title: "پیوند اتصال کامل نیست", terminal: true,
      text: "این صفحه بدون کد اتصال باز شده است: بخش آخر نشانی (از # به بعد) که شناسهٔ اسکن و کد را دارد نیامده. معمولاً برنامهٔ اسکنِ QR یا پیام‌رسان آن بخش را حذف کرده، یا نشانی دستی تایپ شده است. QR را با خودِ دوربین گوشی بخوانید و در Chrome یا Safari باز کنید، یا پیوند کامل را پایین بچسبانید.",
    };
  }
  return {
    title: "پیوند اتصال درست نیست", terminal: true,
    text: "پیوند کامل یا سالم نیست (احتمالاً هنگام کپی یا ارسال بریده یا عوض شده). QR را دوباره بخوانید یا پیوند کامل را پایین بچسبانید.",
  };
}

export interface PairingErrorLike { status: number; code: string; message: string }

/** Chooses the text by the server's error CODE first (a 409 can mean several things), then by HTTP status. */
export function explainPairingError(e: PairingErrorLike): Explained {
  const c = e.code;
  if (e.status === 0 || c === "network_error") {
    return {
      title: "اتصال به رایانه برقرار نشد", terminal: false,
      text: "گوشی نتوانست با رایانه حرف بزند. بررسی کنید: رایانه روشن و بیدار باشد، پنجرهٔ cmd برنامه هنوز باز باشد، و گوشی به همان Wi-Fi وصل باشد (VPN گوشی را خاموش کنید). بعد این صفحه را دوباره باز کنید.",
    };
  }
  if (c === "bad_token" || (e.status === 401 && c === "http_error")) {
    return {
      title: "کد اتصال پذیرفته نشد", terminal: true,
      text: "رایانه این کد اتصال را قبول نکرد. معمولاً یکی از این‌هاست: مهلت کد تمام شده (فقط مدتی معتبر است، پیش‌فرض ۱۵ دقیقه)؛ روی رایانه «ساخت کد تازه» یا «نمایش کد اتصال» زده شده و کد قبلی باطل شده؛ همین اسکن قبلاً شروع شده و کد یک‌بار مصرف است؛ یا پیوند ناقص کپی شده. روی رایانه صفحهٔ همین اسکن را ببینید و QR فعلی را بخوانید.",
    };
  }
  if (c === "pairing_expired" || e.status === 410) {
    return {
      title: "کد اتصال منقضی شد", terminal: true,
      text: "کد اتصال فقط مدتی معتبر است (پیش‌فرض ۱۵ دقیقه) و این مدت گذشته. روی رایانه «ساخت کد تازه» را بزنید و QR جدید را بخوانید.",
    };
  }
  if (c === "unknown_session" || c === "scan_not_found" || e.status === 404) {
    return {
      title: "این اسکن پیدا نشد", terminal: true,
      text: "رایانه این اسکن را نمی‌شناسد. معمولاً چون مهلت کد اتصال تمام شده و اسکن بسته شده، برنامه دوباره راه‌اندازی شده، یا اسکن حذف شده است. روی رایانه اسکن تازه بسازید و QR جدید را بخوانید.",
    };
  }
  if (c === "camera_already_connected") {
    return { title: "گوشی دیگری وصل است", terminal: false, text: "یک گوشی دیگر از قبل به این اسکن وصل است. اگر آن صفحه را بسته‌اید چند ثانیه صبر کنید و دوباره امتحان کنید." };
  }
  if (c === "policy_version_mismatch") {
    return { title: "متن رضایت عوض شده", terminal: true, text: "متن رضایت روی رایانه تغییر کرده است. QR را دوباره بخوانید." };
  }
  if (c === "session_closed" || e.status === 409) {
    return {
      title: "این اسکن منتظر دوربین نیست", terminal: true,
      text: "این اسکن دیگر منتظر دوربین نیست (شروع شده، تمام شده، لغو شده یا مهلت کدش گذشته). برای اسکن دوباره، روی رایانه اسکن تازه بسازید.",
    };
  }
  if (c === "rate_limited" || e.status === 429) {
    return { title: "تلاش بیش از حد", terminal: false, text: "تلاش‌های ناموفق زیاد بود. یک دقیقه صبر کنید و دوباره امتحان کنید." };
  }
  return { title: "اتصال ممکن نیست", terminal: false, text: e.message || "خطای نامشخص." };
}

// ------------------------------------------------------------------------------------------------ diagnostics line
export interface Diagnostics {
  code: string;
  http?: number;
  scheme: string;
  secure: boolean | null;
  hadFragment: boolean;
  source: LinkSource;
}

/** One short line the person can read out or photograph. It never contains the session id or the token. */
export function techLine(d: Diagnostics): string {
  const yn = (v: boolean | null) => (v === null ? "?" : v ? "yes" : "no");
  return [
    `code=${d.code}`,
    d.http !== undefined && d.http > 0 ? `http=${d.http}` : null,
    `scheme=${d.scheme.replace(/:$/, "")}`,
    `secure=${yn(d.secure)}`,
    `link=${d.source}`,
    `hash=${yn(d.hadFragment)}`,
  ].filter((x): x is string => x !== null).join(" · ");
}
