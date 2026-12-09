# Jarvis - Local-First Windows AI Assistant

A personal AI assistant running locally on Windows 11, combining **MiniCPM-o 4.5** (via `llama.cpp` + Vulkan) and **FRIDA** intent/contact routing with Gmail, Google Calendar, SQLite contact memory, native Win32 WhatsApp Desktop automation, and Windows PC/file control.

## Capabilities

- **Dual-Model Local AI Routing:** Uses **FRIDA** (`decider.py`) for fast intent classification and contact disambiguation, paired with **MiniCPM-o 4.5** (`http://127.0.0.1:8080/v1`) for structured JSON extraction, summarization, and conversation.
- **PC Control, App/Web Launcher & Fuzzy File Search (`jarvis_pc.py`):**
  - Indexes local drives into SQLite (`file_index.db`) for sub-second fuzzy file search with numbered follow-up actions (`open file 1`, `open folder 2`, `copy path 1`).
  - Launches any installed Win32 or Microsoft Store app (`Get-StartApps` / `shell:AppsFolder`), local folders, portable `.exe` files, and websites/URLs (`open github`, `open youtube`).
  - Controls Windows system volume, mute, media playback, screen lock, display sleep, screenshots, and live RAM/storage/battery status via Win32 APIs.
- **Hands-Free WhatsApp Messaging (`wa_send.ps1`):** Launches `whatsapp://` deep links, focuses the visible Windows 11 WhatsApp window via native C# Win32 P/Invoke (`EnumWindows`, `AttachThreadInput`, `SetForegroundWindow`), and sends messages automatically with 64-bit `SendInput`.
- **Gmail Triage & Threaded Replies (`jarvis_inbox.py`):** Fetches inbox messages, filters real human emails requiring action from automated noise, summarizes threads, and sends RFC 2822 replies (`In-Reply-To`, `References`, `threadId`).
- **Google Calendar & Recurrence (`jarvis_calendar.py`):** Displays upcoming events in a day-grouped ASCII table, creates one-off or recurring (`RRULE:FREQ=DAILY` / `RRULE:FREQ=WEEKLY`) events, splits multi-slot weekly class schedules, and updates or cancels events by row number.
- **Persistent Contact & Turn Memory (`memory_store.py`):** Stores contact aliases (e.g., `mummy`), relationships, notes, and interaction frequencies in SQLite, alongside rolling session context for follow-up commands.
- **Web Search:** Converts natural prompts into search queries, opens results in the browser, and summarizes top snippets via DuckDuckGo (`ddgs`).

## Project Structure

| File | Role |
| :--- | :--- |
| `jarvis_brain.py` | Main CLI loop, session state buffers, LLM orchestration, and command handlers |
| `decider.py` | Local FRIDA intent router and multi-choice contact disambiguator |
| `jarvis_pc.py` | SQLite fuzzy file indexer, Win32/Store app & URL launcher, and system/media controls |
| `jarvis_inbox.py` | Gmail OAuth 2.0 client, MIME body extractor, and threaded email sender |
| `jarvis_calendar.py` | Google Calendar OAuth 2.0 client with IPv4 enforcement and `RRULE` support |
| `wa_send.ps1` | PowerShell + C# Win32 window focus and hardware `SendInput` automation for WhatsApp |
| `memory_store.py` | SQLite-backed contact alias, relationship, and usage memory |
| `contacts_store.py` | Phone number normalization and contact syncing |
| `start_jarvis.ps1` | Startup launcher script for the local Jarvis environment |

## Setup

1. **Start the local LLM server** (`llama.cpp` serving MiniCPM-o 4.5 on `http://127.0.0.1:8080/v1`).
2. **Install Python dependencies:**

        pip install -r requirements.txt

3. **Configure Google OAuth (Gmail & Calendar):**
   - Create a Desktop App OAuth client in Google Cloud Console with **Gmail API** and **Google Calendar API** enabled.
   - Save the downloaded JSON as `credentials.json` in the project root (ignored by Git).
   - Run `python jarvis_inbox.py` and `python jarvis_calendar.py` once to complete browser sign-in and generate `token.json` and `calendar_token.json`.
4. **Run Jarvis:**

        python jarvis_brain.py

## Example Commands

- **Files & Apps:** `find signals pdf`, `open file 1`, `open folder 2`, `open vscode`, `open github`, `system status`, `set volume to 40`
- **WhatsApp:** `send whatsapp message to mummy reaching home in 15 mins`
- **Gmail:** `check my emails`, `summarize email 2`, `reply to email 2 saying I will share the update tonight`
- **Calendar:** `show my schedule`, `schedule DSP class every Monday and Wednesday at 10 am`, `cancel event 3`
- **Web Search:** `search latest llama.cpp vulkan benchmarks`
