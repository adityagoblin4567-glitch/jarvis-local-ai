Write-Host "[Jarvis Mode] Clearing any existing/duplicate Jarvis processes..."
$pattern = "jarvis_api\.py|jarvis_upgrades_server\.py|jarvis_bridge\.py|jarvis_tray\.py|jarvis_wake_oww\.py"
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match $pattern } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "  Stopped PID $($_.ProcessId)"
    }

Start-Sleep -Seconds 1
$startScript = Join-Path $PSScriptRoot "start_jarvis_web.ps1"
if (Test-Path $startScript) {
    Write-Host "[Jarvis Mode] Launching start_jarvis_web.ps1..."
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $startScript
} else {
    Write-Host "[!] start_jarvis_web.ps1 not found — check $PSScriptRoot"
}
