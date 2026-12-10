$ErrorActionPreference = "SilentlyContinue"
$jarvisDir =$PSScriptRoot
$logDir = Join-Path$jarvisDir "logs"
$pythonExe = if ($env:JARVIS_PYTHON) { $env:JARVIS_PYTHON } else { Join-Path$env:USERPROFILE "jev\frida-env\Scripts\python.exe" }
$webuiDir = Join-Path$env:USERPROFILE ".open-webui"
$llamaScript = Join-Path$jarvisDir "start_llama.ps1"

New-Item -ItemType Directory -Force -Path $logDir, $webuiDir \vert{} Out-Null$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
$env:DATA_DIR =$webuiDir

function Test-PortOpen([int]$port) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar =$client.BeginConnect("127.0.0.1", $port,$null, $null)$ok = $iar.AsyncWaitHandle.WaitOne(300,$false)
        if ($ok -and $client.Connected) {$client.EndConnect($iar)$client.Close()
            return $true
        }
        $client.Close()
    } catch {}
    return $false
}

$wshell = New-Object -ComObject WScript.Shell

# If everything is already running, open the browser immediately
if ((Test-PortOpen 3000) -and (Test-PortOpen 8095)) {
    Start-Process "http://127.0.0.1:3000"
    exit 0
}

# Non-blocking status popup (auto-closes after 2 seconds)
Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
    "-NoProfile", "-Command",
    "(New-Object -ComObject WScript.Shell).Popup('Starting Jarvis & Open WebUI in the background...', 2, 'Jarvis', 64) | Out-Null"
)

# 1. Start llama server (port 8080) if not already listening
if (-not (Test-PortOpen 8080) -and (Test-Path $llamaScript)) {
    $hasCmd = (Get-Content$llamaScript | Where-Object { $_ -and$_ -notmatch "^\s*#" }).Count -gt 0
    if ($hasCmd) {
        Start-Process powershell.exe -WindowStyle Hidden `
            -WorkingDirectory $jarvisDir `
            -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $llamaScript) `
            -RedirectStandardOutput (Join-Path $logDir "llama.out.log") `
            -RedirectStandardError (Join-Path $logDir "llama.err.log")
    }
}

# 2. Start jarvis_api.py (port 8095) if not already listening
if (-not (Test-PortOpen 8095)) {
    Start-Process $pythonExe -WindowStyle Hidden `
        -WorkingDirectory $jarvisDir `
        -ArgumentList @("-u", (Join-Path $jarvisDir "jarvis_api.py")) `
        -RedirectStandardOutput (Join-Path $logDir "jarvis_api.out.log") `
        -RedirectStandardError (Join-Path $logDir "jarvis_api.err.log")
}

# 3. Start Open WebUI (port 3000) if not already listening
if (-not (Test-PortOpen 3000)) {
    $uvxExe = Join-Path$env:USERPROFILE ".local\bin\uvx.exe"
    if (-not (Test-Path $uvxExe)) {$uvxExe = "uvx" }
    Start-Process $uvxExe -WindowStyle Hidden `
        -WorkingDirectory $webuiDir `
        -ArgumentList @("--python", "3.12", "open-webui@latest", "serve", "--host", "127.0.0.1", "--port", "3000") `
        -RedirectStandardOutput (Join-Path $logDir "open_webui.out.log") `
        -RedirectStandardError (Join-Path $logDir "open_webui.err.log")
}

# Wait up to 90 seconds for Open WebUI (3000) and Jarvis API (8095) to bind
$ready =$false
for ($i = 0; $i -lt 90; $i++) {
    if ((Test-PortOpen 3000) -and (Test-PortOpen 8095)) {
        $ready =$true
        break
    }
    Start-Sleep -Seconds 1
}

if ($ready) {
    Start-Process "http://127.0.0.1:3000"
} else {
    $wshell.Popup("Jarvis took longer than expected to start. Check logs in $logDir", 5, "Jarvis", 48) | Out-Null
}
