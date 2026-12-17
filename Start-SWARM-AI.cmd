@echo off
cd /d "%~dp0"
".runtime\Scripts\python.exe" setup_ai.py
if errorlevel 1 pause
