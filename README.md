# FaceScan Studio

Guided 3D face scanning over the local network: a phone acts as the camera, a PC processes the stream and a dashboard shows live guidance, a 3D face mesh and exportable measurements.

![Scan results](docs/screenshots/results.png)
![Live scan](docs/screenshots/live-scan.png)

**Stack:** Python, Starlette, WebSocket, MediaPipe Face Landmarker, SQLite, JSON Schema · React, TypeScript

## Highlights
- Step-by-step scan guidance with frame quality checks, streamed live over WebSocket
- 3D face model, relative measurements, PDF report and schema-validated export package
- Admin key, phone pairing by code, HTTPS helper for the phone camera
- 505 automated tests plus a browser end-to-end test

## Try it without a phone or camera
```bash
python -m venv .venv && .venv\Scripts\activate      # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python scripts/run_server.py --provider synthetic --open```

**Status:** MVP, verified with a synthetic demo head. Not yet validated on real devices or faces, and not a medical or biometric tool.

Full documentation (Persian): [README_FA.md](README_FA.md)
