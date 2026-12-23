param(
    [switch]$AutoBoot
)

$ErrorActionPreference = "Continue"
$jarvisDir = $PSScriptRoot
$logDir = Join-Path $jarvisDir "logs"
$pythonExe = if ($env:JARVIS_PYTHON) {
    $env:JARVIS_PYTHON
} elseif (Test-Path (Join-Path $jarvisDir ".venv\Scripts\python.exe")) {
    Join-Path $jarvisDir ".venv\Scripts\python.exe"
} else {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) { $pyCmd.Source } else { Join-Path $env:USERPROFILE "jev\frida-env\Scripts\python.exe" }
}
$pythonwExe = Join-Path (Split-Path $pythonExe -Parent) "pythonw.exe"
if (-not (Test-Path $pythonwExe)) { $pythonwExe = $pythonExe }
$trayScript = Join-Path $jarvisDir "jarvis_tray.py"
$webuiDir = if ($env:DATA_DIR) { $env:DATA_DIR } else { Join-Path $env:USERPROFILE ".open-webui" }
$llamaScript = Join-Path $jarvisDir "start_llama.ps1"
$launcherLog = Join-Path $logDir "launcher.log"
$apiPort = if ($env:JARVIS_API_PORT) { [int]$env:JARVIS_API_PORT } else { 8095 }
$upgPort = if ($env:UPGRADES_PORT) { [int]$env:UPGRADES_PORT } else { 8096 }
$wsPort = if ($env:JARVIS_WS_PORT) { [int]$env:JARVIS_WS_PORT } else { 8765 }

New-Item -ItemType Directory -Force -Path $logDir, $webuiDir | Out-Null
$env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:LOCALAPPDATA\Programs\uv;$env:Path"

# Fast-boot flags (skip Ollama polling and update checks without breaking local model cache)
$env:DATA_DIR = $webuiDir
$env:PYTHONUNBUFFERED = "1"
$env:ENABLE_OLLAMA_API = "false"
$env:ENABLE_VERSION_UPDATE_CHECK = "false"
$env:RAG_EMBEDDING_MODEL_AUTO_UPDATE = "false"
Remove-Item Env:OFFLINE_MODE, Env:HF_HUB_OFFLINE, Env:TRANSFORMERS_OFFLINE -ErrorAction SilentlyContinue

function Write-LaunchLog([string]$msg) {
    Add-Content -Path $launcherLog -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | $msg"
}

function Test-PortOpen([int]$port) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect("127.0.0.1", $port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(300, $false)
        if ($ok -and $client.Connected) {
            $client.EndConnect($iar)
            $client.Close()
            return $true
        }
        $client.Close()
    } catch {}
    return $false
}

function Test-PythonScriptRunning([string]$scriptName) {
    $pattern = [regex]::Escape($scriptName)
    $hits = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match $pattern }
    return [bool]$hits
}

function Ensure-TrayRunning {
    if ((Test-Path $trayScript) -and -not (Test-PythonScriptRunning "jarvis_tray.py")) {
        Start-Process $pythonwExe -WindowStyle Hidden `
            -WorkingDirectory $jarvisDir `
            -ArgumentList @($trayScript)
    }
}

function Start-PythonService([string]$scriptName, [int]$port, [string]$logPrefix) {
    $scriptPath = Join-Path $jarvisDir $scriptName
    if (-not (Test-Path $scriptPath)) { return }
    if ($port -gt 0 -and (Test-PortOpen $port)) { return }
    if (Test-PythonScriptRunning $scriptName) { return }
    Write-LaunchLog "Launching $scriptName on port $port..."
    Start-Process $pythonExe -WindowStyle Hidden `
        -WorkingDirectory $jarvisDir `
        -ArgumentList @("-u", $scriptPath) `
        -RedirectStandardOutput (Join-Path $logDir "$logPrefix.out.log") `
        -RedirectStandardError (Join-Path $logDir "$logPrefix.err.log")
}

function Start-Neo4jIfNeeded {
    if (Test-PortOpen 7687) { return }

    $neo4jHome = $env:NEO4J_HOME
    if (-not $neo4jHome) {
        $dbmsRoot = Join-Path $env:USERPROFILE ".Neo4jDesktop2\Data\dbmss"
        if (Test-Path $dbmsRoot) {
            $foundDbms = Get-ChildItem -Path $dbmsRoot -Directory -Filter "dbms-*" -ErrorAction SilentlyContinue |
                Where-Object { Test-Path (Join-Path $_.FullName "bin\neo4j.bat") } |
                Sort-Object LastWriteTime -Descending |
                Select-Object -First 1
            if ($foundDbms) { $neo4jHome = $foundDbms.FullName }
        }
    }

    $neo4jJavaHome = $env:NEO4J_JAVA_HOME
    if (-not $neo4jJavaHome) {
        $runtimeRoots = @(
            (Join-Path $env:USERPROFILE ".Neo4jDesktop2\Cache\runtime"),
            (Join-Path $env:LOCALAPPDATA "Programs\Neo4j Desktop 2\resources\offline\runtime")
        )
        foreach ($rtRoot in $runtimeRoots) {
            if (Test-Path $rtRoot) {
                $foundJava = Get-ChildItem -Path $rtRoot -Directory -ErrorAction SilentlyContinue |
                    Where-Object { $_.Name -match "zulu(25|21)" -and (Test-Path (Join-Path $_.FullName "bin\java.exe")) } |
                    Sort-Object Name -Descending |
                    Select-Object -First 1
                if ($foundJava) {
                    $neo4jJavaHome = $foundJava.FullName
                    break
                }
            }
        }
    }

    if ($neo4jHome -and $neo4jJavaHome -and (Test-Path (Join-Path $neo4jHome "bin\neo4j.bat"))) {
        $env:NEO4J_HOME = $neo4jHome
        $env:JAVA_HOME = $neo4jJavaHome
        $env:NEO4J_ACCEPT_LICENSE_AGREEMENT = "yes"
        $env:Path = "$(Join-Path $neo4jJavaHome 'bin');$env:Path"

        Write-LaunchLog "Stage 2: Launching Neo4j silently on 7687..."
        Start-Process "cmd.exe" -WindowStyle Hidden `
            -WorkingDirectory $neo4jHome `
            -ArgumentList @("/c", (Join-Path $neo4jHome "bin\neo4j.bat"), "console") `
            -RedirectStandardOutput (Join-Path $logDir "neo4j.out.log") `
            -RedirectStandardError (Join-Path $logDir "neo4j.err.log")
    } else {
        Write-LaunchLog "Neo4j DBMS or Java 21/25 runtime not found; continuing with SQLite memory only."
    }
}

function Start-LlamaIfNeeded {
    if (-not (Test-PortOpen 8080) -and (Test-Path $llamaScript)) {
        $hasCmd = (Get-Content $llamaScript | Where-Object { $_ -and $_ -notmatch "^\s*#" }).Count -gt 0
        if ($hasCmd) {
            Write-LaunchLog "Stage 2: Launching MiniCPM-o llama server on 8080..."
            Start-Process powershell.exe -WindowStyle Hidden `
                -WorkingDirectory $jarvisDir `
                -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $llamaScript) `
                -RedirectStandardOutput (Join-Path $logDir "llama.out.log") `
                -RedirectStandardError (Join-Path $logDir "llama.err.log")
        }
    }
}

$wshell = New-Object -ComObject WScript.Shell
$sw = [System.Diagnostics.Stopwatch]::StartNew()

Ensure-TrayRunning

if ((Test-PortOpen 3000) -and (Test-PortOpen $apiPort) -and (Test-PortOpen $upgPort) -and (Test-PortOpen $wsPort)) {
    Start-LlamaIfNeeded
    Start-Neo4jIfNeeded
    Write-LaunchLog "Already running; opening browser immediately."
    Start-Process "http://127.0.0.1:3000"
    exit 0
}

$createdNew = $false
$mutex = New-Object System.Threading.Mutex($false, "JarvisWebStartupMutex")
try {
    $createdNew = $mutex.WaitOne(0, $false)
} catch [System.Threading.AbandonedMutexException] {
    $createdNew = $true
}
if (-not $createdNew) {
    Write-LaunchLog "Startup already in progress; ignoring duplicate trigger."
    if (-not $AutoBoot) {
        $wshell.Popup("Jarvis is already starting in the background. Browser will open automatically.", 3, "Jarvis", 64) | Out-Null
    }
    exit 0
}

try {
    $modeLabel = if ($AutoBoot) { "AutoBoot login start" } else { "Manual start" }
    Write-LaunchLog "$modeLabel initiated (python=$pythonExe)."

    if ($AutoBoot) {
        $onAC = $true
        try {
            Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
            $onAC = ([System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus -eq 'Online')
        } catch {}
        $bootDelay = if ($onAC) { 5 } else { 12 }
        Write-LaunchLog "AutoBoot pacing: waiting ${bootDelay}s (onAC=$onAC)..."
        Start-Sleep -Seconds $bootDelay
    } else {
        Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
            "-NoProfile", "-Command",
            "(New-Object -ComObject WScript.Shell).Popup('Starting Jarvis in the background...', 2, 'Jarvis', 64) | Out-Null"
        )
    }

    # STAGE 1: Start Open WebUI (3000) and Jarvis APIs (8095, 8096, 8765) FIRST with full SSD bandwidth
    if (-not (Test-PortOpen 3000)) {
        $openWebuiExe = Join-Path $env:USERPROFILE ".local\bin\open-webui.exe"
        if (-not (Test-Path $openWebuiExe)) {
            $cmd = Get-Command open-webui -ErrorAction SilentlyContinue
            if ($cmd) { $openWebuiExe = $cmd.Source }
        }
        if ($openWebuiExe -and (Test-Path $openWebuiExe)) {
            Write-LaunchLog "Stage 1: Launching open-webui.exe on 3000..."
            Start-Process $openWebuiExe -WindowStyle Hidden `
                -WorkingDirectory $webuiDir `
                -ArgumentList @("serve", "--host", "127.0.0.1", "--port", "3000") `
                -RedirectStandardOutput (Join-Path $logDir "open_webui.out.log") `
                -RedirectStandardError (Join-Path $logDir "open_webui.err.log")
        } else {
            $uvxCmd = Get-Command uvx -ErrorAction SilentlyContinue
            if ($uvxCmd) {
                Write-LaunchLog "Stage 1: Launching uvx open-webui on 3000..."
                Start-Process $uvxCmd.Source -WindowStyle Hidden `
                    -WorkingDirectory $webuiDir `
                    -ArgumentList @("--python", "3.12", "open-webui", "serve", "--host", "127.0.0.1", "--port", "3000") `
                    -RedirectStandardOutput (Join-Path $logDir "open_webui.out.log") `
                    -RedirectStandardError (Join-Path $logDir "open_webui.err.log")
            } else {
                Write-LaunchLog "Neither open-webui.exe nor uvx found on PATH; skipping Open WebUI launch."
            }
        }
    }

    Start-PythonService "jarvis_api.py" $apiPort "jarvis_api"
    Start-PythonService "jarvis_upgrades_server.py" $upgPort "jarvis_upgrades"
    Start-PythonService "jarvis_bridge.py" $wsPort "jarvis_bridge"

    # Wait up to 90s for Stage 1 (WebUI + Core API) without SSD contention from llama/Neo4j
    $stage1Ready = $false
    for ($i = 0; $i -lt 90; $i++) {
        if ((Test-PortOpen 3000) -and (Test-PortOpen $apiPort)) {
            $stage1Ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }

    $s1Elapsed = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    if ($stage1Ready) {
        Write-LaunchLog "Stage 1 ready in ${s1Elapsed}s ($modeLabel); opening browser."
        Start-Process "http://127.0.0.1:3000"
    } else {
        $p3000 = Test-PortOpen 3000
        $pApi = Test-PortOpen $apiPort
        Write-LaunchLog "Stage 1 partial/timeout after ${s1Elapsed}s ($modeLabel): 3000=$p3000, $apiPort=$pApi"
    }

    # STAGE 2: Now launch MiniCPM-o (8080) and Neo4j (7687) cleanly without starving UI startup
    Start-LlamaIfNeeded
    Start-Neo4jIfNeeded
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
