import { test, mock } from "node:test";
import assert from "node:assert/strict";
import { DashboardSocket } from "../src/services/dashboardSocket";
import type { SocketLike } from "../src/services/cameraClient";
import { encodeFrame } from "../src/services/envelope";

class Fake implements SocketLike {
  binaryType = "blob"; readyState = 0; bufferedAmount = 0; sent: unknown[] = [];
  onopen: SocketLike["onopen"] = null; onmessage: SocketLike["onmessage"] = null; onclose: SocketLike["onclose"] = null; onerror: SocketLike["onerror"] = null;
  send(d: unknown) { this.sent.push(d); }
  close(code = 1000) { this.readyState = 3; this.onclose?.({ code, reason: "", wasClean: true }); }
  open() { this.readyState = 1; this.onopen?.({}); }
}

function make(extra: Partial<ConstructorParameters<typeof DashboardSocket>[0]> = {}) {
  const sockets: Fake[] = [];
  const messages: any[] = [];
  const previews: { id: number; bytes: number; size: { w: number; h: number } }[] = [];
  const states: string[] = [];
  const ds = new DashboardSocket({
    sessionId: "abc", url: "ws://x/ws/dashboard/abc",
    socketFactory: () => { const s = new Fake(); sockets.push(s); return s; },
    onMessage: (m) => messages.push(m),
    onPreview: (jpeg, id, size) => previews.push({ id, bytes: jpeg.length, size }),
    onConnection: (s) => states.push(s),
    ...extra,
  });
  return { ds, sockets, messages, previews, states };
}

test("JSON messages and binary previews are routed to the right callbacks", () => {
  const t = make();
  t.ds.open();
  const s = t.sockets[0] as Fake;
  s.open();
  s.onmessage?.({ data: JSON.stringify({ type: "metrics", scan_id: "x", metrics: {} }) });
  const jpeg = Uint8Array.from([0xff, 0xd8, 0xff, 0xe0, 1, 2, 0xff, 0xd9]);
  const env = encodeFrame(jpeg, { seq: 99, t_ms: null, w: 480, h: 270 });
  s.onmessage?.({ data: env.buffer.slice(env.byteOffset, env.byteOffset + env.byteLength) });
  s.onmessage?.({ data: new Uint8Array([1, 2, 3]).buffer });           // garbage binary is ignored
  s.onmessage?.({ data: "{not json" });                                 // garbage text is ignored
  assert.equal(t.messages.length, 1);
  assert.equal(t.messages[0].type, "metrics");
  assert.deepEqual(t.previews, [{ id: 99, bytes: jpeg.length, size: { w: 480, h: 270 } }]);
  assert.deepEqual(t.states, ["connecting", "open"]);
});

test("commands are sent as JSON text", () => {
  const t = make();
  t.ds.open();
  const s = t.sockets[0] as Fake;
  assert.equal(t.ds.send("stop_scan"), false, "not open yet");
  s.open();
  assert.equal(t.ds.send("stop_scan"), true);
  assert.equal(t.ds.send("skip_stage"), true);
  assert.deepEqual(s.sent.map((x) => JSON.parse(x as string)), [{ type: "stop_scan" }, { type: "skip_stage" }]);
});

test("a dropped connection reconnects with back-off while the scan is live", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const t = make();
    t.ds.open();
    (t.sockets[0] as Fake).open();
    (t.sockets[0] as Fake).close(1006);
    assert.equal(t.sockets.length, 1);
    mock.timers.tick(400);
    assert.equal(t.sockets.length, 2, "first retry after 400 ms");
    (t.sockets[1] as Fake).close(1006);
    mock.timers.tick(799);
    assert.equal(t.sockets.length, 2);
    mock.timers.tick(1);
    assert.equal(t.sockets.length, 3, "second retry after 800 ms");
    assert.ok(t.states.includes("reconnecting"));
  } finally {
    mock.timers.reset();
  }
});

test("no reconnect after 'unauthorized', or once the scan is over, or after close()", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const a = make();
    a.ds.open(); (a.sockets[0] as Fake).close(4401);
    mock.timers.tick(10_000);
    assert.equal(a.sockets.length, 1);
    assert.equal(a.states.at(-1), "closed");

    let live = true;
    const b = make({ shouldReconnect: () => live });
    b.ds.open(); live = false; (b.sockets[0] as Fake).close(1000);
    mock.timers.tick(10_000);
    assert.equal(b.sockets.length, 1);

    const c = make();
    c.ds.open(); c.ds.close();
    mock.timers.tick(10_000);
    assert.equal(c.sockets.length, 1);
  } finally {
    mock.timers.reset();
  }
});
