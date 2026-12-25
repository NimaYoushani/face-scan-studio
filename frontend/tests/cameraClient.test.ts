import { test } from "node:test";
import assert from "node:assert/strict";
import { CameraClient, CameraError, type SocketLike } from "../src/services/cameraClient";
import { decodeFrame } from "../src/services/envelope";

class FakeSocket implements SocketLike {
  binaryType = "blob";
  readyState = 0;
  bufferedAmount = 0;
  sent: (string | ArrayBufferLike | ArrayBufferView)[] = [];
  onopen: SocketLike["onopen"] = null;
  onmessage: SocketLike["onmessage"] = null;
  onclose: SocketLike["onclose"] = null;
  onerror: SocketLike["onerror"] = null;
  send(d: string | ArrayBufferLike | ArrayBufferView) { this.sent.push(d); }
  close(code = 1000) { this.readyState = 3; this.onclose?.({ code, reason: "", wasClean: true }); }
  open() { this.readyState = 1; this.onopen?.({}); }
  serverSays(obj: unknown) { this.onmessage?.({ data: JSON.stringify(obj) }); }
  json(): any[] { return this.sent.filter((x): x is string => typeof x === "string").map((x) => JSON.parse(x)); }
  frames(): Uint8Array[] { return this.sent.filter((x) => typeof x !== "string") as Uint8Array[]; }
}

const jpeg = Uint8Array.from([0xff, 0xd8, 0xff, 0xe0, 9, 9, 0xff, 0xd9]);
const capture = { requested_resolution: "1280x720", requested_fps: 15, send_fps: 10, jpeg_quality: 0.75, max_in_flight: 1, encoding: "jpeg" as const };
const startArgs = { scan_id: "s", requested_resolution: "1280x720", requested_fps: 15, jpeg_quality: 0.75, actual: { width: 720, height: 1280, frame_rate: 15, facing_mode: "user" } };

function setup(over: Partial<ConstructorParameters<typeof CameraClient>[0]> = {}) {
  const sock = new FakeSocket();
  let clock = 1000;
  const client = new CameraClient({ url: "ws://x/ws/camera/s", token: "tok", protocol: 1, socketFactory: () => sock, now: () => clock, ...over });
  return { sock, client, tick: (ms: number) => { clock += ms; } };
}

async function connectAndStart(t: ReturnType<typeof setup>) {
  const p = t.client.connect();
  t.sock.open();
  assert.deepEqual(t.sock.json()[0], { type: "hello", protocol: 1, token: "tok" });
  t.sock.serverSays({ type: "hello_ack", protocol: 1, scan_id: "s", status: "waiting_for_camera", consent: null, capture, limits: {}, synthetic: false, server_time: "" });
  await p;
  const s = t.client.startScan(startArgs);
  assert.equal(t.sock.json()[1].type, "start_scan");
  assert.equal(t.sock.json()[1].encoding, "jpeg");
  t.sock.serverSays({ type: "scan_started", scan_id: "s", started_at: "", capture, limits: {} });
  await s;
}

test("hello carries the token in the FIRST message (never in the URL)", async () => {
  const t = setup();
  const p = t.client.connect();
  t.sock.open();
  assert.equal(t.sock.json().length, 1);
  assert.equal(t.sock.json()[0].type, "hello");
  assert.ok(!("token" in new URL("http://x/ws/camera/s").searchParams));
  t.sock.serverSays({ type: "hello_ack", protocol: 1, scan_id: "s", status: "waiting_for_camera", consent: null, capture, limits: {}, synthetic: false, server_time: "" });
  const ack = await p;
  assert.equal(ack.scan_id, "s");
});

test("at most ONE frame is in flight; the next one is skipped, never queued", async () => {
  const t = setup();
  await connectAndStart(t);
  assert.equal(t.client.trySendFrame(jpeg, 720, 1280, 1), "sent");
  for (let i = 0; i < 20; i++) assert.equal(t.client.trySendFrame(jpeg, 720, 1280, 2 + i), "in_flight");
  assert.equal(t.sock.frames().length, 1, "only one frame left the phone");
  assert.equal(t.client.stats.skippedInFlight, 20);
  const first = decodeFrame(t.sock.frames()[0] as Uint8Array);
  assert.equal(first.header.seq, 0);
  assert.equal(first.header.mirrored, false);
  t.sock.serverSays({ type: "ack", seq: 0, frame_id: 1, replaced_older: false });
  assert.equal(t.client.stats.acked, 1);
  assert.equal(t.client.trySendFrame(jpeg, 720, 1280, 30), "sent");
  assert.equal(decodeFrame(t.sock.frames()[1] as Uint8Array).header.seq, 1);
});

test("a lost ack does not freeze the stream: the frame times out and sending resumes", async () => {
  const t = setup({ ackTimeoutMs: 4000 });
  await connectAndStart(t);
  assert.equal(t.client.trySendFrame(jpeg, 10, 10, 0), "sent");
  t.tick(3000);
  assert.equal(t.client.trySendFrame(jpeg, 10, 10, 0), "in_flight");
  t.tick(1500);
  assert.equal(t.client.trySendFrame(jpeg, 10, 10, 0), "sent");
  assert.equal(t.client.stats.ackTimeouts, 1);
});

test("nothing is sent while the socket's own buffer is backed up", async () => {
  const t = setup({ maxBufferedBytes: 1000 });
  await connectAndStart(t);
  t.sock.bufferedAmount = 5000;
  assert.equal(t.client.trySendFrame(jpeg, 10, 10, 0), "buffered");
  assert.equal(t.client.stats.skippedBuffered, 1);
  t.sock.bufferedAmount = 0;
  assert.equal(t.client.trySendFrame(jpeg, 10, 10, 0), "sent");
});

test("round-trip time is measured per acknowledged frame", async () => {
  const t = setup();
  await connectAndStart(t);
  t.client.trySendFrame(jpeg, 10, 10, 0);
  t.tick(80);
  t.sock.serverSays({ type: "ack", seq: 0, frame_id: 5, replaced_older: true });
  assert.equal(t.client.stats.lastRttMs, 80);
  assert.equal(t.client.stats.replacedOlder, 1);
  assert.equal(t.client.stats.inFlight, 0);
});

test("guidance and finish messages reach the handlers", async () => {
  const t = setup();
  const seen: string[] = [];
  t.client.handlers = {
    onFrameResult: (m) => seen.push(`result:${m.guidance.instruction.code}`),
    onFinished: (m) => seen.push(`finished:${m.status}`),
    onError: (m) => seen.push(`error:${m.code}`),
  };
  await connectAndStart(t);
  t.sock.serverSays({ type: "frame_result", seq: 0, scan_id: "s", frame_id: 1, face_detected: true, landmark_count: 478, pose: null,
    quality: { status: "acceptable", warnings: [] }, latency_ms: 1, inference_ms: 1,
    guidance: { phase: "front", stage_index: 0, stage_count: 6, instruction: { code: "front", text: "x", arrow: null, target_deg: null }, hint: null,
      hold: { current: 0, required: 12 }, acceptable: true, stages: [], ready_to_finish: false, finished: false } });
  t.sock.serverSays({ type: "error", code: "bad_jpeg", message: "m" });
  t.sock.serverSays({ type: "scan_finished", scan_id: "s", status: "completed", reason: "completed", has_results: true, error: null });
  assert.deepEqual(seen, ["result:front", "error:bad_jpeg", "finished:completed"]);
});

test("a server error while waiting for hello_ack rejects with the server's code", async () => {
  const t = setup();
  const p = t.client.connect();
  t.sock.open();
  t.sock.serverSays({ type: "error", code: "bad_token", message: "کد اتصال معتبر نیست.", fatal: true });
  await assert.rejects(p, (e: unknown) => e instanceof CameraError && e.code === "bad_token");
});

test("closing before the handshake rejects with a readable reason and the close code", async () => {
  const t = setup();
  const p = t.client.connect();
  t.sock.close(4410);
  await assert.rejects(p, (e: unknown) => e instanceof CameraError && e.closeCode === 4410 && /منقضی|فعال/.test(e.message));
});

test("when the connection drops mid-scan the handler is told and sending stops", async () => {
  const t = setup();
  let closed = 0;
  t.client.handlers = { onClose: () => { closed++; } };
  await connectAndStart(t);
  t.sock.close(1006);
  assert.equal(closed, 1);
  assert.equal(t.client.trySendFrame(jpeg, 10, 10, 0), "closed");
});

test("stop_scan is a plain JSON message", async () => {
  const t = setup();
  await connectAndStart(t);
  t.client.stop();
  assert.deepEqual(t.sock.json().at(-1), { type: "stop_scan" });
});
