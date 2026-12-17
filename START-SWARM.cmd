@echo off
rem Start SWARM in offline local mode and open it in the browser.
rem Set PORT before running to use another port, e.g.  set PORT=8775
setlocal
cd /d "%~dp0"
if not defined PORT set "PORT=8765"

".runtime\Scripts\python.exe" -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo First run: installing SWARM. This needs internet once and takes 2-4 minutes.
  call "%~dp0SETUP-SWARM.cmd" --no-pause || goto :fail
)

".runtime\Scripts\python.exe" scripts\doctor.py >"%TEMP%\swarm-doctor.txt" 2>&1
if errorlevel 1 (
  type "%TEMP%\swarm-doctor.txt"
  goto :fail
)

".runtime\Scripts\python.exe" desktop.py
if errorlevel 1 (
  echo.
  echo SWARM has stopped. If you did not stop it, read the messages above or docs\TROUBLESHOOTING.md.
  pause
  exit /b 1
)
exit /b 0

:fail
echo.
echo SWARM did not start. Read the messages above or docs\TROUBLESHOOTING.md.
pause
exit /b 1
