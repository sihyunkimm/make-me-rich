@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"
if "%MMR_MONITOR_INTERVAL%"=="" set "MMR_MONITOR_INTERVAL=60"

call "scripts\windows\ensure_venv.bat"
if errorlevel 1 goto failed

set "PYTHONPATH=src"
echo.
echo Starting Make Me Rich backend worker only.
echo It syncs the account and submits approved orders during each market's open session.
echo For the dashboard, automatic planning, and this worker together, use launch_dashboard.bat.
echo Close this window to stop the backend worker.
echo.
".venv\Scripts\python.exe" scripts\kis_check.py monitor --monitor-interval-seconds "%MMR_MONITOR_INTERVAL%"
goto finished

:failed
echo.
echo Failed to prepare backend worker. Please install Python 3.11 or newer.

:finished
echo.
if "%MMR_NO_PAUSE%"=="" pause
