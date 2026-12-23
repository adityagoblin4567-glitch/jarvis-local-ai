param(
    [switch]$DebugMode,
    [double]$MinConf = 0.64,
    [double]$NoiseWeight = 0.25,
    [int]$CooldownSec = 6
)

Add-Type -AssemblyName System.Speech

$logPath = Join-Path $PSScriptRoot "logs\jarvis_wake.log"
New-Item -ItemType Directory -Path (Split-Path $logPath) -Force | Out-Null

function Write-WakeLog([string]$text) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$ts] $text"
    Add-Content -Path $logPath -Value $line -ErrorAction SilentlyContinue
    if ($DebugMode) { Write-Host $line }
}

$mutex = New-Object System.Threading.Mutex($false, "Local\JarvisWakeListenerMutex")
$ownsMutex = $false
try {
    try {
        $ownsMutex = $mutex.WaitOne(0, $false)
    } catch [System.Threading.AbandonedMutexException] {
        $ownsMutex = $true
    }
    if (-not $ownsMutex) {
        Write-WakeLog "[SKIP] Another wake listener is already running."
        exit 0
    }

    $recognizers = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
    if (-not $recognizers -or $recognizers.Count -eq 0) {
        Write-WakeLog "[ERROR] No Windows offline speech recognizer installed."
        exit 1
    }

    $chosen = $recognizers | Where-Object { $_.Culture.Name -eq "en-IN" } | Select-Object -First 1
    if (-not $chosen) { $chosen = $recognizers | Where-Object { $_.Culture.Name -like "en-*" } | Select-Object -First 1 }
    if (-not $chosen) { $chosen = $recognizers[0] }

    $synth = $null
    try {
        $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $synth.Volume = 90
    } catch {
        Write-WakeLog ("[WARN] SpeechSynthesizer unavailable: {0}" -f $_.Exception.Message)
    }

    $minDurSec = 0.40
    $maxDurSec = 3.20
    $lastTrigger = [datetime]::MinValue
    $lastSigLog = [datetime]::MinValue
    $vbsPath = Join-Path $PSScriptRoot "launch_jarvis_hud.vbs"
    $psHudPath = Join-Path $PSScriptRoot "launch_jarvis_hud.ps1"
    $eventIds = @("JarvisRec", "JarvisRej", "JarvisState", "JarvisComp", "JarvisSig")
    $phrases = @(
        "wake up jarvis",
        "hey jarvis",
        "jarvis wake up",
        "hello jarvis",
        "open jarvis"
    )

    Write-WakeLog ("[START] Self-healing wake listener active ({0}) | minConf={1} | noiseWeight={2}" -f $chosen.Culture.Name, $MinConf, $NoiseWeight)

    while ($true) {
        $engine = $null
        try {
            $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($chosen)

            $choices = New-Object System.Speech.Recognition.Choices
            $choices.Add([string[]]$phrases)
            $gb = New-Object System.Speech.Recognition.GrammarBuilder($choices)
            $gb.Culture = $chosen.Culture
            $wakeGrammar = New-Object System.Speech.Recognition.Grammar($gb)
            $wakeGrammar.Name = "Wake"
            $wakeGrammar.Weight = 1.0
            $engine.LoadGrammar($wakeGrammar)

            $noiseGrammar = New-Object System.Speech.Recognition.DictationGrammar
            $noiseGrammar.Name = "Noise"
            $noiseGrammar.Weight = $NoiseWeight
            $engine.LoadGrammar($noiseGrammar)

            $engine.SetInputToDefaultAudioDevice()

            foreach ($eid in $eventIds) {
                Unregister-Event -SourceIdentifier $eid -ErrorAction SilentlyContinue
            }
            Get-Event -ErrorAction SilentlyContinue | Remove-Event -ErrorAction SilentlyContinue

            Register-ObjectEvent -InputObject $engine -EventName SpeechRecognized -SourceIdentifier "JarvisRec" | Out-Null
            Register-ObjectEvent -InputObject $engine -EventName SpeechRecognitionRejected -SourceIdentifier "JarvisRej" | Out-Null
            Register-ObjectEvent -InputObject $engine -EventName AudioStateChanged -SourceIdentifier "JarvisState" | Out-Null
            Register-ObjectEvent -InputObject $engine -EventName RecognizeCompleted -SourceIdentifier "JarvisComp" | Out-Null
            Register-ObjectEvent -InputObject $engine -EventName AudioSignalProblemOccurred -SourceIdentifier "JarvisSig" | Out-Null

            $engine.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
            Write-WakeLog ("[READY] Listening ({0}) | minConf={1} | noiseWeight={2} | Say 'Wake up Jarvis' or 'Hey Jarvis'" -f $chosen.Culture.Name, $MinConf, $NoiseWeight)

            $needRestart = $false
            $stoppedSince = $null

            while (-not $needRestart) {
                $ev = Wait-Event -Timeout 2
                if (-not $ev) {
                    try {
                        $st = [string]$engine.AudioState
                        if ($st -eq "Stopped") {
                            if (-not $stoppedSince) {
                                $stoppedSince = Get-Date
                            } elseif (((Get-Date) - $stoppedSince).TotalSeconds -ge 4) {
                                Write-WakeLog "[RECOVER] AudioState stuck at Stopped for 4s; restarting mic engine..."
                                $needRestart = $true
                            }
                        } else {
                            $stoppedSince = $null
                        }
                    } catch {
                        Write-WakeLog ("[RECOVER] AudioState check failed: {0}" -f $_.Exception.Message)
                        $needRestart = $true
                    }
                    continue
                }

                $src = $ev.SourceIdentifier
                $ea = $ev.SourceEventArgs
                Remove-Event -EventIdentifier $ev.EventIdentifier -ErrorAction SilentlyContinue

                if ($src -eq "JarvisState") {
                    $ast = [string]$ea.AudioState
                    if ($ast -eq "Stopped") {
                        if (-not $stoppedSince) { $stoppedSince = Get-Date }
                    } else {
                        $stoppedSince = $null
                    }
                    if ($DebugMode) { Write-Host ("[STATE] AudioState={0}" -f $ast) }
                    continue
                }

                if ($src -eq "JarvisSig") {
                    $prob = [string]$ea.AudioSignalProblem
                    $nowSig = Get-Date
                    if ($DebugMode) {
                        Write-Host ("[MIC] SignalProblem={0} (level={1})" -f $prob, $ea.AudioLevel)
                    } elseif (($nowSig - $lastSigLog).TotalSeconds -ge 60 -and $prob -in @("NoSignal", "TooQuiet", "TooNoisy")) {
                        Write-WakeLog ("[MIC] SignalProblem={0} (level={1})" -f $prob, $ea.AudioLevel)
                        $lastSigLog = $nowSig
                    }
                    continue
                }

                if ($src -eq "JarvisComp") {
                    $errMsg = if ($ea.Error) { $ea.Error.Message } else { "none" }
                    Write-WakeLog ("[RECOVER] RecognizeCompleted (cancelled={0}, streamEnded={1}, error={2}); restarting..." -f $ea.Cancelled, $ea.InputStreamEnded, $errMsg)
                    $needRestart = $true
                    continue
                }

                $res = $ea.Result
                if ($src -eq "JarvisRej") {
                    if ($DebugMode -and $res) {
                        Write-Host ("[REJ] '{0}' (conf={1:N2})" -f $res.Text, $res.Confidence)
                    }
                    continue
                }

                if ($src -eq "JarvisRec" -and $res) {
                    $gName = if ($res.Grammar) { $res.Grammar.Name } else { "?" }
                    $dur = if ($res.Audio) { $res.Audio.Duration.TotalSeconds } else { 0.8 }

                    if ($gName -ne "Wake") {
                        if ($DebugMode) {
                            Write-Host ("[NOISE] '{0}' (conf={1:N2}, dur={2:N2}s)" -f $res.Text, $res.Confidence, $dur)
                        }
                        continue
                    }

                    if ($res.Confidence -lt $MinConf -or $dur -lt $minDurSec -or $dur -gt $maxDurSec) {
                        if ($DebugMode) {
                            Write-Host ("[DROP] '{0}' (conf={1:N2}, dur={2:N2}s)" -f $res.Text, $res.Confidence, $dur)
                        }
                        continue
                    }

                    if (Get-Process -Name "VALORANT-Win64-Shipping" -ErrorAction SilentlyContinue) {
                        if ($DebugMode) { Write-Host "[SKIP] VALORANT is running." }
                        continue
                    }

                    $now = Get-Date
                    if (($now - $lastTrigger).TotalSeconds -lt $CooldownSec) { continue }
                    $lastTrigger = $now

                    Write-WakeLog ("TRIGGER '{0}' (conf={1:N2}, dur={2:N2}s)" -f $res.Text, $res.Confidence, $dur)
                    if ($synth) {
                        try { $synth.SpeakAsync("Online and ready.") | Out-Null } catch {}
                    }

                    if (Test-Path $vbsPath) {
                        Start-Process "wscript.exe" -ArgumentList "`"$vbsPath`""
                    } elseif (Test-Path $psHudPath) {
                        Start-Process "powershell.exe" -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", $psHudPath, "-Mode", "Fullscreen")
                    } else {
                        Write-WakeLog "[ERROR] Missing launch_jarvis_hud.vbs and launch_jarvis_hud.ps1"
                    }
                }
            }
        } catch {
            Write-WakeLog ("[RECOVER] Engine error: {0} (retrying in 5s)" -f $_.Exception.Message)
        } finally {
            if ($engine) {
                try { $engine.RecognizeAsyncCancel() } catch {}
                foreach ($eid in $eventIds) {
                    Unregister-Event -SourceIdentifier $eid -ErrorAction SilentlyContinue
                }
                Get-Event -ErrorAction SilentlyContinue | Remove-Event -ErrorAction SilentlyContinue
                try { $engine.Dispose() } catch {}
            }
        }

        Start-Sleep -Seconds 3
    }
} finally {
    if ($synth) { try { $synth.Dispose() } catch {} }
    if ($ownsMutex) { try { $mutex.ReleaseMutex() } catch {} }
    if ($mutex) { try { $mutex.Dispose() } catch {} }
}