@echo off
REM Creates the Windows virtual environment (.venv-win) and installs dependencies.
REM Double-click this, or run it from a Command Prompt in this folder.
setlocal
cd /d "%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
if errorlevel 1 (
    echo.
    echo Setup failed. See the messages above.
    pause
    exit /b 1
)

echo.
pause
