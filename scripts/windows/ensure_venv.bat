@echo off
setlocal

cd /d "%~dp0\..\.."

if exist ".venv\Scripts\python.exe" (
  exit /b 0
)

echo.
echo Creating .venv virtual environment.

where py >nul 2>nul
if "%ERRORLEVEL%"=="0" (
  py -3.11 -m venv .venv
  if "%ERRORLEVEL%"=="0" exit /b 0
)

where python >nul 2>nul
if not "%ERRORLEVEL%"=="0" (
  echo Python executable was not found.
  exit /b 1
)

python -m venv .venv
exit /b %ERRORLEVEL%
