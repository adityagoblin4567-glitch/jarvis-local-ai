function Get-FreeGB {
    $os = Get-CimInstance Win32_OperatingSystem
    return [math]::Round($os.FreePhysicalMemory / 1MB, 2)
}

$before = Get-FreeGB
Write-Host "[Valo Mode] Free RAM before: $before GB"

# Stop all Jarvis Python processes (leaves unrelated Python work untouched)
$pattern = "jarvis_api\.py|jarvis_upgrades_server\.py|jarvis_bridge\.py|jarvis_tray\.py|jarvis_wake_oww\.py|open-webui"
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match $pattern } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "  Stopped $($_.Name) (PID $($_.ProcessId))"
    }

# Stop llama-server / llama.cpp if running
Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.ProcessName -match "^llama" } |
    ForEach-Object {
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
        Write-Host "  Stopped $($_.ProcessName) (PID $($_.Id))"
    }

# Stop Neo4j Java process only (leaves any other Java app alone)
Get-CimInstance Win32_Process -Filter "Name='java.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "neo4j" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "  Stopped Neo4j java.exe (PID $($_.ProcessId))"
    }

# Optional comma-separated list from JARVIS_GAMING_CLOSE_APPS env var
$defaultBgApps = @("Overwolf", "OverwolfLauncher", "OverwolfBrowser", "ollama", "ollama app")
$bgApps = if ($env:JARVIS_GAMING_CLOSE_APPS) {
    $env:JARVIS_GAMING_CLOSE_APPS.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ }
} else {
    $defaultBgApps
}
foreach ($app in $bgApps) {
    Get-Process -Name $app -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
        Write-Host "  Closed $($_.ProcessName) (PID $($_.Id))"
    }
}

Start-Sleep -Seconds 2
$after = Get-FreeGB
$gained = [math]::Round($after - $before, 2)
Write-Host "[Valo Mode] Free RAM after : $after GB (reclaimed ~$gained GB)"
