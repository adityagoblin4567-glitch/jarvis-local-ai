# Jarvis Local AI (`jarvis-local-ai`)

A local-first Windows 11 AI assistant combining a local LLM (**MiniCPM-o 4.5** via `llama.cpp`), **FRIDA** intent routing, **Hybrid Vector + Neo4j GraphRAG long-term memory**, **Gmail / Google Calendar / WhatsApp Desktop / OBS / YouTube / Windows PC automation**, a browser chat interface powered by **Open WebUI**, and an interactive **3D Hologram HUD**.

---

## Architecture

```text
  [ start_jarvis_web.ps1 ] --> Hidden background startup (logs in ./logs/)
         |
         +--> Open WebUI        http://127.0.0.1:3000   (browser chat frontend)
         +--> jarvis_api.py     http://127.0.0.1:8095   (OpenAI-compatible bridge + /hud)
         +--> jarvis_upgrades   http://127.0.0.1:8096   (hybrid router, audio, OBS, YT, /hud/3d)
         +--> jarvis_bridge.py  ws://127.0.0.1:8765     (live telemetry + HUD events)
         +--> llama.cpp server  http://127.0.0.1:8080   (local LLM backend)
         +--> Neo4j (optional)  bolt://127.0.0.1:7687   (2-hop knowledge graph)
```

All local HTTP and WebSocket endpoints are protected by `jarvis_security.py` (Host check, Origin allow-list, and Bearer/query token auth).

---

## Key Capabilities

* **Hybrid GraphRAG Memory (`jarvis_memory.py` + `jarvis_graph.py`)**
  * Uses local CPU embeddings (`BAAI/bge-small-en-v1.5`, preferring lightweight `fastembed` ONNX with `transformers` and lexical fallbacks) stored in SQLite WAL mode with deduplication.
  * Extracts entity-relationship triples into **Neo4j** (`bolt://127.0.0.1:7687`) for 2-hop recall and gracefully degrades when Neo4j is stopped.
  * Synced cleanup: `forget memory <#>` deletes both the SQLite row and any Neo4j edges/orphaned nodes tied only to that memory.
* **Open WebUI & HUD Backends (`jarvis_api.py`, `jarvis_upgrades_server.py`, `jarvis_bridge.py`)**
  * Zero-framework OpenAI-compatible bridge exposing `/v1/models` (`jarvis-local`) and `/v1/chat/completions`.
  * Hybrid cloud routing (`jarvis_router.py`) keeps prompts local by default and only routes to Gemini/Claude on explicit prefixes (`@gemini`, `@claude`) or narrow web/coding triggers.
  * Security hardening: token-authenticated HTTP/WS, safe `Content-Length` bounds, secret redaction in logs/errors, and directory confinement for uploads, recording trims, and YouTube drafts.
* **Productivity, Messaging, Media & PC Automation**
  * **Gmail (`jarvis_inbox.py`)** (`gmail.readonly` + `gmail.send`) & **Google Calendar (`jarvis_calendar.py`)** via shared OAuth helper (`jarvis_google_auth.py`).
  * **WhatsApp Desktop (`jarvis_whatsapp_call.py`, `jarvis_wa_media.py`, `wa_send.ps1`)** with safe draft defaults unless explicitly enabled.
  * **Audio, Brightness, Macros, OBS & YouTube** (`jarvis_audio.py`, `jarvis_brightness.py`, `jarvis_macros.py`, `jarvis_recorder.py`, `jarvis_youtube.py`).
  * **Telegram Bot Alerts (`jarvis_notify.py`)** locked to `TELEGRAM_ALLOWED_CHAT_ID`.

---

## Service & Port Map

| Service | Address | Purpose |
| :--- | :--- | :--- |
| **Open WebUI** | `http://127.0.0.1:3000` | Browser chat frontend |
| **Jarvis Core API + HUD** | `http://127.0.0.1:8095` | OpenAI-compatible bridge (`/v1`) & HUD (`/hud`) |
| **Jarvis Upgrades API** | `http://127.0.0.1:8096` | Hybrid router, audio, macros, OBS, YouTube, `/hud/3d` |
| **Jarvis WS Bridge** | `ws://127.0.0.1:8765` | Real-time telemetry, gestures, and panel events |
| **MiniCPM-o 4.5 (`llama`)** | `http://127.0.0.1:8080` | Local LLM backend |
| **Neo4j (optional)** | `bolt://127.0.0.1:7687` | Knowledge graph storage |

---

## Setup Guide (Windows 11)

### 1. Python Environment & Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# Or install modular extras via pyproject.toml:
# pip install -e ".[ml,cloud,pdf,obs,voice,tray,windows]"
```

### 2. Configuration & Security Token
```powershell
Copy-Item .env.example .env
Copy-Item start_llama.example.ps1 start_llama.ps1
```
* On first start, `jarvis_security.py` auto-generates a random secret token in `config/api_token.txt` (or you can set `JARVIS_TOKEN` in `.env`).
* Safety confirmations default to **on** (`CONFIRM_WHATSAPP=true`, `CONFIRM_EMAIL=true`, `CONFIRM_CALENDAR=true`, `JARVIS_AUTO_SEND_WHATSAPP=false`, `JARVIS_AUTO_CALL_WHATSAPP=false`).

### 3. Open WebUI Frontend (Optional)
```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
$env:DATA_DIR = "$env:USERPROFILE\.open-webui"
uvx --python 3.12 open-webui@latest serve --host 127.0.0.1 --port 3000
```
In Open WebUI (**Admin Panel -> Settings -> Connections**), add an **OpenAI-Compatible** connection:
* **URL:** `http://127.0.0.1:8095/v1`
* **API Key:** the contents of `config/api_token.txt` (or your `JARVIS_TOKEN` from `.env`)
* Select model **`jarvis-local`**.

### 4. Start, Stop & Health Check
```powershell
.\start_jarvis_web.ps1   # starts Open WebUI, :8095, :8096, :8765, tray, llama, Neo4j
python check_health.py   # checks ports, packages, .env keys, and config files
.\stop_jarvis_web.ps1    # stops Jarvis-owned processes cleanly
```

---

## Development & Tests

```bash
pip install -e ".[dev]"
ruff check .
pytest
```

All cross-platform unit tests live in `tests/` and run without a GPU, Neo4j, or Windows desktop APIs.

---

## License

MIT — see [LICENSE](LICENSE).
