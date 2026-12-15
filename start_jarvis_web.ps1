param(
    [switch]$AutoBoot
)

$ErrorActionPreference = "Continue"
$jarvisDir = $PSScriptRoot
$logDir = Join-Path $jarvisDir "logs"
$pythonExe = if ($env:JARVIS_PYTHON) { $env:JARVIS_PYTHON } else { Join-Path $env:USERPROFILE "jev\frida-env\Scripts\python.exe" }
$pythonwExe = Join-Path (Split-Path $pythonExe -Parent) "pythonw.exe"
if (-not (Test-Path $pythonwExe)) { $pythonwExe = $pythonExe }
$trayScript = Join-Path $jarvisDir "jarvis_tray.py"
$webuiDir = Join-Path $env:USERPROFILE ".open-webui"
$llamaScript = Join-Path $jarvisDir "start_llama.ps1"
$launcherLog = Join-Path $logDir "launcher.log"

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

function Ensure-TrayRunning {
    if (Test-Path $trayScript) {
        Start-Process $pythonwExe -WindowStyle Hidden `
            -WorkingDirectory $jarvisDir `
            -ArgumentList @($trayScript)
    }
}

function Start-Neo4jIfNeeded {
    if (Test-PortOpen 7687) {
        return
    }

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

        Write-LaunchLog "Launching Neo4j silently on 7687..."
        Start-Process "cmd.exe" -WindowStyle Hidden `
            -WorkingDirectory $neo4jHome `
            -ArgumentList @("/c", (Join-Path $neo4jHome "bin\neo4j.bat"), "console") `
            -RedirectStandardOutput (Join-Path $logDir "neo4j.out.log") `
            -RedirectStandardError (Join-Path $logDir "neo4j.err.log")
    } else {
        Write-LaunchLog "Neo4j DBMS or Java 21/25 runtime not found; continuing with SQLite memory only."
    }
}

$wshell = New-Object -ComObject WScript.Shell
$sw = [System.Diagnostics.Stopwatch]::StartNew()

Ensure-TrayRunning

if ((Test-PortOpen 3000) -and (Test-PortOpen 8095)) {
    Start-Neo4jIfNeeded
    if (-not $AutoBoot) {
        Write-LaunchLog "Already running; opening browser immediately."
        Start-Process "http://127.0.0.1:3000"
    }
    exit 0
}

$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, "JarvisWebStartupMutex", [ref]$createdNew)
if (-not $createdNew) {
    Write-LaunchLog "Startup already in progress; ignoring duplicate trigger."
    if (-not $AutoBoot) {
        $wshell.Popup("Jarvis is already starting in the background. Browser will open automatically.", 3, "Jarvis", 64) | Out-Null
    }
    exit 0
}

try {
    $modeLabel = if ($AutoBoot) { "AutoBoot login start" } else { "Manual start" }
    Write-LaunchLog "$modeLabel initiated."

    if ($AutoBoot) {
        # Battery-aware boot pacing: let Windows desktop & GPU/Wi-Fi settle before loading LLM
        $onAC = $true
        try {
            Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
            $onAC = ([System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus -eq 'Online')
        } catch {}
        $bootDelay = if ($onAC) { 6 } else { 15 }
        Write-LaunchLog "AutoBoot pacing: waiting ${bootDelay}s (onAC=$onAC)..."
        Start-Sleep -Seconds $bootDelay
    } else {
        Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
            "-NoProfile", "-Command",
            "(New-Object -ComObject WScript.Shell).Popup('Starting Jarvis in the background...', 2, 'Jarvis', 64) | Out-Null"
        )
    }

    # 1. Start Open WebUI (port 3000) from local open-webui.exe
    if (-not (Test-PortOpen 3000)) {
        $openWebuiExe = Join-Path $env:USERPROFILE ".local\bin\open-webui.exe"
        if (-not (Test-Path $openWebuiExe)) {
            $cmd = Get-Command open-webui -ErrorAction SilentlyContinue
            if ($cmd) { $openWebuiExe = $cmd.Source }
        }
        if (Test-Path $openWebuiExe) {
            Write-LaunchLog "Launching local open-webui.exe on 3000..."
            Start-Process $openWebuiExe -WindowStyle Hidden `
                -WorkingDirectory $webuiDir `
                -ArgumentList @("serve", "--host", "127.0.0.1", "--port", "3000") `
                -RedirectStandardOutput (Join-Path $logDir "open_webui.out.log") `
                -RedirectStandardError (Join-Path $logDir "open_webui.err.log")
        } else {
            $uvxCmd = Get-Command uvx -ErrorAction SilentlyContinue
            Write-LaunchLog "open-webui.exe missing; falling back to uvx on 3000..."
            Start-Process $uvxCmd.Source -WindowStyle Hidden `
                -WorkingDirectory $webuiDir `
                -ArgumentList @("--python", "3.12", "open-webui", "serve", "--host", "127.0.0.1", "--port", "3000") `
                -RedirectStandardOutput (Join-Path $logDir "open_webui.out.log") `
                -RedirectStandardError (Join-Path $logDir "open_webui.err.log")
        }
    }

    # 2. Start jarvis_api.py (port 8095)
    if (-not (Test-PortOpen 8095)) {
        Write-LaunchLog "Launching jarvis_api.py on 8095..."
        Start-Process $pythonExe -WindowStyle Hidden `
            -WorkingDirectory $jarvisDir `
            -ArgumentList @("-u", (Join-Path $jarvisDir "jarvis_api.py")) `
            -RedirectStandardOutput (Join-Path $logDir "jarvis_api.out.log") `
            -RedirectStandardError (Join-Path $logDir "jarvis_api.err.log")
    }

    # 3. Start Neo4j GraphRAG database silently in parallel (port 7687, non-blocking)
    Start-Neo4jIfNeeded

    # 4. Stagger llama (port 8080) by 3s to prevent SSD/CPU contention during Python imports
    if (-not (Test-PortOpen 8080) -and (Test-Path $llamaScript)) {
        Start-Sleep -Seconds 3
        $hasCmd = (Get-Content $llamaScript | Where-Object { $_ -and $_ -notmatch "^\s*#" }).Count -gt 0
        if ($hasCmd) {
            Write-LaunchLog "Launching llama on 8080..."
            Start-Process powershell.exe -WindowStyle Hidden `
                -WorkingDirectory $jarvisDir `
                -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $llamaScript) `
                -RedirectStandardOutput (Join-Path $logDir "llama.out.log") `
                -RedirectStandardError (Join-Path $logDir "llama.err.log")
        }
    }

    # Wait up to 180 seconds for Open WebUI (3000) and Jarvis API (8095)
    $ready = $false
    for ($i = 0; $i -lt 90; $i++) {
        if ((Test-PortOpen 3000) -and (Test-PortOpen 8095)) {
            $ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }

    $elapsed = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    if ($ready) {
        $p7687 = Test-PortOpen 7687
        Write-LaunchLog "Ready in ${elapsed}s ($modeLabel, Neo4j 7687=$p7687)."
        Start-Process "http://127.0.0.1:3000"
    } else {
        $p3000 = Test-PortOpen 3000
        $p8095 = Test-PortOpen 8095
        Write-LaunchLog "TIMEOUT after ${elapsed}s ($modeLabel): 3000=$p3000, 8095=$p8095"
        if (-not $AutoBoot) {
            $wshell.Popup("Jarvis timed out after ${elapsed}s:`n- Open WebUI (3000): $p3000`n- Jarvis API (8095): $p8095`n`nCheck logs in $logDir", 10, "Jarvis Startup Issue", 48) | Out-Null
        }
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
