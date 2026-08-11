@echo off
REM Launches the Media Duplicate Review tool using the Windows venv.
setlocal
cd /d "%~dp0"

if not exist ".venv-win\Scripts\python.exe" (
    echo The Windows environment is missing. Run setup.bat first.
    pause
    exit /b 1
)

".venv-win\Scripts\python.exe" main.py
if errorlevel 1 pause
