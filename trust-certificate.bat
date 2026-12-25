@echo off
rem Makes THIS PC's Chrome and Edge trust the FaceScan Studio certificate, so https://localhost:8000/ opens WITHOUT the
rem "Your connection is not private" warning. Only YOUR Windows user is changed (no administrator rights needed) and
rem Windows asks you to confirm in its own window. Firefox keeps its own list: there, click Advanced, then Accept the Risk, once.
rem To undo it: press Win+R, type certmgr.msc, open Trusted Root Certification Authorities, then Certificates,
rem and delete the entry named "FaceScan Studio local CA".
rem start.bat asks once and calls this file with /quiet (no final "press any key").
setlocal
cd /d "%~dp0"

if not exist "certificates\facescan-ca.crt" (
  echo certificates\facescan-ca.crt does not exist yet. Run start.bat once first.
  goto :end
)

echo.
echo On this PC the browser shows "Your connection is not private" for the dashboard until it trusts the
echo certificate that FaceScan Studio made for itself ^(certificates\facescan-ca.crt^).
echo This adds it to the trusted certificates of YOUR Windows user only. Windows will show a confirmation window.
echo.
choice /c YN /m "Trust the FaceScan Studio certificate on this PC"
if errorlevel 2 goto :end

certutil -user -addstore -f Root "certificates\facescan-ca.crt" >nul
if %errorlevel% neq 0 goto :failed
echo.
echo Done. Close the browser tab and open the dashboard again.
goto :end

:failed
echo.
echo Windows did not add it ^(cancelled?^). Nothing was changed. The dashboard still works: click Advanced, then Continue to localhost.

:end
if /i not "%~1"=="/quiet" pause
endlocal
