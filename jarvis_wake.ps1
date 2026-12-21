param([switch]$DebugMode)
Add-Type -AssemblyName System.Speech

$recognizers = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
if (-not $recognizers -or $recognizers.Count -eq 0) {
    Write-Host "[ERROR] No Windows offline speech recognizer installed."
    Write-Host "Fix: Settings -> Time & language -> Speech -> Add English (India) or English (US)."
    exit 1
}

if ($DebugMode) {
    Write-Host ("Installed recognizers: " + (($recognizers | ForEach-Object { $_.Culture.Name }) -join ", "))
}

$chosen = $recognizers | Where-Object { $_.Culture.Name -eq "en-IN" } | Select-Object -First 1
if (-not $chosen) { $chosen = $recognizers | Where-Object { $_.Culture.Name -like "en-*" } | Select-Object -First 1 }
if (-not $chosen) { $chosen = $recognizers[0] }

$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($chosen.Culture)
$synth  = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.Rate = 1

$choices = New-Object System.Speech.Recognition.Choices
$choices.Add([string[]]@(
    "wake up jarvis",
    "hey jarvis",
    "jarvis wake up",
    "open jarvis",
    "hello jarvis"
))
$gb = New-Object System.Speech.Recognition.GrammarBuilder($choices)
$gb.Culture = $chosen.Culture
$wakeGrammar = New-Object System.Speech.Recognition.Grammar($gb)
$wakeGrammar.Name = "Wake"
$engine.LoadGrammar($wakeGrammar)

try {
    $engine.SetInputToDefaultAudioDevice()
} catch {
    Write-Host "[ERROR] Could not open default microphone: $($_.Exception.Message)"
    Write-Host "Check Windows Settings -> System -> Sound (Input) and Privacy & security -> Microphone."
    exit 1
}

Register-ObjectEvent -InputObject $engine -EventName SpeechRecognized -SourceIdentifier "JarvisRec" | Out-Null
Register-ObjectEvent -InputObject $engine -EventName SpeechRecognitionRejected -SourceIdentifier "JarvisRej" | Out-Null

$minConf = 0.65
$lastTrigger = [datetime]::MinValue
$vbsPath = "C:\Users\HP\jarvis\launch_jarvis_hud.vbs"

Write-Host "[JARVIS WAKE] Continuous listening ($($chosen.Culture.Name)) | Say 'Wake up Jarvis' or 'Hey Jarvis' (Ctrl+C to stop)"
$engine.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)

try {
    $idleTicks = 0
    while ($true) {
        $ev = Wait-Event -Timeout 1
        if (-not $ev) {
            if ($DebugMode) {
                $idleTicks++
                if ($idleTicks % 3 -eq 0) {
                    Write-Host ("[MIC] Level={0}/100 | AudioState={1}" -f $engine.AudioLevel, $engine.AudioState)
                }
            }
            continue
        }

        $src = $ev.SourceIdentifier
        $res = $ev.SourceEventArgs.Result
        Remove-Event -EventIdentifier $ev.EventIdentifier -ErrorAction SilentlyContinue

        if ($src -eq "JarvisRej") {
            if ($DebugMode -and $res) {
                Write-Host ("[REJECTED] heard='{0}' (conf={1:N2})" -f $res.Text, $res.Confidence)
            }
            continue
        }

        if ($src -eq "JarvisRec" -and $res) {
            if ($DebugMode) {
                Write-Host ("[HEARD] '{0}' (conf={1:N2})" -f $res.Text, $res.Confidence)
            }
            if ($res.Confidence -lt $minConf) { continue }
            if (Get-Process -Name "VALORANT-Win64-Shipping" -ErrorAction SilentlyContinue) { continue }

            $now = Get-Date
            if (($now - $lastTrigger).TotalSeconds -lt 4) { continue }
            $lastTrigger = $now

            Write-Host ("[TRIGGER] '{0}' (conf={1:N2}) -> Opening Hologram HUD" -f $res.Text, $res.Confidence)
            $synth.SpeakAsync("Online and ready.") | Out-Null
            if (Test-Path $vbsPath) {
                Start-Process "wscript.exe" -ArgumentList "`"$vbsPath`""
            } else {
                Write-Host "[WARN] Missing $vbsPath — opening HUD directly."
                Start-Process "powershell.exe" -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", "C:\Users\HP\jarvis\launch_jarvis_hud.ps1")
            }
        }
    }
} finally {
    $engine.RecognizeAsyncCancel()
    Unregister-Event -SourceIdentifier "JarvisRec" -ErrorAction SilentlyContinue
    Unregister-Event -SourceIdentifier "JarvisRej" -ErrorAction SilentlyContinue
    Remove-Event -ErrorAction SilentlyContinue
    $engine.Dispose()
    $synth.Dispose()
}
