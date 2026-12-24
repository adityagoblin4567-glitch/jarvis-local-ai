@echo off
setlocal
cd /d "%~dp0"
title Jarvis Local AI - Launcher
if exist ".venv\Scripts\python.exe" (
    if not defined JARVIS_PYTHON set "JARVIS_PYTHON=%~dp0.venv\Scripts\python.exe"
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_jarvis_web.ps1" %*
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Jarvis launcher exited with code %ERRORLEVEL%.
    echo Run Setup-Jarvis.bat first if you haven't configured Jarvis yet.
    pause
    exit /b %ERRORLEVEL%
)
