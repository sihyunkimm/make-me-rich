@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

call "scripts\windows\ensure_venv.bat"
if errorlevel 1 goto failed

set "PYTHONPATH=src"
echo.
echo Running Make Me Rich tests.
echo.
".venv\Scripts\python.exe" -m unittest discover -s tests
set "TEST_EXIT=%ERRORLEVEL%"
if not "%TEST_EXIT%"=="0" goto test_failed

echo.
echo All tests passed.
goto finished

:test_failed
echo.
echo Tests failed: exit code %TEST_EXIT%
goto finished

:failed
set "TEST_EXIT=1"
echo.
echo Failed to prepare tests. Please install Python 3.11 or newer.

:finished
echo.
if "%MMR_NO_PAUSE%"=="" pause
exit /b %TEST_EXIT%
