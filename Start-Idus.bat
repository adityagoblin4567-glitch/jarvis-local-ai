@echo off
setlocal
cd /d "%~dp0"
title Idus AI - Launcher
if not defined IDUS_PYTHON (
    if exist ".venv\Scripts\python.exe" (
        set "IDUS_PYTHON=%~dp0.venv\Scripts\python.exe"
    ) else if exist "%USERPROFILE%\jev\frida-env\Scripts\python.exe" (
        set "IDUS_PYTHON=%USERPROFILE%\jev\frida-env\Scripts\python.exe"
    )
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_idus_web.ps1" %*
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Idus launcher exited with code %ERRORLEVEL%.
    echo Run Setup-Idus.bat first if you haven't configured Idus yet.
    pause
    exit /b %ERRORLEVEL%
)
