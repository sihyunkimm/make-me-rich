@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"
if "%MMR_HOST%"=="" set "MMR_HOST=127.0.0.1"
if "%MMR_PORT%"=="" set "MMR_PORT=8765"

call "scripts\windows\ensure_venv.bat"
if errorlevel 1 goto failed

set "PYTHONPATH=src"

echo.
echo Starting Make Me Rich.
echo Dashboard and order monitoring start together in this one program.
echo.
echo Close this window to stop the dashboard and order monitoring.
echo.
".venv\Scripts\python.exe" scripts\launch_app.py run --host "%MMR_HOST%" --port "%MMR_PORT%"
goto finished

:failed
echo.
echo Failed to prepare launch. Please install Python 3.11 or newer.

:finished
echo.
if "%MMR_NO_PAUSE%"=="" pause
