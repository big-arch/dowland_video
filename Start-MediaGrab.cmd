@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Run run.ps1 first.
    pause
    exit /b 1
)
start "" /b ".venv\Scripts\pythonw.exe" -B -m mediagrab
