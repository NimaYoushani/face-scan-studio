"""Field catalogue input of scripts/gen_data_dictionary.py.

FIELD_FA     Persian definition of every field (merged from the two part files; key syntax in gen_data_dictionary.py).
FIELD_TYPE   type column override for fields whose sample value is `null` / an integer where the real type is wider
             (the committed samples cannot show every alternative).  Same key syntax; the text is used as is.
EXTRA_PATHS  rows that neither the JSON schemas nor the samples contain because the value only exists in some scans
             (interrupted scans, warnings, training records): file -> [(path, types, required, constraints)].
"""
from __future__ import annotations

from data_dictionary_fields_analysis import ANALYSIS_FIELDS
from data_dictionary_fields_package import PACKAGE_FIELDS

EXTRA_FA = {
    "scan.json:^interruption.reason": "دلیل قطع: `camera_disconnected` (اتصال گوشی قطع شد)، `frame_timeout` (بیش از `frame_timeout_s` فریمی نرسید)، "
                                      "`max_duration` (از `max_scan_s` گذشت)، `server_shutdown` (برنامهٔ سرور بسته شد)، "
                                      "`inference_failed` (موتور تحلیل چند بار پیاپی خطا داد).",
    "scan.json:^interruption.at": "زمان قطع (UTC با میلی‌ثانیه و `Z`).",
    "scan.json:^interruption.frames_received": "تعداد فریم‌های دریافت‌شده تا لحظهٔ قطع.",
    "scan.json:^interruption.required_stages_complete": "`true` اگر سه مرحلهٔ اجباری پیش از قطع کامل شده بود؛ در غیر این صورت بسته از نماهای کمتر "
                                                        "ساخته شده و کیفیت حداکثر `limited` است.",
}

FIELD_FA: dict[str, str] = {**PACKAGE_FIELDS, **ANALYSIS_FIELDS, **EXTRA_FA}

_NUM_NULL = "number \\| null"
FIELD_TYPE: dict[str, str] = {
    # scan.json ----------------------------------------------------------------------------------------------------------
    "scan.json:^capture.device.facing_mode": "string \\| null",
    "scan.json:^capture.device.requested.resolution": "string \\| null",
    "scan.json:^capture.device.requested.fps": _NUM_NULL,
    "scan.json:^capture.device.requested.jpeg_quality": _NUM_NULL,
    "scan.json:^capture.device.actual.width": "integer \\| null",
    "scan.json:^capture.device.actual.height": "integer \\| null",
    "scan.json:^capture.device.actual.frame_rate": _NUM_NULL,
    "scan.json:guided_scan.stages[].skip_reason": "string \\| null",
    "scan.json:guided_scan.stages[].target.yaw_range_deg[]": "number",
    "scan.json:guided_scan.stages[].target.pitch_range_deg[]": "number",
    "scan.json:guided_scan.stages[].target.roll_max_deg": "number",
    "scan.json:guided_scan.stages[].target.hint_deg": _NUM_NULL,
    "scan.json:guided_scan.stages[].duration_s": _NUM_NULL,
    "scan.json:guided_scan.stages[].best_score": _NUM_NULL,
    "scan.json:guided_scan.stages[].achieved_pose_deg": "object \\| null",
    "scan.json:selected_frames[].quality.dims.*": _NUM_NULL,
    "scan.json:^consent.items.cloud_sync.granted_at": "null",
    "scan.json:^thresholds.guided.stages[].yaw[]": "number",
    "scan.json:^thresholds.guided.stages[].pitch[]": "number",
    "scan.json:^thresholds.guided.stages[].roll_max": "number",
    "scan.json:^thresholds.guided.stages[].target_hint_deg": _NUM_NULL,
    "scan.json:^thresholds.limits.max_scans_listed": "integer",
    # landmarks.json -----------------------------------------------------------------------------------------------------
    "landmarks.json:^model.file": "string \\| null",
    "landmarks.json:^model.mediapipe_version": "string \\| null",
    "landmarks.json:layers.fused.views[].rms_deviation_to_fused": _NUM_NULL,
    "landmarks.json:layers.fused.views[].rotation_deg": _NUM_NULL,
    "landmarks.json:layers.raw.frames[].received_at": "string \\| null",
    # calibration.json ---------------------------------------------------------------------------------------------------
    "calibration.json:^profile.device_profile.facing_mode": "string \\| null",
    "calibration.json:^profile.device_profile.device": "string \\| null",
    "calibration.json:^profile.device_profile.capture": "object \\| null",
    "calibration.json:^profile.device_profile.capture.width": "integer \\| null",
    "calibration.json:^profile.device_profile.capture.height": "integer \\| null",
    "calibration.json:^profile.device_profile.capture.frame_rate": _NUM_NULL,
    # quality.json -------------------------------------------------------------------------------------------------------
    "quality.json:selected_frames[].quality.dims.*": _NUM_NULL,
    "quality.json:selected_frames[].quality.metrics.*": _NUM_NULL,
    "quality.json:selected_frames[].quality.metrics.num_faces": "integer",
    "quality.json:rates.latency_ms_p50": _NUM_NULL,
    "quality.json:rates.latency_ms_p95": _NUM_NULL,
    "quality.json:fusion_views[].rms_deviation_to_fused": _NUM_NULL,
    "quality.json:fusion_views[].rotation_deg": _NUM_NULL,
    "scan.json:^capture.rates.latency_ms_p50": _NUM_NULL,
    "scan.json:^capture.rates.latency_ms_p95": _NUM_NULL,
}

_ENUM = lambda *v: "enum: " + " \\| ".join(v)          # noqa: E731 - table cell text (pipes escaped for Markdown)

EXTRA_PATHS: dict[str, list[tuple[str, list[str], object, list[str]]]] = {
    "scan.json": [
        ("interruption.reason", ["string"], True,
         [_ENUM("camera_disconnected", "frame_timeout", "max_duration", "server_shutdown", "inference_failed")]),
        ("interruption.at", ["string"], True, []),
        ("interruption.frames_received", ["integer"], True, ["≥ 0"]),
        ("interruption.required_stages_complete", ["boolean"], True, []),
    ],
    "quality.json": [
        ("dimensions.pose_coverage.raw.skipped[]", ["string"], None, []),        # only unfinished / skipping scans have items
        ("dimensions.pose_coverage.raw.pending[]", ["string"], None, []),
        ("selected_frames[].quality.warnings[]", ["object"], None, []),
        ("selected_frames[].quality.warnings[].code", ["string"], True, []),
        ("selected_frames[].quality.warnings[].severity", ["string"], True, [_ENUM("blocking", "advisory")]),
        ("selected_frames[].quality.warnings[].message", ["string"], True, []),
    ],
    "training/training_record.json": [
        ("consent.training_export.granted_at", ["string"], True, []),
        ("consent.training_export.required", ["boolean"], True, ["= false"]),
        ("license.identifier", ["string"], True, []),
        ("license.description", ["string"], True, []),
        ("provenance.model.provider", ["string"], True, []),
        ("provenance.model.name", ["string"], True, []),
        ("provenance.model.file", ["string", "null"], None, []),
        ("provenance.model.sha256", ["string", "null"], None, []),
        ("provenance.model.mediapipe_version", ["string", "null"], None, []),
        ("provenance.model.synthetic", ["boolean"], True, []),
        ("provenance.schema_versions.{key}", ["string"], None, ["pattern ^\\d+\\.\\d+$"]),
    ],
}
