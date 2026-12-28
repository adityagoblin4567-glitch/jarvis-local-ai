Write-Host "[Idus Mode] Clearing any existing/duplicate Idus processes..."
$pattern = "idus_api\.py|idus_upgrades_server\.py|idus_bridge\.py|idus_tray\.py|idus_wake_oww\.py"
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match $pattern } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "  Stopped PID $($_.ProcessId)"
    }

Start-Sleep -Seconds 1
$startScript = Join-Path $PSScriptRoot "start_idus_web.ps1"
if (Test-Path $startScript) {
    Write-Host "[Idus Mode] Launching start_idus_web.ps1..."
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $startScript
} else {
    Write-Host "[!] start_idus_web.ps1 not found — check $PSScriptRoot"
}
