@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"
if "%MMR_HOST%"=="" set "MMR_HOST=127.0.0.1"
if "%MMR_PORT%"=="" set "MMR_PORT=8765"

call "scripts\windows\ensure_venv.bat"
if errorlevel 1 goto failed

set "PYTHONPATH=src"
if "%MMR_START_BACKEND%"=="" set "MMR_START_BACKEND=1"
if "%MMR_START_BACKEND%"=="1" (
  echo Starting the account background worker too.
  start "Make Me Rich backend" /min "%ComSpec%" /c call "launch_backend.bat"
)
start "Make Me Rich browser opener" ".venv\Scripts\python.exe" scripts\windows\open_dashboard.py "%MMR_HOST%" "%MMR_PORT%"

echo.
echo Starting Make Me Rich dashboard.
echo The background worker is started automatically to keep account data and approved paper orders up to date.
echo If the browser does not open automatically, open this URL:
echo http://%MMR_HOST%:%MMR_PORT%/
echo.
echo Close this window to stop the dashboard server.
echo.
".venv\Scripts\python.exe" scripts\kis_check.py serve --host "%MMR_HOST%" --port "%MMR_PORT%"
goto finished

:failed
echo.
echo Failed to prepare launch. Please install Python 3.11 or newer.

:finished
echo.
if "%MMR_NO_PAUSE%"=="" pause
