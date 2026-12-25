#!/usr/bin/env bash
# One command for macOS / Linux:   ./start.sh            (options are passed on, e.g.  ./start.sh --provider synthetic)
# First run: creates .venv, installs requirements.txt, downloads the MediaPipe model, creates the HTTPS certificate,
# then starts the server and opens the dashboard in your browser (when there is a desktop). Later runs only start it.
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ]; then
  echo "Creating the virtual environment (.venv) ..."
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

if ! python -c "import starlette, uvicorn, websockets, mediapipe, numpy, jsonschema, pypdf, reportlab, cryptography" 2>/dev/null; then
  echo "Installing the requirements (needs internet once) ..."
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
fi

if [ ! -f backend/models/face_landmarker.task ]; then
  echo "Downloading the MediaPipe Face Landmarker model ..."
  python scripts/download_model.py || echo "!! The model could not be downloaded. Fetch it by hand (see README, 'Model') or start with:  ./start.sh --provider synthetic"
fi

if ! ls certificates/*-key.pem >/dev/null 2>&1; then
  echo "Creating the HTTPS certificate for the phone ..."
  python scripts/make_cert.py || echo "!! No certificate was created: the phone camera needs HTTPS (see README, 'HTTPS')."
fi

exec python scripts/run_server.py --open "$@"
