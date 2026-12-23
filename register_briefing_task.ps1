# Phase 2 (#6): Register Windows Task Scheduler job to open Daily Briefing on logon
$taskName = "JarvisDailyBriefing"
$hudScript = Join-Path $PSScriptRoot "launch_jarvis_hud.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$hudScript`" -Mode Maximized -Briefing"
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggerLogon -Settings $settings -Description "Opens Jarvis Hologram HUD with daily Calendar + Gmail briefing on login." | Out-Null
Write-Host "[OK] Registered Scheduled Task '$taskName' (AtLogOn)."
Write-Host "Tip: To remove later, run: Unregister-ScheduledTask -TaskName '$taskName' -Confirm:`$false"
