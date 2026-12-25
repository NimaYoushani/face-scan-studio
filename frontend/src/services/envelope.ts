/**
 * Versioned binary frame envelope (phone -> PC, and PC -> dashboard previews). NO Base64.
 *
 *   offset  size  field
 *   0       2     magic "FS"
 *   2       1     version (1)
 *   3       1     kind (1 = JPEG video frame)
 *   4       4     uint32 little-endian: header length in bytes
 *   8       hl    UTF-8 JSON header {"seq","t_ms","w","h","mirrored","orient"}
 *   8+hl    rest  JPEG bytes
 *
 * Byte-for-byte identical to backend/app/protocol.py (checked against tests/golden/frame_envelope_v1.bin).
 * Frames are never mirrored: mirroring the phone preview is a display-only choice.
 */

export const ENVELOPE_VERSION = 1;
export const KIND_JPEG_FRAME = 1;
export const FIXED_HEADER_BYTES = 8;
export const MAX_HEADER_BYTES = 2048;

export interface FrameHeader {
  seq: number;
  t_ms: number | null;
  w: number;
  h: number;
  mirrored: boolean;
  orient: number;
}

export class EnvelopeError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "EnvelopeError";
    this.code = code;
  }
}

const utf8 = new TextEncoder();

export function encodeFrame(
  jpeg: Uint8Array,
  head: { seq: number; t_ms: number | null; w: number; h: number; mirrored?: boolean; orient?: number },
): Uint8Array {
  // Key order and compact separators are part of the golden vector.
  const header = utf8.encode(JSON.stringify({
    seq: head.seq, t_ms: head.t_ms, w: head.w, h: head.h, mirrored: head.mirrored ?? false, orient: head.orient ?? 0,
  }));
  if (header.length > MAX_HEADER_BYTES) throw new EnvelopeError("bad_header", "header too large");
  const out = new Uint8Array(FIXED_HEADER_BYTES + header.length + jpeg.length);
  out[0] = 0x46; // F
  out[1] = 0x53; // S
  out[2] = ENVELOPE_VERSION;
  out[3] = KIND_JPEG_FRAME;
  new DataView(out.buffer).setUint32(4, header.length, true);
  out.set(header, FIXED_HEADER_BYTES);
  out.set(jpeg, FIXED_HEADER_BYTES + header.length);
  return out;
}

export function decodeFrame(data: ArrayBuffer | Uint8Array): { header: FrameHeader; jpeg: Uint8Array } {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  if (bytes.length < FIXED_HEADER_BYTES + 2) throw new EnvelopeError("bad_envelope", "message too short");
  if (bytes[0] !== 0x46 || bytes[1] !== 0x53) throw new EnvelopeError("bad_envelope", "bad magic bytes");
  if (bytes[2] !== ENVELOPE_VERSION) throw new EnvelopeError("unsupported_version", `version ${bytes[2]}`);
  if (bytes[3] !== KIND_JPEG_FRAME) throw new EnvelopeError("bad_envelope", `kind ${bytes[3]}`);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const headerLen = view.getUint32(4, true);
  if (headerLen === 0 || headerLen > MAX_HEADER_BYTES || FIXED_HEADER_BYTES + headerLen >= bytes.length) {
    throw new EnvelopeError("bad_header", "invalid header length");
  }
  let meta: unknown;
  try {
    meta = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(FIXED_HEADER_BYTES, FIXED_HEADER_BYTES + headerLen)));
  } catch {
    throw new EnvelopeError("bad_header", "header is not valid UTF-8 JSON");
  }
  if (typeof meta !== "object" || meta === null || Array.isArray(meta)) throw new EnvelopeError("bad_header", "header must be an object");
  const m = meta as Record<string, unknown>;
  const seq = m.seq;
  if (typeof seq !== "number" || !Number.isInteger(seq) || seq < 0) throw new EnvelopeError("bad_header", "header.seq must be a non-negative integer");
  const jpeg = bytes.subarray(FIXED_HEADER_BYTES + headerLen);
  if (jpeg.length < 4 || jpeg[0] !== 0xff || jpeg[1] !== 0xd8 || jpeg[2] !== 0xff) throw new EnvelopeError("bad_jpeg", "payload is not a JPEG");
  return {
    header: {
      seq,
      t_ms: typeof m.t_ms === "number" ? m.t_ms : null,
      w: typeof m.w === "number" ? m.w : 0,
      h: typeof m.h === "number" ? m.h : 0,
      mirrored: m.mirrored === true,
      orient: typeof m.orient === "number" ? m.orient : 0,
    },
    jpeg,
  };
}
