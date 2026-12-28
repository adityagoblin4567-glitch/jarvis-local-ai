param(
    [switch]$Uninstall
)

$taskName = "IdusAutoStart"
$idusDir = $PSScriptRoot
$webScript = Join-Path $idusDir "start_idus_web.ps1"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Removed scheduled task '$taskName'."
    exit 0
}

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$webScript`" -AutoBoot" `
    -WorkingDirectory $idusDir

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
    -Description "Starts Idus Local AI (MiniCPM-o, Idus API, Open WebUI, Neo4j, and System Tray) silently at Windows login." `
    -Force | Out-Null

Write-Host "[OK] Registered '$taskName' to start Idus silently whenever you log into Windows."
