param(
    [string]$Endpoint = "http://127.0.0.1:8096/hud/3d_cmd",
    [double]$MinConf = 0.70,
    [switch]$DebugMode
)

$mutex = New-Object System.Threading.Mutex($false, "Local\Jarvis3DVoiceMutex")
$owns = $false
$engine = $null

try {
    try { $owns = $mutex.WaitOne(0, $false) }
    catch [System.Threading.AbandonedMutexException] { $owns = $true }
    if (-not $owns) { exit 0 }

    Add-Type -AssemblyName System.Speech
    $recs = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
    if (-not $recs -or $recs.Count -eq 0) {
        Write-Host "[ERROR] No Windows offline speech recognizer installed."
        exit 1
    }
    $chosen = $recs | Where-Object { $_.Culture.Name -eq "en-IN" } | Select-Object -First 1
    if (-not $chosen) { $chosen = $recs | Where-Object { $_.Culture.Name -like "en-*" } | Select-Object -First 1 }
    if (-not $chosen) { $chosen = $recs[0] }

    $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($chosen.Culture)

    $phrases = @(
        "add a servo motor", "add servo motor", "add a servo", "add servo", "servo motor",
        "add an arm link", "add arm link", "add a link",
        "add a claw", "add claw", "add a gripper", "add gripper",
        "add a laser", "add laser", "add a laser welder", "add welder",
        "add a sensor", "add sensor", "add a camera",
        "add a thruster", "add thruster",
        "add a box", "add box", "add a cylinder", "add cylinder",
        "add a sphere", "add sphere", "add a cone", "add cone",
        "add a ring", "add ring", "add a plate", "add plate",
        "zoom in", "zoom out",
        "copilot mode", "unified mode", "build mode", "switch to build mode",
        "view mode", "switch to view mode", "exit build",
        "snap on", "snap off", "free place",
        "rotate left", "rotate right", "rotate up", "rotate down", "rotate part", "flip part",
        "scale up", "scale down", "make bigger", "make smaller",
        "explode", "assemble", "put on shelf", "put it away",
        "delete part", "remove part", "undo", "duplicate",
        "robotic arm", "load drone", "load reactor", "sandbox", "reset model",
        "hands on", "hands off", "lock gestures", "unlock gestures"
    )
    $choices = New-Object System.Speech.Recognition.Choices
    $choices.Add([string[]]$phrases)
    $gb = New-Object System.Speech.Recognition.GrammarBuilder($choices)
    $gb.Culture = $chosen.Culture
    $cmdGrammar = New-Object System.Speech.Recognition.Grammar($gb)
    $cmdGrammar.Name = "Cmd3D"
    $cmdGrammar.Weight = 1.0
    $engine.LoadGrammar($cmdGrammar)

    $noiseGrammar = New-Object System.Speech.Recognition.DictationGrammar
    $noiseGrammar.Name = "Noise"
    $noiseGrammar.Weight = 0.45
    $engine.LoadGrammar($noiseGrammar)

    $engine.SetInputToDefaultAudioDevice()
    Register-ObjectEvent -InputObject $engine -EventName SpeechRecognized -SourceIdentifier "J3DRec" | Out-Null
    $engine.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
    Write-Host "[3D VOICE] Listening offline ($($chosen.Culture.Name)) -> $Endpoint"

    while ($true) {
        $ev = Wait-Event -Timeout 1
        if (-not $ev) { continue }
        $res = $ev.SourceEventArgs.Result
        Remove-Event -EventIdentifier $ev.EventIdentifier -ErrorAction SilentlyContinue
        if (-not $res) { continue }

        $gName = if ($res.Grammar) { $res.Grammar.Name } else { "?" }
        if ($gName -ne "Cmd3D") { continue }
        if ($res.Confidence -lt $MinConf) {
            if ($DebugMode) { Write-Host ("[DROP] {0} ({1:N2})" -f $res.Text, $res.Confidence) }
            continue
        }

        if ($DebugMode) { Write-Host ("[CMD] {0} ({1:N2})" -f $res.Text, $res.Confidence) }
        try {
            $body = @{ text = $res.Text; confidence = [math]::Round($res.Confidence, 3) } | ConvertTo-Json -Compress
            $token = if ($env:JARVIS_TOKEN) { $env:JARVIS_TOKEN } else { (Get-Content "$PSScriptRoot\config\api_token.txt" -Raw).Trim() }
            Invoke-RestMethod -Uri $Endpoint -Headers @{ Authorization = "Bearer $token" } -Method Post -ContentType "application/json" -Body $body -TimeoutSec 2 | Out-Null
        } catch {}
    }
} finally {
    if ($engine) {
        try { $engine.RecognizeAsyncCancel() } catch {}
        Unregister-Event -SourceIdentifier "J3DRec" -ErrorAction SilentlyContinue
        Remove-Event -ErrorAction SilentlyContinue
        $engine.Dispose()
    }
    if ($owns) { try { $mutex.ReleaseMutex() } catch {} }
    $mutex.Dispose()
}
