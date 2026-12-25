"""Version constants shared by the whole platform (single place to bump)."""

APP_NAME = "FaceScan Studio"
APP_VERSION = "0.1.0"

# Output package (ZIP) layout / manifest version.
PACKAGE_VERSION = "1.0"

# WebSocket binary envelope version (see docs/API_CONTRACT.md).
PROTOCOL_VERSION = 1

# Semantic landmark mapping + measurement definitions (change => bump, results stay interpretable).
MAPPING_VERSION = "1.0"
MEASUREMENT_DEFINITION_VERSION = "1.0"

# Version of the consent texts shown on the phone; stored with every scan.
POLICY_VERSION = "2026-11-v1"

# JSON Schema versions of the files inside an export package.
SCHEMA_VERSIONS = {
    "manifest": "1.0",
    "scan": "1.0",
    "landmarks": "1.0",
    "measurements": "1.0",
    "calibration": "1.0",
    "quality": "1.0",
    "training_record": "1.0",
}
