@echo off
setlocal
cd /d "%~dp0"
if not exist ".runtime\Scripts\python.exe" (
  echo Run SETUP-SWARM.cmd first to create the local Python runtime.
  exit /b 1
)
".runtime\Scripts\python.exe" scripts\run_ucp_demo.py %*
