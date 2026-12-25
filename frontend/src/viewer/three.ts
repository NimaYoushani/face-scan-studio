/**
 * WebGL renderer built on Three.js (loaded lazily - the dashboard works without it).
 * Only the core API is used (no loaders / controls from /examples): the GLB is parsed by our own reader (services/glb.ts)
 * and orbiting is done by the viewer component, so the surface that depends on the Three.js version is small.
 *
 * NOTE: this file could not be executed in the environment where the project was written (no `three` package and no
 * network). It is type-light on purpose; see the README's "what was verified" section.
 */
import type { GlbMesh } from "../services/glb";
import { computeNormals } from "../services/glb";
import {
  BASE_COLOR, DEFAULT_VIEW, FOV_DEG, VIEWER_BACKGROUND, type ViewMode, type ViewState, type ViewerRenderer, cameraPosition, meshCenterRadius,
} from "./common";

export function webglSupported(): boolean {
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  } catch {
    return false;
  }
}

/* eslint-disable @typescript-eslint/no-explicit-any */
export async function createThreeRenderer(canvas: HTMLCanvasElement): Promise<ViewerRenderer> {
  const THREE: any = await import("three");
  const renderer: any = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false, powerPreference: "default" });
  renderer.setClearColor(new THREE.Color(VIEWER_BACKGROUND), 1);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(FOV_DEG, 1, 0.001, 1000);
  scene.add(camera);
  camera.add(new THREE.AmbientLight(0xffffff, 0.9));        // lights ride on the camera: the shading never "turns away"
  const key = new THREE.DirectionalLight(0xffffff, 2.2);
  key.position.set(-0.35, 0.45, 0.82);
  camera.add(key);

  const group = new THREE.Group();
  scene.add(group);

  let geometry: any = null;
  let solid: any = null, wire: any = null, points: any = null;
  let mesh: GlbMesh | null = null;
  let mode: ViewMode = "solid";
  let confidence = true;
  let view: ViewState = { ...DEFAULT_VIEW };
  let disposed = false;
  let raf = 0;

  const schedule = () => {
    if (raf || disposed) return;
    raf = requestAnimationFrame(() => { raf = 0; render(); });
  };

  function disposeObjects() {
    for (const o of [solid, wire, points]) {
      if (!o) continue;
      group.remove(o);
      o.geometry?.dispose?.();
      o.material?.dispose?.();
    }
    geometry?.dispose?.();
    geometry = solid = wire = points = null;
  }

  function applyColors() {
    if (!geometry || !mesh) return;
    const n = mesh.positions.length / 3;
    const colors = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      for (let k = 0; k < 3; k++) colors[i * 3 + k] = confidence && mesh.colors ? (mesh.colors[i * 3 + k] as number) : (BASE_COLOR[k] as number);
    }
    geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    if (geometry.attributes.color) geometry.attributes.color.needsUpdate = true;
  }

  function build() {
    disposeObjects();
    if (!mesh) return;
    geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(mesh.positions, 3));
    geometry.setAttribute("normal", new THREE.BufferAttribute(mesh.normals ?? computeNormals(mesh), 3));
    geometry.setIndex(new THREE.BufferAttribute(mesh.indices, 1));
    applyColors();
    const { center } = meshCenterRadius(mesh);
    group.position.set(-center[0], -center[1], -center[2]);
    solid = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.85, metalness: 0, side: THREE.DoubleSide }));
    wire = new THREE.LineSegments(new THREE.WireframeGeometry(geometry), new THREE.LineBasicMaterial({ color: 0x5fb3e6, transparent: true, opacity: 0.8 }));
    const { radius } = meshCenterRadius(mesh);
    points = new THREE.Points(geometry, new THREE.PointsMaterial({ vertexColors: true, size: radius * 0.018, sizeAttenuation: true }));
    group.add(solid, wire, points);
    syncVisibility();
  }

  function syncVisibility() {
    if (solid) solid.visible = mode === "solid";
    if (wire) wire.visible = mode === "wire";
    if (points) points.visible = mode === "points";
  }

  function render() {
    if (disposed) return;
    if (mesh) {
      const { radius } = meshCenterRadius(mesh);
      const dist = (radius / Math.sin((FOV_DEG * Math.PI) / 360)) * 1.15 / view.zoom;
      const p = cameraPosition(dist, view.azimuth, view.elevation);
      camera.position.set(p[0], p[1], p[2]);
      camera.up.set(0, 1, 0);
      camera.near = Math.max(1e-4, dist - radius * 2);
      camera.far = dist + radius * 4;
      camera.lookAt(0, 0, 0);
      camera.updateProjectionMatrix();
    }
    renderer.render(scene, camera);
  }

  return {
    kind: "three",
    setMesh(m) { mesh = m; build(); schedule(); },
    setMode(m) { mode = m; syncVisibility(); schedule(); },
    setConfidenceColors(on) { confidence = on; applyColors(); schedule(); },
    setView(v) { view = v; schedule(); },
    resize(w, h, dpr) {
      renderer.setPixelRatio(dpr);
      renderer.setSize(Math.max(1, w), Math.max(1, h), false);
      camera.aspect = Math.max(1, w) / Math.max(1, h);
      camera.updateProjectionMatrix();
      schedule();
    },
    dispose() {
      disposed = true;
      if (raf) cancelAnimationFrame(raf);
      disposeObjects();
      renderer.dispose?.();
      renderer.forceContextLoss?.();
    },
  };
}
