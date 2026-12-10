# Jarvis Local AI (`jarvis-local-ai`)

A local-first Windows 11 AI assistant combining a Vulkan-accelerated local LLM (**MiniCPM-o 4.5** via `llama.cpp`), **FRIDA** intent routing, **Hybrid Vector + Neo4j GraphRAG long-term memory**, **Gmail / Google Calendar / WhatsApp Desktop / Windows PC automation**, and a browser chat interface powered by **Open WebUI**.

---

## Architecture

```text
  [ Jarvis.exe / start_jarvis_web.ps1 ] ??? Silent background startup (logs in ./logs/)
                                                ?
                                                ?
  Open WebUI ([http://127.0.0.1:3000](http://127.0.0.1:3000))
        ?  OpenAI-compatible Chat Completions API (SSE streaming)
        ?
  jarvis_api.py ([http://127.0.0.1:8095/v1](http://127.0.0.1:8095/v1)) ??? Filters UI title/tag prompts & formats ASCII tables
        ?
        ?
  jarvis_brain.py (Central Orchestrator)
        ???? Deterministic Pre-Routers + FRIDA (decider.py)
        ???? MiniCPM-o 4.5 via llama.cpp Vulkan (127.0.0.1:8080)
        ???? Hybrid Memory ??? jarvis_memory.py (SQLite + BGE) + jarvis_graph.py (Neo4j :7687)
        ???? Productivity  ??? jarvis_inbox.py (Gmail) + jarvis_calendar.py (Calendar)
        ???? Messaging     ??? wa_send.ps1 (Win32 WhatsApp) + memory_store.py (SQLite Contacts)
        ???? Windows PC    ??? jarvis_pc.py + file_index.db (SQLite fuzzy file search)
```

---

## Key Capabilities

* **Hybrid GraphRAG Long-Term Memory (`jarvis_memory.py` + `jarvis_graph.py`)**
  * **Semantic Vector Recall:** Stores facts in `semantic_memory.db` using local CPU embeddings (`BAAI/bge-small-en-v1.5`, 384-dim) with automatic deduplication (>= 0.92 cosine similarity) and lexical fallback.
  * **2-Hop Knowledge Graph:** Extracts entity-relationship triples into **Neo4j** (`bolt://127.0.0.1:7687`) so Jarvis connects separate facts across hops (e.g., *Prof. Verma -> Microprocessor Lab -> 8086 Kit*). Gracefully degrades to vector-only mode if Neo4j is stopped.
  * **Synced Cleanup:** `forget memory <#>` removes both the SQLite entry and any Neo4j edges/orphaned nodes owned by that memory.
* **Open WebUI Browser Frontend (`jarvis_api.py`)**
  * Zero-dependency OpenAI-compatible bridge exposing `/v1/models` (`jarvis-local`) and `/v1/chat/completions`.
  * Routes Open WebUI's background title/tag/follow-up prompts directly to `llama.cpp` so they never trigger real-world tools, and wraps bordered ASCII tables in Markdown code blocks for clean alignment.
* **One-Click Silent Windows Launchers (`start_jarvis_web.ps1` / `stop_jarvis_web.ps1`)**
  * Starts `llama`, `jarvis_api.py`, and Open WebUI hidden in the background without duplicate instances, waits for readiness, and opens `http://127.0.0.1:3000`.
  * Easily compiled into native windowless desktop executables (`Jarvis.exe` and `Stop-Jarvis.exe`) using Windows' built-in `csc.exe`.
* **Productivity, Messaging & PC Automation**
  * **Gmail (`jarvis_inbox.py`)** & **Google Calendar (`jarvis_calendar.py`)** via local OAuth 2.0.
  * **WhatsApp Desktop (`wa_send.ps1`)** via PowerShell + Win32 P/Invoke UI automation with contact alias resolution (`memory_store.py`).
  * **Windows PC Control & Instant File Search (`jarvis_pc.py`)** with a fast SQLite fuzzy drive index (`file_index.db`).

---

## Project Structure

| File | Description |
| :--- | :--- |
| `jarvis_brain.py` | Central router, conversation state manager, and tool orchestrator |
| `decider.py` | FRIDA-based intent classifier |
| `jarvis_memory.py` | SQLite + `BAAI/bge-small-en-v1.5` semantic vector memory |
| `jarvis_graph.py` | Neo4j Knowledge Graph driver, 2-hop Cypher queries, and synced deletion |
| `jarvis_api.py` | OpenAI-compatible HTTP/SSE bridge for Open WebUI (port `8095`) |
| `jarvis_inbox.py` | Gmail OAuth 2.0 triage, reading, replying, and sending |
| `jarvis_calendar.py` | Google Calendar scheduling and recurrence management |
| `jarvis_pc.py` | System telemetry, app/web launching, and SQLite fuzzy file search |
| `memory_store.py` | SQLite contact directory and alias resolver |
| `wa_send.ps1` | Win32 WhatsApp Desktop automation script |
| `start_jarvis_web.ps1` | Silent background launcher for `llama`, `jarvis_api.py`, and Open WebUI |
| `stop_jarvis_web.ps1` | Clean shutdown script targeting only ports `3000`, `8095`, and `8080` |
| `.env.example` | Template for Neo4j connection credentials |
| `start_llama.example.ps1` | Template for your local `llama.cpp` server command |

---

## Service & Port Map

| Service | Address | Purpose |
| :--- | :--- | :--- |
| **Open WebUI** | `http://127.0.0.1:3000` | Browser chat frontend |
| **Jarvis API Bridge** | `http://127.0.0.1:8095/v1` | OpenAI-compatible bridge (`jarvis-local`) |
| **MiniCPM-o 4.5 (`llama`)** | `http://127.0.0.1:8080` | Local Vulkan LLM backend |
| **Neo4j** | `bolt://127.0.0.1:7687` | Knowledge Graph storage (optional) |

---

## Setup Guide (Windows 11)

### 1. Python Environment & Local LLM
```powershell
pip install -r requirements.txt
Copy-Item start_llama.example.ps1 start_llama.ps1
```
Edit `start_llama.ps1` if you want to customize the model quantization, GPU layers (`-ngl`), or context size (`-c`).

### 2. Neo4j Knowledge Graph (Optional)
1. Install **Neo4j Desktop**, create a local instance named `jarvis` on default Bolt port `7687`, and start it.
2. Copy `.env.example` to `.env` and set your `NEO4J_PASSWORD`.
3. Verify connectivity:
   ```powershell
   python jarvis_graph.py
   ```

### 3. Open WebUI Frontend (Isolated via `uvx`)
Install `uv` and launch Open WebUI in an isolated Python 3.12 environment on port `3000`:
```powershell
powershell -ExecutionPolicy ByPass -c "irm [https://astral.sh/uv/install.ps1](https://astral.sh/uv/install.ps1) | iex"
$env:DATA_DIR = "$env:USERPROFILE\.open-webui"
uvx --python 3.12 open-webui@latest serve --host 127.0.0.1 --port 3000
```
In Open WebUI (**Admin Panel -> Settings -> Connections**), add an **OpenAI-Compatible (Chat Completions)** connection:
* **URL:** `http://127.0.0.1:8095/v1`
* **API Key:** `jarvis-local`
* Save, start a new chat, and select **`jarvis-local`**.

### 4. One-Click Desktop Launchers
Run `.\start_jarvis_web.ps1` to launch all services silently in the background (logs write to `.\logs\`), and `.\stop_jarvis_web.ps1` to stop them. To pin a native `.exe` to your Windows Taskbar, compile a windowless wrapper with `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /target:winexe`.

---

## Example Prompts

* **Hybrid Memory:**
  * `remember that Prof. Verma teaches Microprocessor Lab`
  * `remember that Microprocessor Lab viva is on 16 December and requires the 8086 kit`
  * `recall what I need to bring for Prof. Verma`
  * `show graph` / `list memories` / `forget memory 1`
* **Productivity & PC:**
  * `show my schedule` / `check gmail` / `system status` / `open github`
