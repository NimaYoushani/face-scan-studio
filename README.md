<p align="center">
  <img src="https://capsule-render.vercel.app/api?type=waving&color=0:111827,55:164E63,100:06B6D4&height=180&section=header&text=FaceScan%20Studio&fontSize=42&fontColor=FFFFFF&fontAlignY=38&desc=Guided%203D%20Face%20Scanning%20Demo&descAlignY=60&descSize=16" alt="FaceScan Studio banner" width="100%" />
</p>
<p align="center">
  <img src="https://img.shields.io/badge/Python-Backend-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/React-Frontend-61DAFB?style=for-the-badge&logo=react&logoColor=black" alt="React" />
  <img src="https://img.shields.io/badge/TypeScript-UI-3178C6?style=for-the-badge&logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/Status-MVP%20Demo-0F766E?style=for-the-badge" alt="MVP demo" />
</p>

# FaceScan Studio

**A guided 3D face-scanning prototype that connects a phone camera to a PC processing service over a local network.**

The phone acts as the camera, the computer processes the stream, and a live dashboard guides the scan and presents the resulting 3D face mesh and measurements.

<p align="center">
  <img src="docs/screenshots/live-scan.png" alt="FaceScan Studio live scanning interface" width="48%" />
  <img src="docs/screenshots/results.png" alt="FaceScan Studio scan results" width="48%" />
</p>

## ✨ What it includes

- **Guided scanning:** step-by-step capture flow with frame-quality checks.
- **Live communication:** scan guidance and updates streamed through WebSockets.
- **3D results:** face mesh, relative measurements, and a PDF report.
- **Structured exports:** schema-validated export package.
- **Device pairing:** phone pairing by code, an admin key, and an HTTPS helper for camera access.

## 🧱 Technology

| Area | Tools |
|---|---|
| Backend | Python, Starlette, WebSocket |
| Face landmarks | MediaPipe Face Landmarker |
| Data and validation | SQLite, JSON Schema |
| Frontend | React, TypeScript |

## 🚀 Run the synthetic demo

You can explore the application without a phone or physical camera by using the synthetic provider.

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
python scripts/run_server.py --provider synthetic --open
```

Run the command from the repository root. The **scripts/run_server.py** entry point opens the local demo in your browser when supported.

## 📚 Documentation

- [Full Persian documentation](README_FA.md)
- [Live scan screenshot](docs/screenshots/live-scan.png)
- [Results screenshot](docs/screenshots/results.png)

## ⚠️ Project status and limitations

This repository is an **MVP prototype**. The synthetic demo is available for exploration, but the workflow has not yet been validated on real devices or real faces. It is **not a medical, diagnostic, identity-verification, or biometric product**. Do not use its measurements for health, clinical, or consequential decisions.

---

<p align="center"><sub>Built for experimentation with real-time computer vision and local-network interfaces.</sub></p>