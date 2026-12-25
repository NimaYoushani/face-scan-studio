/**
 * Minimal glTF-binary (GLB 2.0) reader for the approximate face model this backend writes.
 * Reads the FIRST triangle primitive of the first mesh: POSITION (+ NORMAL, COLOR_0) and indices.
 * No dependencies, so it works for the Three.js viewer and for the Canvas2D fallback, and can be unit-tested in Node.
 *
 * Coordinates (face_local_3d): X = subject's anatomical left, Y = up, Z = forward (towards a camera looking at the
 * face), right-handed - the glTF convention. Unit = metre for a metric model, "relative_unit" (face width = 1) otherwise;
 * the unit is in asset.extras.
 */

export class GlbError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "GlbError";
  }
}

export interface GlbMesh {
  positions: Float32Array;         // 3 per vertex
  normals: Float32Array | null;    // 3 per vertex
  colors: Float32Array | null;     // 3 per vertex (RGB 0..1; COLOR_0 = landmark confidence)
  indices: Uint32Array;            // 3 per triangle
  min: [number, number, number];
  max: [number, number, number];
  extras: Record<string, unknown>;
}

const COMPONENT: Record<number, { size: number; read: (v: DataView, o: number) => number }> = {
  5120: { size: 1, read: (v, o) => v.getInt8(o) },
  5121: { size: 1, read: (v, o) => v.getUint8(o) },
  5122: { size: 2, read: (v, o) => v.getInt16(o, true) },
  5123: { size: 2, read: (v, o) => v.getUint16(o, true) },
  5125: { size: 4, read: (v, o) => v.getUint32(o, true) },
  5126: { size: 4, read: (v, o) => v.getFloat32(o, true) },
};
const TYPE_COUNT: Record<string, number> = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 };
const NORMALIZE_DIV: Record<number, number> = { 5120: 127, 5121: 255, 5122: 32767, 5123: 65535 };

interface Accessor {
  bufferView?: number; byteOffset?: number; componentType: number; count: number; type: string; normalized?: boolean;
  min?: number[]; max?: number[];
}
interface BufferView { buffer: number; byteOffset?: number; byteLength: number; byteStride?: number }
interface Gltf {
  asset?: { version?: string; extras?: Record<string, unknown> };
  meshes?: { primitives: { attributes: Record<string, number>; indices?: number; mode?: number }[] }[];
  accessors?: Accessor[]; bufferViews?: BufferView[];
}

function readAccessor(gltf: Gltf, bin: DataView, index: number): { data: number[]; count: number; comps: number } {
  const acc = gltf.accessors?.[index];
  if (!acc) throw new GlbError(`accessor ${index} is missing`);
  const comp = COMPONENT[acc.componentType];
  const comps = TYPE_COUNT[acc.type];
  if (!comp || !comps) throw new GlbError(`unsupported accessor type ${acc.type}/${acc.componentType}`);
  if (acc.bufferView === undefined) throw new GlbError("sparse / empty accessors are not supported");
  const view = gltf.bufferViews?.[acc.bufferView];
  if (!view) throw new GlbError(`bufferView ${acc.bufferView} is missing`);
  const stride = view.byteStride && view.byteStride > 0 ? view.byteStride : comp.size * comps;
  const start = (view.byteOffset ?? 0) + (acc.byteOffset ?? 0);
  const last = start + (acc.count - 1) * stride + comp.size * comps;
  if (acc.count < 0 || last > bin.byteLength || start < 0) throw new GlbError("accessor reaches outside the binary buffer");
  const div = acc.normalized ? NORMALIZE_DIV[acc.componentType] ?? 1 : 1;
  const out = new Array<number>(acc.count * comps);
  for (let i = 0; i < acc.count; i++) {
    for (let c = 0; c < comps; c++) {
      const v = comp.read(bin, start + i * stride + c * comp.size);
      out[i * comps + c] = div === 1 ? v : Math.max(v / div, -1);
    }
  }
  return { data: out, count: acc.count, comps };
}

export function parseGlb(buffer: ArrayBuffer): GlbMesh {
  if (buffer.byteLength < 20) throw new GlbError("file is too short to be a GLB");
  const head = new DataView(buffer);
  if (head.getUint32(0, true) !== 0x46546c67) throw new GlbError("not a GLB file (magic 'glTF' missing)");
  if (head.getUint32(4, true) !== 2) throw new GlbError("only glTF 2.0 is supported");
  const total = head.getUint32(8, true);
  if (total > buffer.byteLength) throw new GlbError("GLB length field exceeds the file size");

  let json: Gltf | null = null;
  let bin: DataView | null = null;
  let offset = 12;
  while (offset + 8 <= total) {
    const len = head.getUint32(offset, true);
    const type = head.getUint32(offset + 4, true);
    const start = offset + 8;
    if (start + len > total) throw new GlbError("chunk reaches outside the file");
    if (type === 0x4e4f534a && json === null) {
      try {
        json = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, start, len)).replace(/[\u0000\s]+$/, "")) as Gltf;
      } catch {
        throw new GlbError("the JSON chunk is not valid JSON");
      }
    } else if (type === 0x004e4942 && bin === null) {
      bin = new DataView(buffer, start, len);
    }
    offset = start + len + ((4 - (len % 4)) % 4);
  }
  if (!json || !bin) throw new GlbError("GLB must contain a JSON chunk and a BIN chunk");
  const prim = json.meshes?.[0]?.primitives?.[0];
  if (!prim) throw new GlbError("the file has no mesh");
  if (prim.mode !== undefined && prim.mode !== 4) throw new GlbError("only triangle meshes are supported");
  if (prim.attributes.POSITION === undefined) throw new GlbError("the mesh has no POSITION attribute");

  const pos = readAccessor(json, bin, prim.attributes.POSITION);
  if (pos.comps !== 3) throw new GlbError("POSITION must be VEC3");
  const positions = Float32Array.from(pos.data);

  let normals: Float32Array | null = null;
  if (prim.attributes.NORMAL !== undefined) {
    const n = readAccessor(json, bin, prim.attributes.NORMAL);
    if (n.comps === 3 && n.count === pos.count) normals = Float32Array.from(n.data);
  }
  let colors: Float32Array | null = null;
  if (prim.attributes.COLOR_0 !== undefined) {
    const c = readAccessor(json, bin, prim.attributes.COLOR_0);
    if ((c.comps === 3 || c.comps === 4) && c.count === pos.count) {
      colors = new Float32Array(pos.count * 3);
      for (let i = 0; i < pos.count; i++) for (let k = 0; k < 3; k++) colors[i * 3 + k] = Math.min(1, Math.max(0, c.data[i * c.comps + k] ?? 0));
    }
  }
  let indices: Uint32Array;
  if (prim.indices !== undefined) {
    const idx = readAccessor(json, bin, prim.indices);
    indices = Uint32Array.from(idx.data);
  } else {
    indices = Uint32Array.from({ length: pos.count }, (_, i) => i);
  }
  if (indices.length % 3 !== 0) throw new GlbError("the index count is not a multiple of 3");
  for (let i = 0; i < indices.length; i++) {
    if ((indices[i] as number) >= pos.count) throw new GlbError("an index points past the last vertex");
  }

  const min: [number, number, number] = [Infinity, Infinity, Infinity];
  const max: [number, number, number] = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < pos.count; i++) {
    for (let k = 0; k < 3; k++) {
      const v = positions[i * 3 + k] as number;
      if (!Number.isFinite(v)) throw new GlbError("a vertex coordinate is not finite");
      if (v < (min[k] as number)) min[k] = v;
      if (v > (max[k] as number)) max[k] = v;
    }
  }
  return { positions, normals, colors, indices, min, max, extras: json.asset?.extras ?? {} };
}

/** Face normals + smooth vertex normals when the file has none (not expected from this backend, kept for robustness). */
export function computeNormals(mesh: Pick<GlbMesh, "positions" | "indices">): Float32Array {
  const n = new Float32Array(mesh.positions.length);
  const p = mesh.positions;
  for (let t = 0; t < mesh.indices.length; t += 3) {
    const a = (mesh.indices[t] as number) * 3, b = (mesh.indices[t + 1] as number) * 3, c = (mesh.indices[t + 2] as number) * 3;
    const ux = (p[b] as number) - (p[a] as number), uy = (p[b + 1] as number) - (p[a + 1] as number), uz = (p[b + 2] as number) - (p[a + 2] as number);
    const vx = (p[c] as number) - (p[a] as number), vy = (p[c + 1] as number) - (p[a + 1] as number), vz = (p[c + 2] as number) - (p[a + 2] as number);
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    for (const i of [a, b, c]) { n[i] = (n[i] as number) + nx; n[i + 1] = (n[i + 1] as number) + ny; n[i + 2] = (n[i + 2] as number) + nz; }
  }
  for (let i = 0; i < n.length; i += 3) {
    const l = Math.hypot(n[i] as number, n[i + 1] as number, n[i + 2] as number) || 1;
    n[i] = (n[i] as number) / l; n[i + 1] = (n[i + 1] as number) / l; n[i + 2] = (n[i + 2] as number) / l;
  }
  return n;
}
