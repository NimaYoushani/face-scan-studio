@echo off
rem One command for Windows:  start.bat   (options are passed on, e.g.  start.bat --provider synthetic)
rem First run: creates .venv, installs requirements.txt, downloads the MediaPipe model, creates the HTTPS certificate,
rem then starts the server and opens the dashboard in your browser by itself. Later runs only start it.
rem The address to use is  https://localhost:8000/  - never 0.0.0.0, which is only where the server listens.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Creating the virtual environment ^(.venv^) ...
  py -3 -m venv .venv || python -m venv .venv
  if errorlevel 1 ( echo Could not create the virtual environment. Install Python 3.12 or newer from python.org first. & goto :fail )
)
call ".venv\Scripts\activate.bat"

python -c "import starlette, uvicorn, websockets, mediapipe, numpy, jsonschema, pypdf, reportlab, cryptography" 2>nul
if errorlevel 1 (
  echo Installing the requirements ^(needs internet once^) ...
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
  if errorlevel 1 ( echo Installing the requirements failed. & goto :fail )
)

if not exist "backend\models\face_landmarker.task" (
  echo Downloading the MediaPipe Face Landmarker model ...
  python scripts\download_model.py || echo !! The model could not be downloaded. Get face_landmarker.task by hand ^(browser or VPN^) and install it with:  python scripts\download_model.py --file "C:\path\to\face_landmarker.task"   -  or start a demo without it:  start.bat --provider synthetic
)

dir /b "certificates\*-key.pem" >nul 2>&1
if errorlevel 1 (
  echo Creating the HTTPS certificate for the phone ...
  python scripts\make_cert.py || echo !! No certificate was created: the phone camera needs HTTPS. See README, section HTTPS.
)

rem Ask ONCE whether this PC's browser should trust that certificate (removes "Your connection is not private").
if exist "certificates\facescan-ca.crt" if not exist "certificates\.trust-asked" (
  call "%~dp0trust-certificate.bat" /quiet
  echo asked> "certificates\.trust-asked"
)

echo.
echo Starting the server. Your browser opens by itself as soon as it is ready.
echo The address to open is printed below in the READY box ^(it starts with https://localhost^).
python scripts\run_server.py --open %*
set "CODE=%errorlevel%"
if "%CODE%"=="0" goto :done
echo.
echo The server stopped with an error ^(code %CODE%^). Read the messages above.
pause
:done
endlocal & exit /b %CODE%

:fail
echo.
echo Start-up stopped because of the problem above. Fix it, then run start.bat again.
pause
endlocal & exit /b 1
