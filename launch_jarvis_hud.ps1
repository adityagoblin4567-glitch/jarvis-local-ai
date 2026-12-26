param(
    [ValidateSet("Fullscreen", "Maximized", "Windowed")]
    [string]$Mode = "Fullscreen",
    [switch]$Briefing,
    [switch]$Lab3D
)

$ErrorActionPreference = "SilentlyContinue"
$jarvisDir = $PSScriptRoot
$logsDir   = Join-Path $jarvisDir "logs"
$py        = if ($env:JARVIS_PYTHON) {
    $env:JARVIS_PYTHON
} elseif (Test-Path (Join-Path $jarvisDir ".venv\Scripts\python.exe")) {
    Join-Path $jarvisDir ".venv\Scripts\python.exe"
} elseif ($env:USERPROFILE -and (Test-Path (Join-Path $env:USERPROFILE "jev\frida-env\Scripts\python.exe"))) {
    Join-Path $env:USERPROFILE "jev\frida-env\Scripts\python.exe"
} else {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $cmd.Source } else { "python" }
}
$healthApi = "http://127.0.0.1:8095/health"
$healthUpg = "http://127.0.0.1:8096/health"
$tsFile    = Join-Path $logsDir "last_hud_launch.txt"
New-Item -ItemType Directory -Path $logsDir -Force | Out-Null

# Build target URL
$hudUrl = "http://127.0.0.1:8095/hud"
$qs = @()
if ($Briefing) { $qs += "briefing=1" }
if ($Lab3D)    { $qs += "lab3d=1" }
if ($qs.Count -gt 0) { $hudUrl += "?" + ($qs -join "&") }

$mutex = New-Object System.Threading.Mutex($false, "Local\JarvisHudLauncherMutex")
$ownsMutex = $false

try {
    try { $ownsMutex = $mutex.WaitOne(0, $false) }
    catch [System.Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { exit 0 }

    Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinFocus {
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
}
"@

    $existingHud = Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $_.MainWindowHandle -ne 0 -and $_.ProcessName -match "^(brave|msedge|chrome)$" -and $_.MainWindowTitle -match "(?:I\.?D\.?U\.?S|J\.?A\.?R\.?V\.?I\.?S)\s*//\s*(HOLOGRAM WORKSPACE|3D HOLOGRAM CO-PILOT)"
    } | Select-Object -First 1

    if ($existingHud) {
        # SW_MAXIMIZE (3) ensures refocus pops up full-size instead of tiny restored window (#16)
        $swCmd = if ($Mode -eq "Windowed") { 9 } else { 3 }
        [WinFocus]::ShowWindow($existingHud.MainWindowHandle, $swCmd) | Out-Null
        [WinFocus]::SetForegroundWindow($existingHud.MainWindowHandle) | Out-Null
        exit 0
    }

    # 5-second debounce while Brave/Edge renders the window (prevents double-open)
    $nowUnix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if (Test-Path $tsFile) {
        $lastUnix = 0L
        [long]::TryParse((Get-Content $tsFile -Raw).Trim(), [ref]$lastUnix) | Out-Null
        if (($nowUnix - $lastUnix) -lt 5) { exit 0 }
    }

    function Test-UrlOk([string]$url) {
        try {
            $r = Invoke-RestMethod -Uri $url -TimeoutSec 2
            return ($r.status -eq "ok" -or $r.ok -eq $true)
        } catch { return $false }
    }

    # 1. Ensure jarvis_api.py (:8095) + llama (:8080)
    if (-not (Test-UrlOk $healthApi)) {
        $apiRunning = Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match "python" -and $_.CommandLine -match "jarvis_api\.py"
        }
        if (-not $apiRunning -and (Test-Path (Join-Path $jarvisDir "jarvis_api.py"))) {
            Start-Process -FilePath $py -ArgumentList @("-u", (Join-Path $jarvisDir "jarvis_api.py")) `
                -WorkingDirectory $jarvisDir -WindowStyle Hidden `
                -RedirectStandardOutput (Join-Path $logsDir "jarvis_api.out.log") `
                -RedirectStandardError  (Join-Path $logsDir "jarvis_api.err.log")
        }
        $llamaRunning = Get-CimInstance Win32_Process | Where-Object { $_.Name -match "^llama" }
        $llamaScript  = Join-Path $jarvisDir "start_llama.ps1"
        if (-not $llamaRunning -and (Test-Path $llamaScript)) {
            Start-Process "powershell.exe" -WindowStyle Hidden `
                -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", $llamaScript)
        }
        for ($i = 0; $i -lt 35; $i++) {
            if (Test-UrlOk $healthApi) { break }
            Start-Sleep -Seconds 1
        }
    }

    # 2. Ensure Phase 1-4 companion microservice (:8096)
    if (-not (Test-UrlOk $healthUpg)) {
        $upgScript = Join-Path $jarvisDir "jarvis_upgrades_server.py"
        $upgRunning = Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match "python" -and $_.CommandLine -match "jarvis_upgrades_server\.py"
        }
        if (-not $upgRunning -and (Test-Path $upgScript)) {
            Start-Process -FilePath $py -ArgumentList @("-u", $upgScript) `
                -WorkingDirectory $jarvisDir -WindowStyle Hidden `
                -RedirectStandardOutput (Join-Path $logsDir "jarvis_upgrades.out.log") `
                -RedirectStandardError  (Join-Path $logsDir "jarvis_upgrades.err.log")
        }
    }

    # 3. Ensure lean WebSocket bridge (:8765)
    $bridgeScript = Join-Path $jarvisDir "jarvis_bridge.py"
    $bridgeRunning = Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match "python" -and $_.CommandLine -match "jarvis_bridge\.py"
    }
    if (-not $bridgeRunning -and (Test-Path $bridgeScript)) {
        Start-Process -FilePath $py -ArgumentList @("-u", $bridgeScript) `
            -WorkingDirectory $jarvisDir -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $logsDir "jarvis_bridge.out.log") `
            -RedirectStandardError  (Join-Path $logsDir "jarvis_bridge.err.log")
    }

    Set-Content -Path $tsFile -Value ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) -Encoding ASCII

    # 4. Launch HUD window in Fullscreen / Maximized mode (#16)
    $brave = @(
        "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    $edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"

    $winArgs = @("--app=$hudUrl")
    if ($Mode -eq "Fullscreen") {
        $winArgs += "--start-fullscreen"
    } elseif ($Mode -eq "Maximized") {
        $winArgs += "--start-maximized"
    } else {
        $winArgs += "--window-size=1280,760"
    }

    if ($brave) {
        Start-Process -FilePath $brave -ArgumentList $winArgs
    } elseif (Test-Path $edge) {
        Start-Process -FilePath $edge -ArgumentList $winArgs
    } else {
        Start-Process $hudUrl
    }
} finally {
    if ($ownsMutex) { try { $mutex.ReleaseMutex() } catch {} }
    $mutex.Dispose()
}
