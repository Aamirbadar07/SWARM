@echo off
rem Stops SWARM servers on ports 8765 and 8766 (or the ports given as arguments).
rem Only a process that answers as SWARM on that port is stopped.
setlocal
cd /d "%~dp0"
if not exist ".runtime\Scripts\python.exe" (
  echo SWARM is not set up in this folder, so nothing is running from it.
  pause
  exit /b 0
)
".runtime\Scripts\python.exe" scripts\stop.py %*
pause
