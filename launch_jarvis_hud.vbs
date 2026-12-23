Set WshShell = CreateObject("WScript.Shell")
WshShell.Run "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File ""C:\Users\HP\jarvis\launch_jarvis_hud.ps1"" -Mode Fullscreen", 0, False
