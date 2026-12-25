import { test } from "node:test";
import assert from "node:assert/strict";
import {
  type KeyValueStore, STORAGE_KEY, STORED_MAX_AGE_MS,
  explainLinkProblem, explainPairingError, forgetParams, loadParams, parseFragment, parsePastedLink, readPairing, saveParams, techLine,
} from "../src/services/pairingLink";

const SID = "3f2b8c1e-5a7d-4e90-b1c2-0123456789ab";
const TOKEN = "abcDEF123-_xyz789abcDEF123-_xyz789";           // 34 URL-safe characters, like the server's tokens
const HASH = `#s=${SID}&t=${TOKEN}`;

class MemStore implements KeyValueStore {
  readonly map = new Map<string, string>();
  getItem(k: string) { return this.map.get(k) ?? null; }
  setItem(k: string, v: string) { this.map.set(k, v); }
  removeItem(k: string) { this.map.delete(k); }
}
const brokenStore: KeyValueStore = {
  getItem() { throw new Error("storage disabled"); },
  setItem() { throw new Error("storage disabled"); },
  removeItem() { throw new Error("storage disabled"); },
};

// ------------------------------------------------------------------------------------------------ the link itself
test("a normal link parses; the session id is lower-cased, the token is kept exactly", () => {
  const r = parseFragment(`#s=${SID.toUpperCase()}&t=${TOKEN}`);
  assert.ok(r.ok);
  if (r.ok) { assert.equal(r.params.sessionId, SID); assert.equal(r.params.token, TOKEN); }
  assert.ok(parseFragment(HASH.slice(1)).ok, "the leading # is optional");
});

test("an empty or incomplete address says what is missing", () => {
  assert.deepEqual(parseFragment(""), { ok: false, problem: "no_fragment" });
  assert.deepEqual(parseFragment("#"), { ok: false, problem: "no_fragment" });
  assert.deepEqual(parseFragment(`#s=${SID}`), { ok: false, problem: "missing_part" });
  assert.deepEqual(parseFragment(`#t=${TOKEN}`), { ok: false, problem: "missing_part" });
  assert.deepEqual(parseFragment(`#s=short&t=${TOKEN}`), { ok: false, problem: "bad_session_id" });
  assert.deepEqual(parseFragment(`#s=${SID}&t=tooshort`), { ok: false, problem: "bad_token_format" });
  assert.deepEqual(parseFragment(`#s=${SID}&t=${TOKEN}%20%20`), { ok: false, problem: "bad_token_format" });
});

test("a pasted link survives line breaks, invisible direction marks, quotes and HTML-escaped ampersands", () => {
  const url = `https://192.168.1.23:8000/mobile${HASH}`;
  for (const text of [
    url,
    `  ${url}\n`,
    `"${url}"`,
    `<${url}>`,
    `https://192.168.1.23:8000/mobile#s=${SID}\n&t=${TOKEN}`,                // wrapped by a messenger
    `‏${url}‎`,                                                     // RLM / LRM around a link inside Persian text
    url.replace("&t=", "&amp;t="),
    HASH,
    HASH.slice(1),
  ]) {
    const r = parsePastedLink(text);
    assert.ok(r.ok, `should parse: ${JSON.stringify(text)}`);
    if (r.ok) { assert.equal(r.params.sessionId, SID); assert.equal(r.params.token, TOKEN); }
  }
});

test("things that are not a pairing link are refused with a reason", () => {
  assert.deepEqual(parsePastedLink(""), { ok: false, problem: "no_fragment" });
  assert.deepEqual(parsePastedLink("https://192.168.1.23:8000/mobile"), { ok: false, problem: "no_fragment" });
  assert.deepEqual(parsePastedLink("سلام، این لینک نیست"), { ok: false, problem: "no_fragment" });
  assert.equal(parsePastedLink(`https://x/mobile#s=${SID}&t=abc`).ok, false);
});

// ------------------------------------------------------------------------------------------------ surviving a reload
test("the link is read from the address first and saved for this tab", () => {
  const store = new MemStore();
  const r = readPairing(HASH, store, 1_000);
  assert.equal(r.source, "fragment");
  assert.equal(r.hadFragment, true);
  assert.deepEqual(r.params, { sessionId: SID, token: TOKEN });
  assert.ok(store.map.has(STORAGE_KEY));
});

test("a reload (address without #…) keeps working from the saved copy", () => {
  const store = new MemStore();
  readPairing(HASH, store, 1_000);
  const again = readPairing("", store, 1_000 + 5 * 60_000);
  assert.equal(again.source, "saved");
  assert.equal(again.hadFragment, false);
  assert.deepEqual(again.params, { sessionId: SID, token: TOKEN });
});

test("without a saved copy a bare address is reported as 'no fragment' (the real cause of the phone error)", () => {
  const r = readPairing("", new MemStore());
  assert.equal(r.params, null);
  assert.equal(r.source, "none");
  assert.equal(r.problem, "no_fragment");
  assert.equal(r.hadFragment, false);
});

test("a saved copy is ignored after 30 minutes, when it is corrupt, from the future, or of an unknown version", () => {
  const store = new MemStore();
  saveParams(store, { sessionId: SID, token: TOKEN }, 0);
  assert.ok(loadParams(store, STORED_MAX_AGE_MS));
  assert.equal(loadParams(store, STORED_MAX_AGE_MS + 1), null);
  assert.equal(store.map.has(STORAGE_KEY), false, "an old copy is erased, not just skipped");

  for (const raw of ["not json", "null", "[]", JSON.stringify({ v: 2, s: SID, t: TOKEN, at: 0 }), JSON.stringify({ v: 1, s: "x", t: TOKEN, at: 0 }),
    JSON.stringify({ v: 1, s: SID, t: "x", at: 0 }), JSON.stringify({ v: 1, s: SID, t: TOKEN, at: 10 * 60_000 })]) {
    store.map.set(STORAGE_KEY, raw);
    assert.equal(loadParams(store, 0), null, raw);
  }
});

test("a NEW broken link erases the older saved one instead of silently continuing with it", () => {
  const store = new MemStore();
  readPairing(HASH, store, 1_000);
  const r = readPairing(`#s=${SID}`, store, 2_000);
  assert.equal(r.params, null);
  assert.equal(r.problem, "missing_part");
  assert.equal(r.hadFragment, true);
  assert.equal(store.map.has(STORAGE_KEY), false);
  assert.equal(readPairing("", store, 3_000).params, null);
});

test("a newer link replaces the saved one", () => {
  const store = new MemStore();
  readPairing(HASH, store, 1_000);
  const other = "ZYX987-_zyxCBA987ZYX987-_zyxCBA987";
  readPairing(`#s=${SID}&t=${other}`, store, 2_000);
  assert.equal(readPairing("", store, 3_000).params?.token, other);
});

test("forgetParams removes the copy", () => {
  const store = new MemStore();
  readPairing(HASH, store, 1_000);
  forgetParams(store);
  assert.equal(readPairing("", store, 1_500).params, null);
});

test("disabled storage (private mode) or no storage at all only costs the reload feature", () => {
  for (const store of [brokenStore, null]) {
    const r = readPairing(HASH, store);
    assert.equal(r.source, "fragment");
    assert.deepEqual(r.params, { sessionId: SID, token: TOKEN });
    assert.equal(readPairing("", store).params, null);
    forgetParams(store);
  }
});

// ------------------------------------------------------------------------------------------------ what the phone says
test("the server's error CODE decides the text: not every 409 means 'scan no longer waits for the camera'", () => {
  const e = (status: number, code: string) => explainPairingError({ status, code, message: "server text" });
  assert.match(e(401, "bad_token").text, /کد اتصال/);
  // the server forgets the token the moment the code expires, so an EXPIRED code arrives as 401 (or 404 once the scan has left memory)
  assert.match(e(401, "bad_token").text, /مهلت کد تمام شده/);
  assert.match(e(404, "unknown_session").text, /مهلت کد اتصال تمام شده/);
  assert.match(e(410, "pairing_expired").title, /منقضی/);
  assert.match(e(404, "unknown_session").text, /راه‌اندازی/);
  assert.match(e(409, "session_closed").text, /منتظر دوربین نیست/);
  assert.match(e(409, "policy_version_mismatch").title, /رضایت/);
  assert.match(e(409, "camera_already_connected").title, /گوشی دیگری/);
  assert.match(e(429, "rate_limited").text, /صبر/);
  assert.match(e(0, "network_error").text, /Wi-Fi/);
  assert.match(e(401, "http_error").title, /کد اتصال/, "a 401 whose body is not our JSON is still a refused code");
  assert.equal(e(500, "http_error").text, "server text");
  assert.equal(explainPairingError({ status: 500, code: "x", message: "" }).text, "خطای نامشخص.");
});

test("only errors that make the link useless erase it; a bad network or rate limit keeps it for a retry", () => {
  const terminal = (status: number, code: string) => explainPairingError({ status, code, message: "" }).terminal;
  for (const [s, c] of [[401, "bad_token"], [410, "pairing_expired"], [404, "unknown_session"], [409, "session_closed"], [409, "policy_version_mismatch"]] as const) {
    assert.equal(terminal(s, c), true, c);
  }
  for (const [s, c] of [[0, "network_error"], [429, "rate_limited"], [409, "camera_already_connected"], [500, "http_error"]] as const) {
    assert.equal(terminal(s, c), false, c);
  }
  assert.equal(explainLinkProblem("no_fragment").terminal, true);
});

test("no advice that a fresh QR fixes what it cannot fix", () => {
  // network trouble and rate limiting are not cured by a new QR, so they must not tell the person to make one
  for (const [status, code] of [[0, "network_error"], [429, "rate_limited"]] as const) {
    assert.doesNotMatch(explainPairingError({ status, code, message: "" }).text, /QR/);
  }
});

// ------------------------------------------------------------------------------------------------ diagnostics
test("the diagnostics line says what the page saw and never contains the link's secrets", () => {
  const line = techLine({ code: "link_incomplete", scheme: "https:", secure: true, hadFragment: false, source: "none" });
  assert.equal(line, "code=link_incomplete · scheme=https · secure=yes · link=none · hash=no");
  const withHttp = techLine({ code: "bad_token", http: 401, scheme: "https:", secure: null, hadFragment: true, source: "fragment" });
  assert.equal(withHttp, "code=bad_token · http=401 · scheme=https · secure=? · link=fragment · hash=yes");
  assert.ok(!withHttp.includes(TOKEN) && !withHttp.includes(SID));
  assert.ok(!techLine({ code: "network_error", http: 0, scheme: "https:", secure: true, hadFragment: true, source: "saved" }).includes("http="));
});
