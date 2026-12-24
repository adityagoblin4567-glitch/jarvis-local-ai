@echo off
setlocal
cd /d "%~dp0"
title Jarvis Local AI - Setup Wizard
echo.
echo  Starting Jarvis Local AI setup wizard...
echo.
where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 setup_wizard.py %*
) else (
    where python >nul 2>&1
    if %ERRORLEVEL% EQU 0 (
        python setup_wizard.py %*
    ) else (
        echo [ERROR] Python 3.11+ was not found on PATH.
        echo Install Python from https://www.python.org/downloads/ and check "Add python.exe to PATH".
        pause
        exit /b 1
    )
)
echo.
pause
