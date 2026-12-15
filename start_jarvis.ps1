Start-Process powershell -ArgumentList "-NoExit", "-Command", "llama serve -hf openbmb/MiniCPM-o-4_5-gguf:Q4_K_M --device Vulkan1 -ngl 18 -c 4096 --host 127.0.0.1 --port 8080 --mmproj "C:\Users\HP\jarvis\models\MiniCPM-o-4_5-vision-F16.gguf" --no-mmproj-offload"
Write-Host "Waiting for MiniCPM-o 4.5 on port 8080..."
while ($true) {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:8080/health" -TimeoutSec 2
        if ($r.status -eq "ok") { break }
    } catch {}
    Start-Sleep -Seconds 2
}
Set-Location C:\Users\HP\jarvis
& C:\Users\HP\jev\frida-env\Scripts\python.exe jarvis_brain.py
