# Copy this file to start_llama.ps1 and adjust the model/GPU flags for your machine
llama serve -hf openbmb/MiniCPM-o-4_5-gguf:Q4_K_M --device Vulkan1 -ngl 18 -c 4096 --host 127.0.0.1 --port 8080
