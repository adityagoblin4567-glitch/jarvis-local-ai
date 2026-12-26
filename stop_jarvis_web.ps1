$ErrorActionPreference = "SilentlyContinue"

# Target only Idus/Jarvis-owned Python processes (including upgrades server, bridge, tray, wake word, and Open WebUI)
$scriptPattern = "jarvis_api\.py|jarvis_upgrades_server\.py|jarvis_bridge\.py|jarvis_tray\.py|jarvis_wake_oww\.py|open-webui"
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match $scriptPattern } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force
    }

# Also stop legacy PowerShell wake-word listener (jarvis_wake.ps1) if still running
Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" |
    Where-Object { $_.CommandLine -match "jarvis_wake\.ps1" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force
    }

# Stop llama server processes
Get-Process -Name "llama", "llama-server" | ForEach-Object {
    Stop-Process -Id $_.Id -Force
}

# Request graceful stop for Neo4j Java process (avoid corrupting transaction logs with blind port killing)
Get-CimInstance Win32_Process -Filter "Name='java.exe'" |
    Where-Object { $_.CommandLine -match "neo4j" } |
    ForEach-Object {
        $proc = Get-Process -Id $_.ProcessId
        if ($proc) {
            if (-not $proc.CloseMainWindow()) {
                Start-Sleep -Seconds 2
                Stop-Process -Id $_.ProcessId -Force
            }
        }
    }

(New-Object -ComObject WScript.Shell).Popup("Idus services stopped.", 2, "Idus", 64) | Out-Null
