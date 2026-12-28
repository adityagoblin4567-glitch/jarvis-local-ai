@echo off
setlocal
cd /d "%~dp0"
title Idus AI - Stop
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_jarvis_web.ps1" %*
echo.
pause
