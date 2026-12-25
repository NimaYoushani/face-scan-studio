/**
 * 3D viewer for the approximate face model (GLB).
 *
 * Engine choice: Three.js (WebGL) when the browser has WebGL and the `three` package is part of the build; otherwise the
 * Canvas2D software renderer. Both draw the same parsed mesh, with the same orbit camera, so what you see does not
 * depend on the engine. Orbit: drag / arrow keys, zoom: wheel / pinch / + -, reset: double-click / 0.
 */
import { type KeyboardEvent as RKeyEvent, type PointerEvent as RPointerEvent, type WheelEvent as RWheelEvent, useCallback, useEffect, useRef, useState } from "react";
import { api } from "../services/api";
import { GlbError, type GlbMesh, parseGlb } from "../services/glb";
import type { ModelDescription } from "../types/api";
import { createCanvas2DRenderer } from "../viewer/canvas2d";
import {
  DEFAULT_VIEW, PRESETS, type ViewMode, type ViewState, type ViewerRenderer, normaliseView, toCameraSpace,
} from "../viewer/common";
import { Busy, Button, Notice, cx } from "./ui";

type Engine = "probing" | "three" | "canvas2d";

async function loadMesh(scanId: string, signal: AbortSignal): Promise<GlbMesh> {
  const res = await fetch(api.urls.glb(scanId), { credentials: "same-origin", signal, cache: "no-store" });
  if (!res.ok) throw new Error(res.status === 404 ? "مدل سه‌بعدی برای این اسکن ساخته نشده است." : `دریافت مدل ناموفق بود (${res.status}).`);
  return parseGlb(await res.arrayBuffer());
}

/** Small X/Y/Z gizmo drawn from the same camera maths as the renderers: it shows the coordinate convention. */
function AxesGizmo({ view }: { view: ViewState }) {
  const axes: { label: string; v: [number, number, number]; color: string }[] = [
    { label: "X", v: [1, 0, 0], color: "#ff7b72" }, { label: "Y", v: [0, 1, 0], color: "#7ee787" }, { label: "Z", v: [0, 0, 1], color: "#79c0ff" },
  ];
  return (
    <svg width="64" height="64" viewBox="-32 -32 64 64" aria-hidden="true" className="absolute bottom-2 left-2">
      {axes.map((a) => {
        const c = toCameraSpace(a.v[0], a.v[1], a.v[2], view.azimuth, view.elevation);
        return (
          <g key={a.label} opacity={c[2] >= 0 ? 1 : 0.45}>
            <line x1="0" y1="0" x2={c[0] * 22} y2={-c[1] * 22} stroke={a.color} strokeWidth="2.5" strokeLinecap="round" />
            <text x={c[0] * 28} y={-c[1] * 28 + 4} fill={a.color} fontSize="11" fontWeight="700" textAnchor="middle">{a.label}</text>
          </g>
        );
      })}
    </svg>
  );
}

export function Viewer3D({ scanId, model }: { scanId: string; model?: ModelDescription }) {
  const [mesh, setMesh] = useState<GlbMesh | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [engine, setEngine] = useState<Engine>("probing");
  const [engineNote, setEngineNote] = useState<string | null>(null);
  const [mode, setMode] = useState<ViewMode>("solid");
  const [confidence, setConfidence] = useState(true);
  const [view, setViewState] = useState<ViewState>(DEFAULT_VIEW);

  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const rendererRef = useRef<ViewerRenderer | null>(null);
  const viewRef = useRef<ViewState>(DEFAULT_VIEW);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{ dist: number; zoom: number } | null>(null);

  // 1) fetch + parse the GLB
  useEffect(() => {
    const ctl = new AbortController();
    setMesh(null); setLoadError(null);
    loadMesh(scanId, ctl.signal).then(setMesh, (e: unknown) => {
      if (ctl.signal.aborted) return;
      setLoadError(e instanceof GlbError ? `فایل مدل خراب است: ${e.message}` : e instanceof Error ? e.message : "بارگذاری مدل ناموفق بود.");
    });
    return () => ctl.abort();
  }, [scanId]);

  // 2) choose the engine BEFORE a canvas exists (a canvas that failed to get a WebGL context cannot be reused for 2D)
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const mod = await import("../viewer/three");
        if (!mod.webglSupported()) throw new Error("WebGL is not available");
        if (!cancelled) setEngine("three");
      } catch (e) {
        if (!cancelled) {
          setEngine("canvas2d");
          setEngineNote("نمایش با رندر نرم‌افزاری (Canvas2D)؛ WebGL یا بستهٔ three در دسترس نبود.");
        }
      }
    })();
    return () => { cancelled = true; };
  }, []);

  // 3) create the renderer for the current engine
  useEffect(() => {
    if (engine === "probing" || !mesh) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    let disposed = false;
    let created: ViewerRenderer | null = null;
    (async () => {
      try {
        created = engine === "three" ? await (await import("../viewer/three")).createThreeRenderer(canvas) : createCanvas2DRenderer(canvas);
      } catch {
        if (!disposed && engine === "three") { setEngine("canvas2d"); setEngineNote("WebGL ساخته نشد؛ نمایش با رندر نرم‌افزاری (Canvas2D)."); }
        return;
      }
      if (disposed) { created.dispose(); return; }
      rendererRef.current = created;
      const wrap = wrapRef.current as HTMLDivElement;
      const fit = () => created?.resize(wrap.clientWidth, wrap.clientHeight, Math.min(window.devicePixelRatio || 1, 2));
      fit();
      created.setMesh(mesh);
      created.setView(viewRef.current);
      created.setMode(mode);
      created.setConfidenceColors(confidence);
      const ro = new ResizeObserver(fit);
      ro.observe(wrap);
      (created as ViewerRenderer & { _ro?: ResizeObserver })._ro = ro;
    })();
    return () => {
      disposed = true;
      const r = created as (ViewerRenderer & { _ro?: ResizeObserver }) | null;
      r?._ro?.disconnect();
      r?.dispose();
      rendererRef.current = null;
    };
    // mode / confidence are pushed through the effects below; they must not rebuild the renderer
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engine, mesh]);

  useEffect(() => { rendererRef.current?.setMode(mode); }, [mode]);
  useEffect(() => { rendererRef.current?.setConfidenceColors(confidence); }, [confidence]);

  const setView = useCallback((next: ViewState) => {
    const v = normaliseView(next);
    viewRef.current = v;
    setViewState(v);
    rendererRef.current?.setView(v);
  }, []);

  // ---- pointer / keyboard / wheel interaction
  const onPointerDown = (e: RPointerEvent<HTMLDivElement>) => {
    (e.currentTarget as HTMLDivElement).setPointerCapture?.(e.pointerId);
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()] as [{ x: number; y: number }, { x: number; y: number }];
      pinch.current = { dist: Math.hypot(a.x - b.x, a.y - b.y), zoom: viewRef.current.zoom };
    }
  };
  const onPointerMove = (e: RPointerEvent<HTMLDivElement>) => {
    const prev = pointers.current.get(e.pointerId);
    if (!prev) return;
    const cur = { x: e.clientX, y: e.clientY };
    pointers.current.set(e.pointerId, cur);
    if (pointers.current.size === 2 && pinch.current) {
      const [a, b] = [...pointers.current.values()] as [{ x: number; y: number }, { x: number; y: number }];
      const d = Math.hypot(a.x - b.x, a.y - b.y);
      setView({ ...viewRef.current, zoom: pinch.current.zoom * (d / Math.max(1, pinch.current.dist)) });
      return;
    }
    if (pointers.current.size === 1) {
      const v = viewRef.current;
      setView({ ...v, azimuth: v.azimuth - (cur.x - prev.x) * 0.008, elevation: v.elevation + (cur.y - prev.y) * 0.008 });
    }
  };
  const onPointerUp = (e: RPointerEvent<HTMLDivElement>) => {
    pointers.current.delete(e.pointerId);
    if (pointers.current.size < 2) pinch.current = null;
  };
  const onWheel = (e: RWheelEvent<HTMLDivElement>) => {
    setView({ ...viewRef.current, zoom: viewRef.current.zoom * Math.exp(-e.deltaY * 0.0012) });
  };
  const onKeyDown = (e: RKeyEvent<HTMLDivElement>) => {
    const v = viewRef.current;
    const step = 0.12;
    const map: Record<string, ViewState | undefined> = {
      ArrowLeft: { ...v, azimuth: v.azimuth + step }, ArrowRight: { ...v, azimuth: v.azimuth - step },
      ArrowUp: { ...v, elevation: v.elevation - step }, ArrowDown: { ...v, elevation: v.elevation + step },
      "+": { ...v, zoom: v.zoom * 1.15 }, "=": { ...v, zoom: v.zoom * 1.15 }, "-": { ...v, zoom: v.zoom / 1.15 }, "0": DEFAULT_VIEW,
    };
    const next = map[e.key];
    if (next) { e.preventDefault(); setView(next); }
  };

  const unit = mesh?.extras.unit as string | undefined;
  const metric = mesh?.extras.metric === true;

  if (loadError) return <Notice tone="bad" title="مدل سه‌بعدی نمایش داده نمی‌شود">{loadError}</Notice>;

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center gap-2" role="toolbar" aria-label="کنترل‌های نمایشگر سه‌بعدی">
        {PRESETS.map((p) => <Button key={p.id} size="sm" onClick={() => setView(p.view)}>{p.label}</Button>)}
        <span className="mx-1 hidden h-5 w-px bg-rule sm:inline-block" aria-hidden="true" />
        {(["solid", "wire", "points"] as const).map((m) => (
          <Button key={m} size="sm" variant={mode === m ? "primary" : "default"} aria-pressed={mode === m} onClick={() => setMode(m)}>
            {m === "solid" ? "سطح" : m === "wire" ? "مش" : "نقاط"}
          </Button>
        ))}
        <label className="ms-auto flex items-center gap-2 text-sm">
          <input type="checkbox" checked={confidence} onChange={(e) => setConfidence(e.target.checked)} className="h-4 w-4 accent-cyano" />
          رنگ‌آمیزی بر اساس اطمینان نقاط
        </label>
      </div>

      <div
        ref={wrapRef}
        className={cx("relative h-[26rem] w-full touch-none select-none overflow-hidden rounded-sm bg-lens outline-offset-2", "cursor-grab active:cursor-grabbing")}
        tabIndex={0} role="img" aria-label="مدل سه‌بعدی تقریبی چهره؛ با کشیدن بچرخانید، با چرخ ماوس یا نیشگون بزرگ و کوچک کنید"
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
        onWheel={onWheel} onKeyDown={onKeyDown} onDoubleClick={() => setView(DEFAULT_VIEW)}
      >
        {(engine === "probing" || !mesh) && <div className="absolute inset-0 grid place-items-center text-lens-dim"><Busy>در حال ساخت نمایشگر…</Busy></div>}
        {engine !== "probing" && <canvas key={engine} ref={canvasRef} className="block h-full w-full" data-engine={engine} data-testid="viewer-canvas" />}
        <AxesGizmo view={view} />
        <span className="absolute right-2 top-2 rounded-sm bg-black/50 px-2 text-xs text-lens-ink" data-testid="viewer-engine">
          {engine === "three" ? "Three.js · WebGL" : engine === "canvas2d" ? "Canvas2D" : "…"}
        </span>
      </div>

      <div className="text-sm text-ink-2">
        <p>
          <b className="text-ink">مدل تقریبی است</b> و از نقاط چهره ساخته شده؛ اسکن فتوگرامتری یا پزشکی نیست.
          محورها: X به‌سمت چپِ خودِ فرد، Y بالا، Z به‌سمت جلو (دستگاه راست‌گرد، مثل glTF).
          {unit && (metric
            ? <> واحد مدل: متر (تخمینی، از کالیبراسیون آزمایشی).</>
            : <> واحد مدل: <b className="text-ink">نسبی</b> (عرض صورت = ۱)؛ اندازهٔ واقعی ندارد.</>)}
          {model?.mesh && <> · <bdi className="num">{model.mesh.vertex_count}</bdi> رأس · <bdi className="num">{model.mesh.triangle_count}</bdi> مثلث</>}
        </p>
        {confidence && <p className="mt-1">رنگ روشن = نقطهٔ مطمئن؛ نارنجی تا قرمز = اطمینان پایین؛ خاکستری = نامشخص.</p>}
        {engineNote && <p className="mt-1 text-amber">{engineNote}</p>}
      </div>
    </div>
  );
}
