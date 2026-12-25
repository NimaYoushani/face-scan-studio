/** Shared by both renderers (Three.js / Canvas2D): view state, mesh statistics and the orbit maths. */
import type { GlbMesh } from "../services/glb";

export type ViewMode = "solid" | "wire" | "points";

/** Orbit camera. azimuth > 0 moves the camera towards the subject's LEFT (+X); elevation > 0 moves it up. */
export interface ViewState { azimuth: number; elevation: number; zoom: number }

export const DEFAULT_VIEW: ViewState = { azimuth: 0, elevation: 0, zoom: 1 };
export const MAX_ELEVATION = 1.45;
export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 5;
export const FOV_DEG = 35;

export const clamp = (v: number, lo: number, hi: number): number => Math.min(hi, Math.max(lo, v));
export const normaliseView = (v: ViewState): ViewState => ({
  azimuth: Math.atan2(Math.sin(v.azimuth), Math.cos(v.azimuth)),
  elevation: clamp(v.elevation, -MAX_ELEVATION, MAX_ELEVATION),
  zoom: clamp(v.zoom, MIN_ZOOM, MAX_ZOOM),
});

export interface ViewerRenderer {
  readonly kind: "three" | "canvas2d";
  setMesh(mesh: GlbMesh): void;
  setMode(mode: ViewMode): void;
  setConfidenceColors(on: boolean): void;
  setView(view: ViewState): void;
  resize(cssWidth: number, cssHeight: number, dpr: number): void;
  dispose(): void;
}

export const VIEWER_BACKGROUND = "#10181f";
export const BASE_COLOR: [number, number, number] = [0.8, 0.84, 0.87];

export function meshCenterRadius(mesh: Pick<GlbMesh, "min" | "max">): { center: [number, number, number]; radius: number } {
  const center: [number, number, number] = [
    (mesh.min[0] + mesh.max[0]) / 2, (mesh.min[1] + mesh.max[1]) / 2, (mesh.min[2] + mesh.max[2]) / 2,
  ];
  const radius = Math.max(1e-9, Math.hypot(mesh.max[0] - mesh.min[0], mesh.max[1] - mesh.min[1], mesh.max[2] - mesh.min[2]) / 2);
  return { center, radius };
}

/**
 * World point (relative to the model centre) -> camera space. The camera sits at azimuth/elevation looking at the
 * origin; in camera space +x is screen-right, +y is screen-up and +z points TOWARDS the camera.
 * Camera at azimuth 0 / elevation 0 stands on +Z and sees the front of the face with the subject's left on the right.
 */
export function toCameraSpace(x: number, y: number, z: number, azimuth: number, elevation: number): [number, number, number] {
  const ca = Math.cos(azimuth), sa = Math.sin(azimuth), ce = Math.cos(elevation), se = Math.sin(elevation);
  const x1 = x * ca - z * sa;
  const z1 = x * sa + z * ca;
  return [x1, y * ce - z1 * se, y * se + z1 * ce];
}

/** Camera position (relative to the centre) for the Three.js renderer; the inverse of `toCameraSpace`. */
export function cameraPosition(distance: number, azimuth: number, elevation: number): [number, number, number] {
  return [distance * Math.sin(azimuth) * Math.cos(elevation), distance * Math.sin(elevation), distance * Math.cos(azimuth) * Math.cos(elevation)];
}

export const PRESETS: { id: string; label: string; view: ViewState }[] = [
  { id: "front", label: "روبه‌رو", view: { azimuth: 0, elevation: 0, zoom: 1 } },
  { id: "left", label: "سمت چپِ فرد", view: { azimuth: Math.PI / 2, elevation: 0, zoom: 1 } },
  { id: "right", label: "سمت راستِ فرد", view: { azimuth: -Math.PI / 2, elevation: 0, zoom: 1 } },
  { id: "top", label: "از بالا", view: { azimuth: 0, elevation: 1.2, zoom: 1 } },
];
