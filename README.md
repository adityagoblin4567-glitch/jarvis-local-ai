# Jarvis Local AI

[![CI](https://github.com/adityagoblin4567-glitch/jarvis-local-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/adityagoblin4567-glitch/jarvis-local-ai/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Platform Windows 11](https://img.shields.io/badge/platform-Windows%2011-0078D6)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A local-first Windows 11 AI assistant that pairs a self-hosted LLM (**MiniCPM-o 4.5** via `llama.cpp`) with **Hybrid Vector + Neo4j GraphRAG memory**, Gmail/Calendar/WhatsApp/OBS/YouTube desktop automation, an OpenAI-compatible bridge for **Open WebUI**, and an interactive **3D Hologram HUD**.

Built as a daily-driver personal assistant where prompts, memories, and desktop actions stay private on your machine by default—routing to cloud models only when you explicitly ask or trigger grounded web/coding workflows.

<!--
### Demo & Screenshots

Record a 20–30 second clip showing the HUD, live WebSocket telemetry, and a memory recall / automation flow, save it to `docs/demo.gif` (and optionally `docs/hud.png`), then uncomment below:

![Jarvis Local AI Demo](docs/demo.gif)
-->

---

## Engineering Highlights

* **Hybrid Vector + 2-Hop GraphRAG with Graceful Degradation** — Embeds memories locally on CPU with `BAAI/bge-small-en-v1.5` (via lightweight `fastembed` ONNX, with `transformers` and lexical fallbacks) inside **SQLite WAL**, and extracts entity-relationship triples into **Neo4j** for 2-hop graph recall. If Neo4j is stopped or unconfigured, recall degrades cleanly to vector/lexical search without breaking chat. Deleting a memory (`forget memory <#>`) cleans both SQLite and Neo4j edges/orphaned nodes tied only to that memory.
* **Defense-in-Depth Localhost API Security (`jarvis_security.py`)** — Every local HTTP and WebSocket server enforces strict `Host` validation, an origin allow-list (`127.0.0.1` / `localhost` on configured ports), and constant-time (`hmac.compare_digest`) Bearer/query token auth backed by an auto-generated secret in `config/api_token.txt`. HUD pages inject the token server-side with `</` script-breakout escaping. Logs redact secrets/query tokens, and file endpoints confine access to allowed directories and block sensitive home paths.
* **Privacy-First Hybrid Cloud Routing (`jarvis_router.py`)** — Keeps prompts local on `llama.cpp` by default. Escalates to **Gemini** (with Google Search grounding) or **Claude** only on explicit prefixes (`@gemini`, `@claude`), image inputs, or narrow keyword sets (live web queries or heavy refactoring/edit plans). Force local anytime with `@local`.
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
        LLAMA["llama.cpp (:8080) - MiniCPM-o 4.5"]
        CLOUD["Gemini / Claude APIs (Optional)"]
    end

    subgraph Automation["Windows & External Integrations"]
        GGL["Gmail & Google Calendar (OAuth)"]
        WA["WhatsApp Desktop & Media"]
        PC["Audio, Brightness, Macros, PDF, Vision"]
        OBS["OBS WebSocket (:4455, Optional) & YouTube Queue"]
    end

    OWU --> API
    HUD --> API
    HUD --> WS
    H3D --> UPG
    H3D --> WS
    TG <--> API

    API --> SEC
    UPG --> SEC
    WS --> SEC

    API --> MEM
    MEM --> NEO
    API --> RTR
    UPG --> RTR
    RTR --> LLAMA
    RTR --> CLOUD

    API --> GGL
    API --> WA
    API --> PC
    UPG --> OBS
```

### Service & Port Map

| Service | Endpoint | Role |
| :--- | :--- | :--- |
| **Open WebUI** | `http://127.0.0.1:3000` | Browser chat frontend (connects to `:8095/v1` as model `jarvis-local`) |
| **Jarvis Core API + HUD** | `http://127.0.0.1:8095` | Zero-framework OpenAI-compatible bridge (`/v1/*`) and 2D/Core HUD (`/hud`) |
| **Jarvis Upgrades API** | `http://127.0.0.1:8096` | Hybrid router, audio presets, macros, recorder, YouTube drafts, `/hud/3d`, `/health` |
| **Jarvis WS Bridge** | `ws://127.0.0.1:8765` | Real-time telemetry, gesture events, and panel state sync |
| **MiniCPM-o 4.5 (`llama.cpp`)** | `http://127.0.0.1:8080` | Primary local LLM inference server |
| **Neo4j** *(optional)* | `bolt://127.0.0.1:7687` | Entity-relationship knowledge graph for 2-hop recall |
| **OBS WebSocket** *(optional)* | `ws://127.0.0.1:4455` | Scene control, recording status, and clip capture |

---

## Core Capabilities

* **Memory & GraphRAG** — `jarvis_memory.py`, `jarvis_graph.py`, `memory_store.py`, `contacts_store.py`. Passive background extraction, deduplicated SQLite WAL storage, local CPU embeddings, 2-hop Neo4j graph traversal, and synchronized deletion.
* **HUD & 3D Workbench** — `hud/jarvis_hud.html`, `hud/hologram_3d.html`, `jarvis_hud_api.py`, `jarvis_bridge.py`. Live system telemetry, single shared WebSocket event bus, 3D scene workbench, and quick-access orbiting nodes (on `/hud`, Open WebUI is launched from the orbiting **`OPENUI`** dot on the `CORE` panel).
* **Productivity & Messaging** — `jarvis_inbox.py`, `jarvis_calendar.py`, `jarvis_google_auth.py`, `jarvis_briefing.py`, `jarvis_pdf.py`, `jarvis_whatsapp_call.py`, `jarvis_wa_media.py`, `wa_send.ps1`. Shared Google OAuth flow for Gmail and Calendar, daily briefings, PDF ingestion, and WhatsApp Desktop drafting/calling with confirmation gates enabled by default.
* **Media, Gaming & PC Control** — `jarvis_audio.py`, `jarvis_brightness.py`, `jarvis_macros.py`, `jarvis_pc.py`, `jarvis_recorder.py`, `jarvis_youtube.py`, `jarvis_vision.py`, `jarvis_web.py`, `jarvis_wake_oww.py`, `jarvis_tray.py`, `valo_mode.ps1`, `jarvis_mode.ps1`. Per-app volume presets, macros, screen/window automation, optional wake word (`openwakeword`), game-mode toggling, OBS recording trims, and approval-gated YouTube draft uploads.
* **Remote Control via Telegram** — `jarvis_notify.py`. Outbound alerts and remote commands strictly locked to `TELEGRAM_ALLOWED_CHAT_ID`.

---

## Quick Start (Windows 11)

### 1. Clone & Create a Virtual Environment

```powershell
git clone https://github.com/adityagoblin4567-glitch/jarvis-local-ai.git
cd jarvis-local-ai
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Point launchers at your chosen interpreter (useful if you use a custom venv path)
$env:JARVIS_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
```

Install optional feature extras as needed:

```powershell
# All extras via pyproject.toml (editable install):
.\.venv\Scripts\python.exe -m pip install -e ".[ml,cloud,pdf,obs,voice,tray,windows,dev]"

# Or just the common cloud + Windows desktop packages:
.\.venv\Scripts\python.exe -m pip install google-genai anthropic pywinauto pywin32
```

### 2. Configure Environment & Security Token

```powershell
Copy-Item .env.example .env
Copy-Item start_llama.example.ps1 start_llama.ps1
```

Edit `.env` with only the optional integrations you use. Leave `JARVIS_TOKEN` blank to auto-generate a random 32-byte URL-safe token at `config/api_token.txt` on first start.

### 3. Connect Open WebUI *(Optional)*

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
$env:DATA_DIR = "$env:USERPROFILE\.open-webui"
uvx --python 3.12 open-webui@latest serve --host 127.0.0.1 --port 3000
```

In Open WebUI (**Admin Panel → Settings → Connections**), add an OpenAI-Compatible connection:

* **URL:** `http://127.0.0.1:8095/v1`
* **API Key:** value from `config/api_token.txt` (or `JARVIS_TOKEN` in `.env`)
* **Model:** `jarvis-local`

### 4. Start, Verify & Stop

> Windows PowerShell often blocks unsigned local `.ps1` scripts by default, so invoke launchers with `-ExecutionPolicy Bypass`:

```powershell
# Start Open WebUI, :8095, :8096, :8765, tray (Stage 1), then llama.cpp & Neo4j (Stage 2)
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_jarvis_web.ps1

# Verify ports, Python packages, .env keys (presence only), config files, and :8096/health
& $env:JARVIS_PYTHON check_health.py

# Cleanly stop Jarvis-owned background processes
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop_jarvis_web.ps1
```

---

## Configuration & Safety Flags

All variables live in `.env` (copied from [`.env.example`](.env.example)). Side-effecting actions default to **safe / confirm-first**.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `JARVIS_TOKEN` | *(auto)* | Shared Bearer token; auto-generated in `config/api_token.txt` if blank |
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
& $env:JARVIS_PYTHON check_health.py

# Run lint, compile check, and unit tests
ruff check .
python -m compileall -q .
python -m pytest -v
```

GitHub Actions (`.github/workflows/ci.yml`) runs `ruff check .`, `python -m compileall -q .`, and `python -m pytest` on every push and pull request.

---

## Example Prompts

* **Private local recall:** `"Remember that my capstone demo is on Friday at 3 PM"` → later: `"When is my capstone demo?"` or `"forget memory 1"`
* **Explicit routing:** `"@gemini latest Python 3.13 release highlights"` · `"@claude refactor this ffmpeg trim pipeline"` · `"@local summarize my notes"`
* **Draft-first automation:** `"Draft a WhatsApp message to Rohan saying I'm running 10 minutes late"` · `"Draft an email to Prof. Sharma about Friday's meeting"` · `"Check my calendar for tomorrow"`
* **Media & PC control:** `"Set Spotify volume to 35%"` · `"Switch to Valorant mode"` · `"Create a YouTube draft from my latest clip"`

---

## Project Structure

```text
jarvis-local-ai/
├── Core Services
│   ├── jarvis_api.py               # OpenAI-compatible bridge (:8095) & /hud server
│   ├── jarvis_upgrades_server.py   # Hybrid router, audio, OBS, YT & /hud/3d (:8096)
│   ├── jarvis_bridge.py            # WebSocket live telemetry & event bus (:8765)
│   ├── jarvis_security.py          # Host, Origin, Bearer/query token & HTML injector
│   └── jarvis_brain.py             # Core orchestration loop and tool dispatch
├── Memory & Routing
│   ├── jarvis_memory.py            # SQLite WAL + bge-small-en-v1.5 embeddings
│   ├── jarvis_graph.py             # Optional Neo4j 2-hop knowledge graph
│   ├── memory_store.py             # Structured preference/fact storage
│   ├── jarvis_router.py            # Local-first routing (llama.cpp / Gemini / Claude)
│   └── decider.py                  # Lightweight intent decision helper
├── Integrations & PC Automation
│   ├── jarvis_google_auth.py       # Shared Google OAuth2 helper
│   ├── jarvis_inbox.py             # Gmail read/draft/send
│   ├── jarvis_calendar.py          # Google Calendar management
│   ├── jarvis_whatsapp_call.py     # WhatsApp Desktop calling (confirmation-gated)
│   ├── jarvis_wa_media.py          # WhatsApp media handling
│   ├── contacts_store.py           # Local contact normalization & lookup
│   ├── jarvis_notify.py            # Telegram bot alerts (single allowed chat ID)
│   ├── jarvis_commands.py          # Command parser & safe action dispatch
│   ├── jarvis_audio.py             # Per-app volume control & presets
│   ├── jarvis_brightness.py        # Display brightness control
│   ├── jarvis_macros.py            # Configurable action macros
│   ├── jarvis_pc.py                # Windows PC & process helpers
│   ├── jarvis_pdf.py               # Local PDF parsing & search
│   ├── jarvis_recorder.py          # OBS WebSocket & clip trimming
│   ├── jarvis_youtube.py           # Deduped, approval-gated resumable YT uploads
│   ├── jarvis_vision.py            # Screen/image capture helpers
│   ├── jarvis_web.py               # Web search helper (ddgs)
│   ├── jarvis_briefing.py          # Scheduled daily briefings
│   ├── jarvis_openwebui.py         # Open WebUI client helper
│   ├── jarvis_wake_oww.py          # Optional openwakeword listener
│   └── jarvis_tray.py              # System tray controller
├── HUD
│   ├── hud/jarvis_hud.html         # 2D/Core interactive HUD dashboard
│   ├── hud/hologram_3d.html        # 3D Hologram workbench
│   └── jarvis_hud_api.py           # HUD file/path-confined backend endpoints
├── Launchers & Utilities
│   ├── start_jarvis_web.ps1        # Two-stage SSD-aware full-stack launcher
│   ├── stop_jarvis_web.ps1         # Clean process shutdown
│   ├── start_jarvis.ps1            # Core CLI launcher
│   ├── start_llama.example.ps1     # Template for local llama.cpp server
│   ├── jarvis_mode.ps1 / valo_mode.ps1
│   ├── jarvis_wake.ps1 / jarvis_3d_voice.ps1 / wa_send.ps1
│   ├── launch_jarvis_hud.ps1 / launch_jarvis_hud.vbs
│   ├── install_autostart.ps1 / register_briefing_task.ps1
│   ├── check_health.py             # Live ports, packages, .env & config check
│   ├── jarvis_config.py            # Paths & typed env access
│   └── jarvis_utils.py             # JSON extraction, redaction, path & TTL helpers
└── Tests & CI
    ├── tests/test_core_fixes.py    # Cross-platform unit tests
    ├── pyproject.toml              # Packaging, optional extras, pytest & ruff config
    └── .github/workflows/ci.yml    # GitHub Actions lint, compileall & pytest
```

---

## Known Limitations & Roadmap

Honest list of what still needs work:

* **Windows 11 only for desktop automation** — Core memory, routing, security, and tests are cross-platform, while audio (`pycaw`), brightness, window automation (`pywinauto`/`pywin32`), and WhatsApp Desktop require Windows.
* **Flat root layout & large single-file modules** — Planned refactor to a `src/jarvis/` package layout and splitting `jarvis_brain.py`, `hud/jarvis_hud.html`, and `hud/hologram_3d.html` into smaller modular files.
* **Unified API & true SSE streaming** — Planned consolidation of `:8095` and `:8096` behind FastAPI with native token-by-token streaming.
* **Offline frontend assets** — `hud/jarvis_hud.html` and `hud/hologram_3d.html` currently load Three.js and MediaPipe from public CDNs; bundling them locally will make the HUD work fully air-gapped.

---

## License

MIT — see [LICENSE](LICENSE).
