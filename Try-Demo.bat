@echo off
setlocal
cd /d "%~dp0"
title Jarvis Local AI - Interactive Demo
echo.
echo  Starting zero-setup Jarvis HUD Demo (no GPU, API keys, or extra installs needed)...
echo.
where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 run_demo.py %*
) else (
    where python >nul 2>&1
    if %ERRORLEVEL% EQU 0 (
        python run_demo.py %*
    ) else (
        echo [ERROR] Python 3.11+ was not found on PATH.
        pause
        exit /b 1
    )
)
