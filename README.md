# Jarvis - Local-First Windows AI Assistant

A personal AI assistant running locally on Windows 11, combining **MiniCPM-o 4.5** (via `llama.cpp` + Vulkan) and **FRIDA** intent/contact routing with Gmail, Google Calendar, SQLite contact memory, and native Win32 WhatsApp Desktop automation.

## Capabilities

- **Dual-Model Local AI Routing:** Uses **FRIDA** (`decider.py`) for fast intent classification and contact disambiguation, paired with **MiniCPM-o 4.5** (`http://127.0.0.1:8080/v1`) for structured JSON extraction, summarization, and conversation.
- **Hands-Free WhatsApp Messaging (`wa_send.ps1`):** Launches `whatsapp://` deep links, detects the visible Windows 11 WhatsApp window via native Win32 P/Invoke (`EnumWindows`, `AttachThreadInput`, `SetForegroundWindow`), and dispatches messages automatically using 64-bit `SendInput`.
- **Gmail Triage & Threaded Replies (`jarvis_inbox.py`):** Fetches inbox messages, filters real human emails requiring action from automated noise, summarizes threads, and sends RFC 2822 replies (`In-Reply-To`, `References`, `threadId`).
- **Google Calendar & Recurrence (`jarvis_calendar.py`):** Lists upcoming events in a day-grouped ASCII table, creates one-off or recurring (`RRULE:FREQ=DAILY` / `RRULE:FREQ=WEEKLY`) events, supports multi-slot weekly class schedules, and updates or cancels events by row number.
- **Persistent Contact & Turn Memory (`memory_store.py`):** Stores contact aliases (e.g., `mummy`), relationships, notes, and interaction frequencies in SQLite, alongside rolling session context for follow-up commands.
- **Web Search:** Converts natural prompts into search queries, opens results in the browser, and summarizes top snippets via DuckDuckGo (`ddgs`).

## Project Structure

| File | Role |
| :--- | :--- |
| `jarvis_brain.py` | Main CLI loop, session state buffers, LLM orchestration, and command handlers |
| `decider.py` | Local FRIDA intent router and multi-choice contact disambiguator |
| `jarvis_inbox.py` | Gmail OAuth 2.0 client, MIME body extractor, and threaded email sender |
| `jarvis_calendar.py` | Google Calendar OAuth 2.0 client with IPv4 enforcement and `RRULE` support |
| `wa_send.ps1` | PowerShell + C# Win32 window focus and hardware `SendInput` automation for WhatsApp |
| `memory_store.py` | SQLite-backed contact alias, relationship, and usage memory |
| `contacts_store.py` | Phone number normalization and contact syncing |

## Setup

1. Start the local LLM server (`llama.cpp` serving MiniCPM-o 4.5 on `http://127.0.0.1:8080/v1`).
2. Install Python dependencies:

        pip install -r requirements.txt

3. Configure Google OAuth (Gmail & Calendar):
   - Create a Desktop App OAuth client in Google Cloud Console with **Gmail API** and **Google Calendar API** enabled.
   - Save the downloaded JSON as `credentials.json` in the project root (ignored by Git).
   - Run `python jarvis_inbox.py` and `python jarvis_calendar.py` once to complete browser sign-in and generate `token.json` and `calendar_token.json`.
4. Run Jarvis:

        python jarvis_brain.py
