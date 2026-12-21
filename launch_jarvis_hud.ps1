$ErrorActionPreference = "SilentlyContinue"
$jarvisDir = "C:\Users\HP\jarvis"
$logsDir   = Join-Path $jarvisDir "logs"
$py        = "C:\Users\HP\jev\frida-env\Scripts\python.exe"
$hudUrl    = "http://127.0.0.1:8095/hud"
$healthUrl = "http://127.0.0.1:8095/health"
New-Item -ItemType Directory -Path $logsDir -Force | Out-Null

# Bring HUD to front if already open
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinFocus {
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
}
"@
$existingHud = Get-Process -ErrorAction SilentlyContinue | Where-Object {
    $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -like "*JARVIS // HOLOGRAM*"
} | Select-Object -First 1

if ($existingHud) {
    [WinFocus]::ShowWindow($existingHud.MainWindowHandle, 9) | Out-Null
    [WinFocus]::SetForegroundWindow($existingHud.MainWindowHandle) | Out-Null
    exit 0
}

function Test-JarvisApi {
    try {
        $r = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        return ($r.status -eq "ok")
    } catch { return $false }
}

# Start jarvis_api.py (:8095) and llama (:8080) if offline
if (-not (Test-JarvisApi)) {
    $apiRunning = Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match "python" -and $_.CommandLine -match "jarvis_api\.py"
    }
    if (-not $apiRunning) {
        Start-Process -FilePath $py `
            -ArgumentList @("-u", (Join-Path $jarvisDir "jarvis_api.py")) `
            -WorkingDirectory $jarvisDir `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $logsDir "jarvis_api.out.log") `
            -RedirectStandardError (Join-Path $logsDir "jarvis_api.err.log")
    }

    $llamaRunning = Get-CimInstance Win32_Process | Where-Object { $_.Name -match "^llama" }
    $llamaScript  = Join-Path $jarvisDir "start_llama.ps1"
    if (-not $llamaRunning -and (Test-Path $llamaScript)) {
        Start-Process "powershell.exe" -WindowStyle Hidden `
            -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", $llamaScript)
    }

    for ($i = 0; $i -lt 35; $i++) {
        if (Test-JarvisApi) { break }
        Start-Sleep -Seconds 1
    }
}

# Start lean WebSocket bridge (:8765) if not already running
$bridgeRunning = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match "python" -and $_.CommandLine -match "jarvis_bridge\.py"
}
if (-not $bridgeRunning -and (Test-Path (Join-Path $jarvisDir "jarvis_bridge.py"))) {
    Start-Process -FilePath $py `
        -ArgumentList @("-u", (Join-Path $jarvisDir "jarvis_bridge.py")) `
        -WorkingDirectory $jarvisDir `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logsDir "jarvis_bridge.out.log") `
        -RedirectStandardError (Join-Path $logsDir "jarvis_bridge.err.log")
}

# Open Hologram HUD in a clean frameless app window
$brave = @(
    "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
    "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
$edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"

if ($brave) {
    Start-Process -FilePath $brave -ArgumentList @("--app=$hudUrl", "--window-size=1280,760")
} elseif (Test-Path $edge) {
    Start-Process -FilePath $edge -ArgumentList @("--app=$hudUrl", "--window-size=1280,760")
} else {
    Start-Process $hudUrl
}
