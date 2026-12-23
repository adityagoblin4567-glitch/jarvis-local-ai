$ErrorActionPreference = "Continue"
$jarvisDir = $PSScriptRoot
$llamaScript = Join-Path $jarvisDir "start_llama.ps1"
$pythonExe = if ($env:JARVIS_PYTHON) {
    $env:JARVIS_PYTHON
} elseif (Test-Path (Join-Path $jarvisDir ".venv\Scripts\python.exe")) {
    Join-Path $jarvisDir ".venv\Scripts\python.exe"
} else {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $cmd.Source } else { "python" }
}

if (Test-Path $llamaScript) {
    Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $llamaScript
} else {
    Write-Host "[WARN] start_llama.ps1 not found — copy start_llama.example.ps1 to start_llama.ps1 first."
}

Write-Host "Waiting for local LLM on port 8080..."
while ($true) {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:8080/health" -TimeoutSec 2
        if ($r.status -eq "ok") { break }
    } catch {}
    Start-Sleep -Seconds 2
}
Set-Location $jarvisDir
& $pythonExe (Join-Path $jarvisDir "jarvis_brain.py")
