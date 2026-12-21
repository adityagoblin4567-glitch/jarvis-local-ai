Write-Host "[Jarvis Mode] Clearing any existing/duplicate Jarvis processes..."
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "jarvis_api\.py|jarvis_tray\.py|jarvis_always\.py" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "  Stopped PID $($_.ProcessId)"
    }

Start-Sleep -Seconds 1
if (Test-Path "C:\Users\HP\jarvis\start_jarvis_web.ps1") {
    Write-Host "[Jarvis Mode] Launching start_jarvis_web.ps1..."
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Users\HP\jarvis\start_jarvis_web.ps1"
} else {
    Write-Host "[!] start_jarvis_web.ps1 not found — check C:\Users\HP\jarvis"
}
