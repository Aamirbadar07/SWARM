@echo off
rem One-time setup: creates .runtime and installs pinned packages.
rem Touches nothing outside this folder. Needs internet the first time.
setlocal
cd /d "%~dp0"
echo.
echo === SWARM setup ===

set "PY="
where py >nul 2>nul && py -3.14 -c "import sys" >nul 2>nul && set "PY=py -3.14"
if not defined PY where py >nul 2>nul && py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && python -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=python"
if not defined PY (
  echo [FAIL] Python 3.12 or newer was not found.
  echo        Install Python 3.14 from https://www.python.org/downloads/
  echo        and tick "Add python.exe to PATH", then run this file again.
  goto :fail
)
echo [OK  ] Using %PY%

rem A copied .runtime from another PC points at a Python that is not here. Rebuild it.
if exist ".runtime\Scripts\python.exe" (
  ".runtime\Scripts\python.exe" -c "import sys" >nul 2>nul || (
    echo [WARN] Existing .runtime does not work on this PC. Recreating it.
    rmdir /s /q ".runtime"
  )
)
if not exist ".runtime\Scripts\python.exe" (
  echo Creating the project environment in .runtime ...
  %PY% -m venv .runtime || goto :fail
)
".runtime\Scripts\python.exe" -m pip --version >nul 2>nul || ".runtime\Scripts\python.exe" -m ensurepip --upgrade >nul || goto :fail

echo Installing pinned packages (about 2-4 minutes the first time) ...
".runtime\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.lock
if errorlevel 1 (
  echo [FAIL] Package installation failed. Check your internet connection or proxy,
  echo        then run SETUP-SWARM.cmd again. See docs\TROUBLESHOOTING.md.
  goto :fail
)
if /i "%~1"=="--dev" (
  ".runtime\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements-dev.txt || goto :fail
)

if not exist "frontend\out\index.html" (
  where npm >nul 2>nul || (
    echo [FAIL] The user interface is not built and Node.js is not installed.
    echo        Install Node.js 20.9+ from https://nodejs.org/ or use the release ZIP,
    echo        which already contains the built interface.
    goto :fail
  )
  echo Building the user interface ...
  call npm --prefix frontend ci --no-audit --no-fund || goto :fail
  call npm --prefix frontend run build || goto :fail
)

".runtime\Scripts\python.exe" scripts\doctor.py || goto :fail
echo.
echo Setup complete. Double-click START-SWARM.cmd to open SWARM.
if /i not "%~1"=="--no-pause" pause
exit /b 0

:fail
echo.
echo Setup did not finish. Nothing outside this folder was changed.
if /i not "%~1"=="--no-pause" pause
exit /b 1
