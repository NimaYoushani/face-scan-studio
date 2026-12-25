/**
 * Types of the REST / WebSocket contract (see docs/API_CONTRACT.md and docs/DATA_DICTIONARY.md).
 * Hand-written to mirror the backend; the JSON Schemas in /schemas describe the stored files.
 */

export type ScanStatus =
  | "waiting_for_camera" | "scanning" | "processing"
  | "completed" | "interrupted" | "failed" | "cancelled" | "expired";

export const ACTIVE_STATUSES: readonly ScanStatus[] = ["waiting_for_camera", "scanning", "processing"];
export const isActive = (s: ScanStatus): boolean => ACTIVE_STATUSES.includes(s);

export type CalibrationProvider = "none" | "iris_prior";
/** `validated_metric` is reserved: nothing in this MVP can produce it (no reference-based validation yet). */
export type CalibrationStatus = "not_calibrated" | "metric_estimated" | "validated_metric";
export type QualityStatus = "acceptable" | "limited" | "insufficient";

export interface ApiErrorBody { error: { code: string; message: string; detail?: string } }

export interface Consent {
  processing: boolean;
  store_frames: boolean;
  training_export: boolean;
  cloud_sync: false;
  policy_version: string;
  granted_at: string | null;
}

export interface DeviceInfo {
  kind: string;
  user_agent_summary: string;
  facing_mode: "user" | "environment" | null;
  requested: { resolution: string | null; fps: number | null; encoding: string; jpeg_quality: number | null };
  actual: { width: number | null; height: number | null; frame_rate: number | null };
}

export interface StoredMetrics {
  frames_received: number;
  frames_processed: number;
  frames_dropped: number;
  frames_rejected_protocol: number;
  frames_face_detected: number;
  frames_eligible: number;
  quality_status_histogram: Record<string, number>;
  warning_histogram: Record<string, number>;
  rates: {
    duration_s: number; fps_in_avg: number; fps_processed_avg: number;
    latency_ms_p50: number | null; latency_ms_p95: number | null; inference_ms_avg: number | null;
    drop_ratio: number; max_waiting_observed: number; bytes_total: number; reject_codes: Record<string, number>;
  };
}

export interface GuidanceStage { key: string; status: "pending" | "active" | "done" | "skipped"; required: boolean; hold_required: number }
export interface Guidance {
  phase: string;
  stage_index: number;
  stage_count: number;
  instruction: { code: string; text: string; arrow: "left" | "right" | "up" | "down" | null; target_deg: number | null };
  hint: { code: string; text: string } | null;
  hold: { current: number; required: number };
  acceptable: boolean;
  stages: GuidanceStage[];
  ready_to_finish: boolean;
  finished: boolean;
}

export interface ScanSummary {
  status: string;
  quality_status: QualityStatus;
  calibration_status: CalibrationStatus;
  provider: string;
  synthetic: boolean;
  measurement_status_counts: Record<string, number>;
  selected_frames: number;
  stages_done: string[];
}

export interface ScanLinks {
  landmarks: string; measurements: string; quality: string; calibration: string; model: string;
  model_glb: string; geometry_ply: string; previews: string; export: string;
}

export interface ScanRecord {
  id: string;
  session_id: string;
  status: ScanStatus;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  updated_at: string;
  provider: string | null;
  synthetic: boolean;
  calibration_provider: CalibrationProvider;
  calibration_status: CalibrationStatus | null;
  quality_status: QualityStatus | null;
  has_results: boolean;
  finalize_reason: string | null;
  /** Why the scan ended: completed | stopped_by_user | camera_disconnected | frame_timeout | max_duration | server_shutdown |
   *  inference_failed | server_restarted | cancelled | expired (null while it is still running). */
  end_reason: string | null;
  summary: ScanSummary | null;
  device: DeviceInfo | null;
  metrics: StoredMetrics | null;
  error: { code: string | null; message: string | null } | null;
  consent: Consent | null;
  camera_connected: boolean;
  pairing: { active: boolean; expires_at: string | null };
  live: { guidance: Guidance } | null;
  links: ScanLinks | null;
}

export interface Pairing { session_id: string; token: string; expires_at: string; url: string; qr_png: string }

export interface ServerWarning { code: string; severity: "error" | "warning"; message: string }
export interface CaptureConfig {
  requested_resolution: string; requested_fps: number; send_fps: number; jpeg_quality: number;
  max_in_flight: number; encoding: "jpeg";
}
export interface PhoneLimits { max_frame_bytes: number; min_dimension: number; max_dimension: number; max_text_message_bytes: number }

export interface ServerInfo {
  app: string; version: string; package_version: string; protocol_version: number; policy_version: string; time: string;
  provider: { name: string; ready: boolean; synthetic: boolean; error: string | null; model: { name: string; sha256: string; mediapipe_version: string | null } | null };
  network: { scheme: string; tls: boolean; port: number; lan_addresses: string[]; phone_origin: string };
  defaults: {
    calibration: CalibrationProvider; preview_to_dashboard: boolean; capture: CaptureConfig; limits: PhoneLimits;
    pairing_ttl_s: number; frame_timeout_s: number; max_scan_s: number;
  };
  runtime: Record<string, string | number | null>;
  warnings: ServerWarning[];
}

// ------------------------------------------------------------------------------------------------ live (WebSocket)
export interface Pose { yaw: number; pitch: number; roll: number; unit: "degree" }
export interface FrameQualityPublic { status: "acceptable" | "warning" | "rejected" | "no_face"; warnings: { code: string; severity: "blocking" | "advisory"; message: string }[] }

export interface LiveMetrics {
  elapsed_s: number;
  fps_in: number;
  fps_processed: number;
  latency_ms: { last: number | null; p50: number | null; p95: number | null };
  inference_ms: { last: number | null; avg: number | null; p95: number | null };
  bytes_per_s: number;
  queue: { max_waiting_allowed: number; waiting: number; max_waiting_observed: number };
  totals: {
    frames_received: number; frames_processed: number; frames_dropped: number; frames_rejected_protocol: number;
    frames_face_detected: number; frames_eligible: number; inference_errors: number;
  };
  drop_ratio: number;
}

export interface Overlay { coordinate_space: "image_normalized"; unit: "fraction_of_image"; scale: number; points: number[] }

export interface FrameMessage {
  type: "frame"; scan_id: string; frame_id: number; received_at: string | null; face_detected: boolean; landmark_count: number;
  pose: Pose | null; quality: FrameQualityPublic; latency_ms: number; inference_ms: number;
  image: { width: number; height: number }; overlay: Overlay | null;
}

export type DashboardMessage =
  | { type: "snapshot"; scan: ScanRecord; live: { guidance: Guidance; metrics: LiveMetrics } | null; server_time: string; preview_enabled: boolean }
  | { type: "scan_update"; scan: ScanRecord }
  | { type: "guidance"; scan_id: string; guidance: Guidance }
  | FrameMessage
  | { type: "metrics"; scan_id: string; metrics: LiveMetrics }
  | { type: "error"; code: string; message: string }
  | { type: "pong"; t: number | null; server_time: string };

// ------------------------------------------------------------------------------------------------ phone socket
export type CameraServerMessage =
  | { type: "hello_ack"; protocol: number; scan_id: string; status: ScanStatus; consent: Consent | null; capture: CaptureConfig; limits: PhoneLimits; synthetic: boolean; server_time: string }
  | { type: "scan_started"; scan_id: string; started_at: string; capture: CaptureConfig; limits: PhoneLimits }
  | { type: "ack"; seq: number; frame_id: number; replaced_older: boolean }
  | { type: "frame_result"; seq: number; scan_id: string; frame_id: number; face_detected: boolean; landmark_count: number;
      pose: Pose | null; quality: FrameQualityPublic; latency_ms: number; inference_ms: number; guidance: Guidance }
  | { type: "error"; code: string; message: string; fatal?: boolean; frame_id?: number; seq?: number }
  | { type: "scan_finished"; scan_id: string; status: ScanStatus; reason: string; has_results: boolean; error: { code: string | null; message: string | null } | null }
  | { type: "pong"; t: number | null; server_time: string };

export interface CameraConfigResponse {
  scan_id: string; session_id: string; status: ScanStatus; protocol: number; policy_version: string;
  capture: CaptureConfig; limits: PhoneLimits; synthetic: boolean; consent: Consent | null; websocket: string; expires_at: string | null;
}

// ------------------------------------------------------------------------------------------------ result files
export type MeasurementStatus =
  | "estimated" | "available" | "low_confidence" | "not_calibrated" | "not_visible" | "not_available" | "failed_validation";

export interface Uncertainty { value: number; unit: string; kind: string; basis: string }
export interface Measurement {
  id: string;
  key: string;
  name_fa: string;
  category: string;
  kind: "metric_distance" | "ratio" | "symmetry";
  group: string | null;
  value: number | null;
  unit: "mm" | "ratio";
  status: MeasurementStatus;
  uncertainty?: Uncertainty | null;
  relative?: { value: number; unit: "ratio"; reference: string; uncertainty?: Uncertainty | null } | null;
  confidence: number | null;
  method: string;
  formula: string;
  input_landmark_ids: string[];
  definition_note: string;
  warnings: { code: string; message: string }[];
  definition_version: string;
  coordinate_space: string;
  calibration_profile_id: string | null;
}

export interface MeasurementsDoc {
  schema_version: string;
  definition_version: string;
  coordinate_space: string;
  reference_unit: string;
  calibration_status: CalibrationStatus;
  calibration_profile_id: string | null;
  unit_policy: string;
  disclaimer: string;
  status_counts: Record<string, number>;
  measurements: Measurement[];
}

export interface QualityDimension {
  value: number | null;
  unit: "ratio";
  status: "ok" | "limited" | "poor" | "unknown";
  formula: string;
  raw: Record<string, unknown>;
}

export interface QualityDoc {
  schema_version: string;
  scan_id: string;
  status: QualityStatus;
  status_rule: string;
  dimensions: Record<string, QualityDimension>;
  limitations: { code: string; message: string }[];
  frame_counts: Record<string, number>;
  frame_quality_status_histogram: Record<string, number>;
  frame_warning_histogram: Record<string, number>;
  rates: StoredMetrics["rates"];
  selected_frames: { frame_id: number; stage: string; score: number; pose: Pose }[];
  confidence_definition: Record<string, unknown>;
}

export interface CalibrationDoc {
  schema_version: string;
  profile: {
    id: string; method: CalibrationProvider; status: CalibrationStatus; version: string; experimental: boolean;
    validation_status: "not_validated" | "validated"; validation_report_id: string | null; created_at: string;
    scale: { mm_per_relative_unit: number | null; relative_unit_definition: string; relative_uncertainty_1sigma: number | null } | null;
    parameters: Record<string, unknown>;
    device_profile: Record<string, unknown>;
  };
  limitations: string[];
  warnings: string[];
}

export interface ModelDescription {
  scan_id: string;
  mesh: {
    status: string; vertex_count: number; triangle_count: number; landmark_count: number; coordinate_space: string;
    unit_glb: "m" | "relative_unit"; unit_ply: "mm" | "relative_unit"; metric: boolean; files: { glb: string; ply: string };
  };
  calibration_status: CalibrationStatus;
  approximate: true;
  note: string;
  formats: { glb: string; ply: string };
}

export interface ValidationIssue { severity: "error" | "warning"; code: string; message: string; file?: string | null; path?: string | null }
export interface ExportInfo {
  id: string; scan_id: string; filename: string; size: number; sha256: string; created_at: string;
  contains_frames: boolean; contains_training: boolean; valid: boolean;
  validation: { errors: ValidationIssue[]; warnings: ValidationIssue[]; error_count: number; warning_count: number };
  download_url: string;
}

export const PREVIEW_NAMES = ["front.png", "left.png", "right.png", "landmarks_front.png", "model_3d.png"] as const;
