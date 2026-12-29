@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
    echo MediaGrab Python environment is missing. See README.md.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -B -m mediagrab.shared
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
