param(
    [switch]$Uninstall
)

$taskName = "JarvisAutoStart"
$jarvisDir = $PSScriptRoot
$webScript = Join-Path $jarvisDir "start_jarvis_web.ps1"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Removed scheduled task '$taskName'."
    exit 0
}

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$webScript`" -AutoBoot" `
    -WorkingDirectory $jarvisDir

$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Starts Jarvis Local AI (MiniCPM-o, Jarvis API, Open WebUI, Neo4j, and System Tray) silently at Windows login." `
    -Force | Out-Null

Write-Host "[OK] Registered '$taskName' to start Jarvis silently whenever you log into Windows."
