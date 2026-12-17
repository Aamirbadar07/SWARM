@echo off
rem Optional: opens a private window for AI provider keys, then serves on port 8766.
rem Keys stay in memory for this session only.
setlocal
cd /d "%~dp0"
".runtime\Scripts\python.exe" -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  call "%~dp0SETUP-SWARM.cmd" --no-pause || goto :fail
)
".runtime\Scripts\python.exe" setup_ai.py
if errorlevel 1 goto :fail
exit /b 0

:fail
echo.
echo SWARM AI session did not start. See docs\TROUBLESHOOTING.md.
pause
exit /b 1
