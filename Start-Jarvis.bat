@echo off
setlocal
cd /d "%~dp0"
title Idus AI - Launcher
if not defined JARVIS_PYTHON (
    if exist ".venv\Scripts\python.exe" (
        set "JARVIS_PYTHON=%~dp0.venv\Scripts\python.exe"
    ) else if exist "%USERPROFILE%\jev\frida-env\Scripts\python.exe" (
        set "JARVIS_PYTHON=%USERPROFILE%\jev\frida-env\Scripts\python.exe"
    )
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_jarvis_web.ps1" %*
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Idus launcher exited with code %ERRORLEVEL%.
    echo Run Setup-Jarvis.bat first if you haven't configured Idus yet.
    pause
    exit /b %ERRORLEVEL%
)
