import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { decodeFrame, encodeFrame, EnvelopeError } from "../src/services/envelope";

const golden = join(process.env.FACESCAN_TESTS_DIR ?? ".", "..", "..", "tests", "golden");
const bin = new Uint8Array(readFileSync(join(golden, "frame_envelope_v1.bin")));
const meta = JSON.parse(readFileSync(join(golden, "frame_envelope_v1.json"), "utf8"));

test("golden vector: the TypeScript decoder reads what the Python encoder wrote", () => {
  const { header, jpeg } = decodeFrame(bin);
  assert.equal(header.seq, meta.seq);
  assert.equal(header.t_ms, meta.t_ms);
  assert.equal(header.w, meta.w);
  assert.equal(header.h, meta.h);
  assert.equal(header.mirrored, false);
  assert.equal(jpeg.length, meta.jpeg_bytes);
  assert.equal(bin.length, meta.total_bytes);
});

test("golden vector: the TypeScript encoder reproduces the Python bytes exactly", () => {
  const { jpeg } = decodeFrame(bin);
  const rebuilt = encodeFrame(jpeg, { seq: meta.seq, t_ms: meta.t_ms, w: meta.w, h: meta.h });
  assert.equal(rebuilt.length, bin.length);
  assert.deepEqual(Buffer.from(rebuilt), Buffer.from(bin));
  const headerLen = new DataView(rebuilt.buffer).getUint32(4, true);
  assert.equal(new TextDecoder().decode(rebuilt.subarray(8, 8 + headerLen)), meta.header_json);
});

const fakeJpeg = Uint8Array.from([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3, 0xff, 0xd9]);

test("round trip keeps every header field and is never mirrored by default", () => {
  const f = encodeFrame(fakeJpeg, { seq: 7, t_ms: null, w: 640, h: 480 });
  const d = decodeFrame(f);
  assert.deepEqual(d.header, { seq: 7, t_ms: null, w: 640, h: 480, mirrored: false, orient: 0 });
  assert.deepEqual(Buffer.from(d.jpeg), Buffer.from(fakeJpeg));
});

test("malformed envelopes are rejected with a stable error code", () => {
  const good = encodeFrame(fakeJpeg, { seq: 1, t_ms: 1, w: 2, h: 2 });
  const code = (b: Uint8Array) => { try { decodeFrame(b); return "no error"; } catch (e) { return (e as EnvelopeError).code; } };
  assert.equal(code(good.subarray(0, 5)), "bad_envelope");
  const badMagic = Uint8Array.from(good); badMagic[0] = 0x00;
  assert.equal(code(badMagic), "bad_envelope");
  const badVersion = Uint8Array.from(good); badVersion[2] = 9;
  assert.equal(code(badVersion), "unsupported_version");
  const badKind = Uint8Array.from(good); badKind[3] = 2;
  assert.equal(code(badKind), "bad_envelope");
  const hugeHeader = Uint8Array.from(good); new DataView(hugeHeader.buffer).setUint32(4, 5000, true);
  assert.equal(code(hugeHeader), "bad_header");
  const notJpeg = Uint8Array.from(good); notJpeg[notJpeg.length - 9] = 0x00;
  assert.equal(code(notJpeg), "bad_jpeg");
});
