$ErrorActionPreference = "SilentlyContinue"
$ports = @(3000, 8095, 8080, 7687, 7474)
$pids = Get-NetTCPConnection -State Listen |
    Where-Object { $_.LocalPort -in $ports } |
    Select-Object -ExpandProperty OwningProcess -Unique

foreach ($procId in $pids) {
    if ($procId -gt 4) {
        Stop-Process -Id $procId -Force
    }
}
Stop-Process -Name "llama", "llama-server" -Force
(New-Object -ComObject WScript.Shell).Popup("Jarvis, llama, Neo4j, and Open WebUI stopped cleanly.", 2, "Jarvis", 64) | Out-Null
