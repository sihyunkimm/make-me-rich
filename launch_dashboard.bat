@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"
if "%MMR_HOST%"=="" set "MMR_HOST=127.0.0.1"
if "%MMR_PORT%"=="" set "MMR_PORT=8765"

call "scripts\windows\ensure_venv.bat"
if errorlevel 1 goto failed

set "PYTHONPATH=src"
start "Make Me Rich browser opener" powershell -NoProfile -ExecutionPolicy Bypass -Command "$uri = 'http://%MMR_HOST%:%MMR_PORT%/'; for ($i = 0; $i -lt 30; $i++) { try { $client = [Net.Sockets.TcpClient]::new(); $async = $client.BeginConnect('%MMR_HOST%', %MMR_PORT%, $null, $null); if ($async.AsyncWaitHandle.WaitOne(500)) { $client.EndConnect($async); $client.Close(); Start-Process $uri; exit 0 }; $client.Close() } catch { Start-Sleep -Milliseconds 500 } }; Start-Process $uri"

echo.
echo Starting Make Me Rich dashboard.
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
