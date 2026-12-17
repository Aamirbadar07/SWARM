@echo off
set PORT=8770
set SWARM_MODE=auto
set SWARM_ALLOW_OPENROUTER=yes
set SWARM_ALLOW_MODEL=no
set SWARM_ALLOW_NVIDIA=no
cd /d "%~dp0"
if not exist ".runtime\Scripts\python.exe" (
 echo Missing the runtime. Extract all of SWARM-Windows.zip first.
 pause
 exit /b 1
)
".runtime\Scripts\python.exe" desktop.py
if errorlevel 1 pause
