# Idus (formerly Jarvis Local AI)

[![CI](https://github.com/adityagoblin4567-glitch/jarvis-local-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/adityagoblin4567-glitch/jarvis-local-ai/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Platform Windows 11](https://img.shields.io/badge/platform-Windows%2011-0078D6)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Agensi Skill](https://img.shields.io/badge/Agensi-Hybrid%20GraphRAG%20Memory-7C3AED)](https://www.agensi.io/skills/hybrid-graphrag-memory)

A local-first Windows 11 AI assistant that pairs **Ollama**, **llama.cpp** (`MiniCPM-o 4.5`), or optional **Gemini / Claude** API keys with **Hybrid Vector + Neo4j GraphRAG memory**, Gmail/Calendar/OBS/YouTube/PC automation, **FFmpeg Auto-Edit & AI Highlight Editor**, an OpenAI-compatible bridge for **Open WebUI**, and an interactive **3D Hologram HUD**.

Built so prompts, memories, and desktop actions stay private on your machine by default — and now includes a **zero-setup Demo Mode** so anyone can explore the HUD in 10 seconds with zero GPUs, API keys, or `pip install`.

> **Just want the memory layer for Claude Code, Cursor, or Codex?**
> The standalone, cross-platform [**Hybrid GraphRAG Memory** agent skill](https://www.agensi.io/skills/hybrid-graphrag-memory) (SQLite WAL + optional `fastembed` ONNX vectors + optional Neo4j 2-hop GraphRAG, zero API keys required) is live on Agensi.

---

## Live Screenshots (captured in Demo Mode)

| HUD Dashboard (`/hud`) | 3D Hologram Co-Pilot (`/hud/3d`) |
| :---: | :---: |
| ![Jarvis HUD Dashboard](docs/hud-dashboard.png) | ![Jarvis 3D Hologram Co-Pilot](docs/hologram-3d.png) |

---

## Try It in 10 Seconds (Zero Setup)

No GPU, no API keys, no Neo4j, and **no `pip install`** required — `run_demo.py` uses only the Python standard library:

```powershell
git clone https://github.com/adityagoblin4567-glitch/jarvis-local-ai.git
cd jarvis-local-ai
python run_demo.py
```

*On Windows, you can also just double-click **`Try-Demo.bat`**.*

It opens the real HUD (`/hud`) and 3D Hologram Workbench (`/hud/3d`) with simulated telemetry, a live sample knowledge graph, starter prompt chips, and safe mock replies so you can spin the hologram and test the UX immediately.

---

## Quick Start (Full Local or Cloud Setup)

### Option A — Double-Click on Windows (Easiest)

No PowerShell execution-policy errors — the `.bat` wrappers handle `-ExecutionPolicy Bypass` automatically:

1. **Double-click `Setup-Jarvis.bat`** (runs `setup_wizard.py`, an interactive wizard using only Python stdlib). Pick your brain:
   * **Demo mode only** — instant preview, zero installs.
   * **Ollama (recommended local)** — easiest local LLM (`ollama pull llama3.2`).
   * **Cloud API keys (no GPU needed)** — paste a Gemini and/or Claude key.
   * **`llama.cpp` (power user)** — local `MiniCPM-o 4.5` server on `:8080`.
2. **Double-click `Start-Jarvis.bat`** to boot the stack.
3. **Double-click `Stop-Jarvis.bat`** to stop all Jarvis-owned processes cleanly.

### Option B — Manual CLI Setup

```powershell
git clone https://github.com/adityagoblin4567-glitch/jarvis-local-ai.git
cd jarvis-local-ai

# Run the interactive setup wizard (creates .venv, .env, config/api_token.txt)
python setup_wizard.py

# Or check prerequisites without changing anything
python setup_wizard.py --check
```

Then start, verify, and stop:

```powershell
# Start (or double-click Start-Jarvis.bat)
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_jarvis_web.ps1

# Verify ports, Python packages, .env keys (presence only), and :8096/health
.\.venv\Scripts\python.exe check_health.py

# Cleanly stop (or double-click Stop-Jarvis.bat)
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop_jarvis_web.ps1
```

#### Optional: Connect Open WebUI (`:3000`)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
$env:DATA_DIR = "$env:USERPROFILE\.open-webui"
uvx --python 3.12 open-webui@latest serve --host 127.0.0.1 --port 3000
```

In Open WebUI (**Admin Panel → Settings → Connections**), add an OpenAI-Compatible connection:
* **URL:** `http://127.0.0.1:8095/v1`
* **API Key:** value from `config/api_token.txt` (or `JARVIS_TOKEN` in `.env`)
* **Model:** `jarvis-local`

---

## Engineering Highlights

* **Zero-Friction Onboarding (`setup_wizard.py`, `run_demo.py`, `*.bat`)** — Stdlib-only interactive wizard preserves existing secrets in `.env`, double-click `.bat` wrappers bypass Windows PowerShell execution policy walls, and `run_demo.py` showcases the real HUD with zero dependencies.
* **Hybrid Vector + 2-Hop GraphRAG with Graceful Degradation** — Embeds memories locally on CPU with `BAAI/bge-small-en-v1.5` (via lightweight `fastembed` ONNX, with `transformers` and lexical fallbacks) inside **SQLite WAL**, and extracts entity-relationship triples into **Neo4j** for 2-hop graph recall. If Neo4j is stopped or unconfigured, recall degrades cleanly to vector/lexical search without breaking chat. Deleting a memory (`forget memory <#>`) cleans both SQLite and Neo4j edges/orphaned nodes tied only to that memory.
* **Defense-in-Depth Localhost API Security (`jarvis_security.py`)** — Every local HTTP and WebSocket server enforces strict `Host` validation, an origin allow-list (`127.0.0.1` / `localhost` on configured ports), and constant-time (`hmac.compare_digest`) Bearer/query token auth backed by an auto-generated secret in `config/api_token.txt`. HUD pages inject the token server-side with `</` script-breakout escaping. Logs redact secrets/query tokens, and file endpoints confine access to allowed directories and block sensitive home paths.
* **Privacy-First Hybrid Cloud Routing (`jarvis_router.py`)** — Keeps prompts local on **Ollama** or **`llama.cpp`** by default (`LLAMA_API_BASE` + `LLAMA_MODEL`). Escalates to **Gemini** (with Google Search grounding) or **Claude** only on explicit prefixes (`@gemini`, `@claude`), image inputs, or narrow keyword sets (live web queries or heavy refactoring/edit plans). Force local anytime with `@local`.
* **Approval-Gated Resumable YouTube Uploads (`jarvis_youtube.py`)** — Videos are fingerprinted with a fast, collision-resistant SHA-256 hash over file size plus 8 MB head/tail chunks to prevent duplicates. `approve_and_upload()` hard-blocks `videos.insert` unless `approved=True` is explicitly passed, then streams via resumable `MediaFileUpload`.
* **Two-Stage SSD-Aware Boot (`start_jarvis_web.ps1`)** — Launches Open WebUI (`:3000`) and the lightweight Jarvis APIs (`:8095`, `:8096`, `:8765`) first with full disk bandwidth, waits for readiness, and only then brings up heavy services (`llama.cpp` on `:8080` and Neo4j on `:7687`) to avoid startup SSD contention.

---

## Architecture

```mermaid
flowchart TB
    subgraph Clients["User Interfaces"]
        OWU["Open WebUI (:3000)"]
        HUD["HUD Dashboard (/hud)"]
        H3D["3D Hologram Workbench (/hud/3d)"]
        DEMO["Zero-Setup Demo (run_demo.py :8097)"]
        TG["Telegram Bot Alerts"]
    end

    subgraph Core["Jarvis Local Services"]
        API["jarvis_api.py (:8095) - OpenAI /v1 Bridge & /hud"]
        UPG["jarvis_upgrades_server.py (:8096) - Router, Audio, OBS, YT & /hud/3d"]
        WS["jarvis_bridge.py (:8765) - Live Telemetry & HUD Events"]
        SEC["jarvis_security.py - Host, Origin & Bearer Token Gate"]
    end

    subgraph Intelligence["Memory & Model Routing"]
        MEM["jarvis_memory.py - SQLite WAL + bge-small-en-v1.5"]
        NEO["Neo4j (:7687, Optional) - 2-Hop Knowledge Graph"]
        RTR["jarvis_router.py - Local-First Hybrid Router"]
        LOCAL["Ollama (:11434) or llama.cpp (:8080)"]
        CLOUD["Gemini / Claude APIs (Optional)"]
    end

    subgraph Automation["Windows & External Integrations"]
        GGL["Gmail & Google Calendar (OAuth)"]
        WA["WhatsApp Desktop (Experimental)"]
        PC["Audio, Brightness, Macros, PDF, Vision"]
        OBS["OBS WebSocket (:4455, Optional) & YouTube Queue"]
    end

    OWU --> API
    HUD --> API
    HUD --> WS
    H3D --> UPG
    H3D --> WS
    DEMO -.-> HUD
    DEMO -.-> H3D
    TG <--> API

    API --> SEC
    UPG --> SEC
    WS --> SEC

    API --> MEM
    MEM --> NEO
    API --> RTR
    UPG --> RTR
    RTR --> LOCAL
    RTR --> CLOUD

    API --> GGL
    API --> WA
    API --> PC
    UPG --> OBS
```

### Service & Port Map

| Service | Endpoint | Role |
| :--- | :--- | :--- |
| **Demo Server** *(standalone)* | `http://127.0.0.1:8097` | Zero-setup HUD & 3D Hologram preview (`run_demo.py`) |
| **Open WebUI** *(optional)* | `http://127.0.0.1:3000` | Browser chat frontend (connects to `:8095/v1` as model `jarvis-local`) |
| **Jarvis Core API + HUD** | `http://127.0.0.1:8095` | Zero-framework OpenAI-compatible bridge (`/v1/*`) and 2D/Core HUD (`/hud`) |
| **Jarvis Upgrades API** | `http://127.0.0.1:8096` | Hybrid router, audio presets, macros, recorder, YouTube drafts, `/hud/3d`, `/health` |
| **Jarvis WS Bridge** | `ws://127.0.0.1:8765` | Real-time telemetry, gesture events, and panel state sync |
| **Ollama** *(recommended local)* | `http://127.0.0.1:11434` | Easiest local LLM backend (set via `setup_wizard.py` or `LLAMA_API_BASE`) |
| **`llama.cpp`** *(power user)* | `http://127.0.0.1:8080` | Direct MiniCPM-o 4.5 inference server |
| **Neo4j** *(optional)* | `bolt://127.0.0.1:7687` | Entity-relationship knowledge graph for 2-hop recall |
| **OBS WebSocket** *(optional)* | `ws://127.0.0.1:4455` | Scene control, recording status, and clip capture |

---

## Core Capabilities

* **Memory & GraphRAG** — `jarvis_memory.py`, `jarvis_graph.py`, `memory_store.py`, `contacts_store.py`. Passive background extraction, deduplicated SQLite WAL storage, local CPU embeddings, 2-hop Neo4j graph traversal, and synchronized deletion.
* **HUD & 3D Workbench** — `hud/jarvis_hud.html`, `hud/hologram_3d.html`, `jarvis_hud_api.py`, `jarvis_bridge.py`. Always-visible **Quick-Nav Dock** (`OPEN WEBUI`, `3D HOLOGRAM`, `NOTES`, `PDFs`, `CHAT`), starter prompt chips, live telemetry, single shared WebSocket event bus, and Three.js 3D Co-Pilot Workbench.
* **Productivity & Messaging** — `jarvis_inbox.py`, `jarvis_calendar.py`, `jarvis_google_auth.py`, `jarvis_briefing.py`, `jarvis_pdf.py`. Shared Google OAuth flow for Gmail and Calendar, daily briefings, and local PDF ingestion.
  * *Experimental:* WhatsApp Desktop UI automation (`jarvis_whatsapp_call.py`, `jarvis_wa_media.py`, `wa_send.ps1`) depends on desktop window layout and screen coordinates — updates to WhatsApp Desktop may require re-calibration. Confirmation gates default to **on**.
* **Media, Gaming & PC Control** — `jarvis_audio.py`, `jarvis_brightness.py`, `jarvis_macros.py`, `jarvis_pc.py`, `jarvis_recorder.py`, `jarvis_youtube.py`, `jarvis_vision.py`, `jarvis_web.py`, `jarvis_wake_oww.py`, `jarvis_tray.py`, `valo_mode.ps1`, `jarvis_mode.ps1`. Per-app volume presets, macros, screen/window automation, optional wake word (`openwakeword`), game-mode toggling, OBS recording trims, and approval-gated YouTube draft uploads.
* **Remote Control via Telegram** — `jarvis_notify.py`. Outbound alerts and remote commands strictly locked to `TELEGRAM_ALLOWED_CHAT_ID`.

---

## Configuration & Safety Flags

All variables live in `.env` (copied from [`.env.example`](.env.example), or generated by `setup_wizard.py`). Side-effecting actions default to **safe / confirm-first**.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `JARVIS_TOKEN` | *(auto)* | Shared Bearer token; auto-generated in `config/api_token.txt` if blank |
| `LLAMA_API_BASE` | `http://127.0.0.1:8080` | Local LLM base URL (`http://127.0.0.1:11434` for Ollama) |
| `LLAMA_MODEL` | `local` | Model ID sent to local OpenAI-compatible endpoint (e.g. `llama3.2` for Ollama) |
| `LLM_URL` | `http://127.0.0.1:8080/v1` | OpenAI-compatible base URL for `jarvis_brain.py` |
| `JARVIS_API_PORT` | `8095` | Port for `jarvis_api.py` (`/v1`, `/hud`) |
| `UPGRADES_PORT` | `8096` | Port for `jarvis_upgrades_server.py` (`/hud/3d`, `/health`, P1–P4 APIs) |
| `JARVIS_WS_PORT` | `8765` | Port for `jarvis_bridge.py` WebSocket telemetry |
| `CONFIRM_WHATSAPP` | `true` | Require confirmation before WhatsApp actions |
| `CONFIRM_EMAIL` | `true` | Require confirmation before sending emails |
| `CONFIRM_CALENDAR` | `true` | Require confirmation before creating/modifying calendar events |
| `JARVIS_AUTO_SEND_WHATSAPP` | `false` | Keep `false` to draft instead of auto-sending WhatsApp messages |
| `JARVIS_AUTO_CALL_WHATSAPP` | `false` | Keep `false` to require confirmation before placing WhatsApp calls |
| `DEFAULT_COUNTRY_CODE` | `91` | Country code used when normalizing phone numbers |
| `JARVIS_TIMEZONE` | `UTC` | Timezone for calendar events and scheduled briefings |
| `GAME_PROCESSES` | `valorant-win64-shipping.exe` | Process list watched for game-mode optimizations |
| `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD` | `bolt://127.0.0.1:7687` / `neo4j` | Optional Neo4j connection (gracefully disabled when unset/offline) |
| `OPENWEBUI_URL` / `OPENWEBUI_API_KEY` / `OPENWEBUI_MODEL` | `http://127.0.0.1:3000` | Optional Open WebUI integration |
| `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` | *(blank)* | Optional cloud providers for `jarvis_router.py` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_ALLOWED_CHAT_ID` | *(blank)* | Optional Telegram alerts and remote control (locked to one chat ID) |
| `OBS_HOST` / `OBS_PORT` / `OBS_PASSWORD` / `AUTO_OBS_RECORD` | `localhost` / `4455` / *(blank)* / `false` | Optional OBS WebSocket recording automation |
| `JARVIS_MEDIA_DIRS` | *(blank)* | Semicolon-separated extra dirs allowed for recorder trims and YouTube drafts |

---

## Testing, CI & Health Check

Cross-platform unit tests run on both Linux (GitHub Actions CI) and Windows without a GPU, Neo4j, or desktop automation APIs:

```powershell
# Run full health check (Windows live stack)
.\.venv\Scripts\python.exe check_health.py

# Run lint, compile check, and unit tests
ruff check .
python -m compileall -q .
python -m pytest -v
```

GitHub Actions (`.github/workflows/ci.yml`) runs `ruff check .`, `python -m compileall -q .`, and `python -m pytest` on every push and pull request.

---

## Known Limitations & Roadmap

Honest list of what still needs work:

* **Windows 11 only for desktop automation** — Demo Mode, setup wizard, core memory, routing, security, and tests are cross-platform, while audio (`pycaw`), brightness, window automation (`pywinauto`/`pywin32`), and WhatsApp Desktop require Windows.
* **Flat root layout & large single-file modules** — Planned refactor to a `src/jarvis/` package layout and splitting `jarvis_brain.py`, `hud/jarvis_hud.html`, and `hud/hologram_3d.html` into smaller modular files.
* **Unified API & true SSE streaming** — Planned consolidation of `:8095` and `:8096` behind FastAPI with native token-by-token streaming.
* **Offline frontend assets** — `hud/jarvis_hud.html` and `hud/hologram_3d.html` currently load Three.js and MediaPipe from public CDNs; bundling them locally will make the HUD work fully air-gapped.
* **WhatsApp Desktop UI fragility** — Marked experimental because desktop UI updates can shift coordinates.

---

## License

MIT — see [LICENSE](LICENSE).
