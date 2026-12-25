/**
 * Software renderer on a 2D canvas: works everywhere (no WebGL), is deterministic and is what the automated browser
 * test checks. Painter's algorithm over ~850 triangles with flat Lambert shading; wireframe and point modes.
 */
import type { GlbMesh } from "../services/glb";
import { computeNormals } from "../services/glb";
import {
  BASE_COLOR, DEFAULT_VIEW, FOV_DEG, VIEWER_BACKGROUND, type ViewMode, type ViewState, type ViewerRenderer, meshCenterRadius, toCameraSpace,
} from "./common";

const LIGHT = (() => { const v = [-0.35, 0.45, 0.82]; const l = Math.hypot(v[0] as number, v[1] as number, v[2] as number); return v.map((c) => c / l) as [number, number, number]; })();

export function createCanvas2DRenderer(canvas: HTMLCanvasElement): ViewerRenderer {
  const ctx = canvas.getContext("2d", { alpha: false });
  if (!ctx) throw new Error("2D canvas is not available");
  let mesh: GlbMesh | null = null;
  let normals: Float32Array | null = null;
  let mode: ViewMode = "solid";
  let confidence = true;
  let view: ViewState = { ...DEFAULT_VIEW };
  let cssW = 300, cssH = 300, dpr = 1;
  let raf = 0;
  let disposed = false;

  const schedule = () => {
    if (raf || disposed) return;
    raf = requestAnimationFrame(() => { raf = 0; draw(); });
  };

  function draw() {
    if (!ctx) return;
    const W = Math.round(cssW * dpr), H = Math.round(cssH * dpr);
    if (canvas.width !== W) canvas.width = W;
    if (canvas.height !== H) canvas.height = H;
    ctx.fillStyle = VIEWER_BACKGROUND;
    ctx.fillRect(0, 0, W, H);
    if (!mesh || !normals) return;

    const { center, radius } = meshCenterRadius(mesh);
    const f = 1 / Math.tan((FOV_DEG * Math.PI) / 360);
    const dist = (radius * f) / 0.82 / view.zoom;
    const half = H / 2;
    const n = mesh.positions.length / 3;
    const sx = new Float32Array(n), sy = new Float32Array(n), sz = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const c = toCameraSpace(
        (mesh.positions[i * 3] as number) - center[0], (mesh.positions[i * 3 + 1] as number) - center[1], (mesh.positions[i * 3 + 2] as number) - center[2],
        view.azimuth, view.elevation);
      const depth = Math.max(1e-6, dist - c[2]);
      sx[i] = W / 2 + ((c[0] * f) / depth) * half;
      sy[i] = H / 2 - ((c[1] * f) / depth) * half;
      sz[i] = c[2];
    }

    if (mode === "points") {
      ctx.fillStyle = "rgba(95,179,230,0.95)";
      const r = Math.max(1.2, 1.7 * dpr);
      for (let i = 0; i < n; i++) {
        if (confidence && mesh.colors) ctx.fillStyle = rgb(mesh.colors[i * 3] as number, mesh.colors[i * 3 + 1] as number, mesh.colors[i * 3 + 2] as number);
        ctx.fillRect((sx[i] as number) - r / 2, (sy[i] as number) - r / 2, r, r);
      }
      return;
    }

    const tri = mesh.indices;
    const count = tri.length / 3;
    const order = new Uint32Array(count);
    const depthOf = new Float32Array(count);
    for (let t = 0; t < count; t++) {
      order[t] = t;
      depthOf[t] = ((sz[tri[t * 3] as number] as number) + (sz[tri[t * 3 + 1] as number] as number) + (sz[tri[t * 3 + 2] as number] as number)) / 3;
    }
    order.sort((a, b) => (depthOf[a] as number) - (depthOf[b] as number));          // far -> near

    if (mode === "wire") {
      ctx.strokeStyle = "rgba(95,179,230,0.75)";
      ctx.lineWidth = Math.max(0.6, 0.8 * dpr);
      ctx.beginPath();
      for (let k = 0; k < count; k++) {
        const t = order[k] as number;
        const a = tri[t * 3] as number, b = tri[t * 3 + 1] as number, c = tri[t * 3 + 2] as number;
        ctx.moveTo(sx[a] as number, sy[a] as number); ctx.lineTo(sx[b] as number, sy[b] as number); ctx.lineTo(sx[c] as number, sy[c] as number); ctx.closePath();
      }
      ctx.stroke();
      return;
    }

    ctx.lineJoin = "round";
    ctx.lineWidth = Math.max(0.7, 0.9 * dpr);
    for (let k = 0; k < count; k++) {
      const t = order[k] as number;
      const a = tri[t * 3] as number, b = tri[t * 3 + 1] as number, c = tri[t * 3 + 2] as number;
      // average vertex normal in camera space
      let nx = 0, ny = 0, nz = 0;
      for (const v of [a, b, c]) {
        const cn = toCameraSpace(normals[v * 3] as number, normals[v * 3 + 1] as number, normals[v * 3 + 2] as number, view.azimuth, view.elevation);
        nx += cn[0]; ny += cn[1]; nz += cn[2];
      }
      const nl = Math.hypot(nx, ny, nz) || 1;
      const lambert = Math.abs((nx * LIGHT[0] + ny * LIGHT[1] + nz * LIGHT[2]) / nl);
      const shade = 0.32 + 0.68 * lambert;
      let r = BASE_COLOR[0], g = BASE_COLOR[1], bl = BASE_COLOR[2];
      if (confidence && mesh.colors) {
        r = ((mesh.colors[a * 3] as number) + (mesh.colors[b * 3] as number) + (mesh.colors[c * 3] as number)) / 3;
        g = ((mesh.colors[a * 3 + 1] as number) + (mesh.colors[b * 3 + 1] as number) + (mesh.colors[c * 3 + 1] as number)) / 3;
        bl = ((mesh.colors[a * 3 + 2] as number) + (mesh.colors[b * 3 + 2] as number) + (mesh.colors[c * 3 + 2] as number)) / 3;
      }
      const col = rgb(r * shade, g * shade, bl * shade);
      ctx.fillStyle = col;
      ctx.strokeStyle = col;                                    // same colour: hides the hairline seams between triangles
      ctx.beginPath();
      ctx.moveTo(sx[a] as number, sy[a] as number); ctx.lineTo(sx[b] as number, sy[b] as number); ctx.lineTo(sx[c] as number, sy[c] as number); ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }
  }

  return {
    kind: "canvas2d",
    setMesh(m) { mesh = m; normals = m.normals ?? computeNormals(m); schedule(); },
    setMode(m) { mode = m; schedule(); },
    setConfidenceColors(on) { confidence = on; schedule(); },
    setView(v) { view = v; schedule(); },
    resize(w, h, d) { cssW = Math.max(1, w); cssH = Math.max(1, h); dpr = d; schedule(); },
    dispose() { disposed = true; if (raf) cancelAnimationFrame(raf); mesh = null; normals = null; },
  };
}

function rgb(r: number, g: number, b: number): string {
  const c = (v: number) => Math.max(0, Math.min(255, Math.round(v * 255)));
  return `rgb(${c(r)},${c(g)},${c(b)})`;
}
