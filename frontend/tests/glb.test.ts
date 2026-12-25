import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { computeNormals, GlbError, parseGlb } from "../src/services/glb";

const file = join(process.env.FACESCAN_TESTS_DIR ?? ".", "fixtures", "face_model_sample.glb");
const raw = readFileSync(file);
const ab = () => raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength) as ArrayBuffer;

test("parses the backend's GLB: 468 vertices, 852 triangles, normals and confidence colours", () => {
  const m = parseGlb(ab());
  assert.equal(m.positions.length, 468 * 3);
  assert.equal(m.indices.length, 852 * 3);
  assert.equal(m.normals?.length, 468 * 3);
  assert.equal(m.colors?.length, 468 * 3);
  assert.equal(m.extras.coordinate_space, "face_local_3d");
  assert.equal(typeof m.extras.unit, "string");
});

test("bounds agree with the accessor min/max written by the exporter and the face is about one face-width wide", () => {
  const m = parseGlb(ab());
  const width = m.max[0] - m.min[0];
  assert.ok(width > 0.9 && width < 1.1, `x extent ${width}`);              // relative unit: face width = 1
  assert.ok(m.max[1] - m.min[1] > m.max[0] - m.min[0], "a face is taller than wide");
  assert.ok(m.max[2] - m.min[2] > 0.05);
});

test("every index points at an existing vertex and normals are unit length", () => {
  const m = parseGlb(ab());
  for (const i of m.indices) assert.ok(i < 468);
  const n = m.normals as Float32Array;
  for (let i = 0; i < n.length; i += 3) assert.ok(Math.abs(Math.hypot(n[i] as number, n[i + 1] as number, n[i + 2] as number) - 1) < 1e-3);
});

test("axes: +X is the subject's left, +Y is up, the nose points towards +Z (right-handed, glTF convention)", () => {
  const m = parseGlb(ab());
  const P = (i: number, k: number) => m.positions[i * 3 + k] as number;
  assert.ok(P(454, 0) > P(234, 0) + 0.5, "landmark 454 (subject's left face edge) must have the larger X");
  assert.ok(P(10, 1) > P(152, 1) + 0.5, "forehead (10) above chin (152)");
  assert.ok(P(1, 2) > P(234, 2) + 0.05 && P(1, 2) > P(454, 2) + 0.05, "the nose tip sticks out towards +Z");
  const n = m.normals as Float32Array;
  let front = 0;
  for (let i = 0; i < 468; i++) if ((n[i * 3 + 2] as number) > 0) front++;
  assert.ok(front > 468 * 0.6, `${front}/468 normals point forward`);
});

test("corrupt or truncated files raise GlbError instead of crashing the viewer", () => {
  assert.throws(() => parseGlb(new ArrayBuffer(10)), GlbError);
  assert.throws(() => parseGlb(ab().slice(0, 200)), GlbError);
  const bad = new Uint8Array(ab()); bad[0] = 0x00;
  assert.throws(() => parseGlb(bad.buffer), GlbError);
  const wrongLen = new Uint8Array(ab()); new DataView(wrongLen.buffer).setUint32(8, wrongLen.length + 1000, true);
  assert.throws(() => parseGlb(wrongLen.buffer), GlbError);
});

test("an out-of-range index is rejected", () => {
  const copy = new Uint8Array(ab());
  const dv = new DataView(copy.buffer);
  // JSON chunk length -> BIN chunk starts after it; the index bufferView is the last one: patch the final uint16
  const jsonLen = dv.getUint32(12, true);
  const binStart = 12 + 8 + jsonLen + 8;
  const binLen = dv.getUint32(12 + 8 + jsonLen, true);
  dv.setUint16(binStart + 13104, 60000, true);       // first index (bufferView 3 starts at byteOffset 13104)
  assert.ok(binLen > 13104);
  assert.throws(() => parseGlb(copy.buffer), /index/);
});

test("computeNormals returns unit normals", () => {
  const m = parseGlb(ab());
  const n = computeNormals(m);
  assert.equal(n.length, m.positions.length);
  assert.ok(Math.abs(Math.hypot(n[0] as number, n[1] as number, n[2] as number) - 1) < 1e-3);
});
