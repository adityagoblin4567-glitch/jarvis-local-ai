import sys
import base64
import json
import os
import re
import subprocess
import textwrap
import urllib.parse
import webbrowser
from datetime import datetime, timedelta

os.environ.setdefault("TRITON_DEFAULT_FP_FUSION", "1")

import requests
try:
    from transformers import logging as hf_logging
    hf_logging.set_verbosity_error()
except ImportError:
    hf_logging = None

from contacts_store import normalize_phone
from decider import get_pipeline, route
from jarvis_config import get_bool, get_env
from jarvis_google_auth import get_google_service
from jarvis_utils import ORDINAL_WORDS, extract_json_object, get_logger
from jarvis_calendar import create_event, delete_event, list_events, update_event
from jarvis_briefing import build_briefing, is_briefing_request
from jarvis_web import is_web_search_request, search_and_answer
from jarvis_vision import handle_vision_request, is_vision_screen_request
from jarvis_pdf import handle_pdf_request, is_pdf_request
from jarvis_wa_media import (
    handle_pending_wa_media,
    has_pending_wa_media,
    looks_like_wa_media_request,
    start_wa_media_flow,
)
from jarvis_inbox import fetch_emails, open_email, reply_to_email, send_email
from jarvis_memory import (
    add_memory,
    build_recalled_context,
    clear_chat_history,
    delete_memory,
    format_memories_table,
    list_memories,
    load_recent_chat_history,
    maybe_extract_passive_memory,
    save_chat_turn,
    search_memories,
)
from jarvis_graph import (
    delete_memory_links,
    format_graph_links,
    list_graph_links,
    query_graph,
    upsert_triples,
)
from jarvis_pc import (
    close_app,
    copy_path_to_clipboard,
    format_files_table,
    fuzzy_search_files,
    launch_app_or_folder,
    open_file_or_folder,
    rebuild_index,
    reveal_in_explorer,
    run_system_action,
)
from memory_store import (
    add_note,
    add_relation,
    find_or_create_by_phone,
    learn_alias,
    record_usage,
    resolve_contact,
    sync_contacts,
)

import threading as _threading
import time as _time

_log = get_logger("JarvisBrain")
LLM_URL = get_env("LLM_URL", "http://127.0.0.1:8080/v1").rstrip("/")

# Override any of these in .env (CONFIRM_WHATSAPP / CONFIRM_EMAIL / CONFIRM_CALENDAR)
CONFIRM_WHATSAPP = get_bool("CONFIRM_WHATSAPP", True)
CONFIRM_EMAIL = get_bool("CONFIRM_EMAIL", True)
CONFIRM_CALENDAR = get_bool("CONFIRM_CALENDAR", True)

_PENDING_LOCK = _threading.Lock()
_PENDING_ACTION: dict | None = None
_PENDING_TTL_SEC = 300.0
_CONFIRM_WORDS = frozenset({"confirm", "yes", "y", "send", "send it", "approve", "proceed", "go ahead", "do it"})
_CANCEL_WORDS = frozenset({"cancel", "no", "n", "abort", "stop", "never mind", "nevermind"})


def _queue_pending_action(label: str, action_fn) -> str:
    """Queue a confirmation-gated action so web UI / Open WebUI users can reply confirm or cancel."""
    global _PENDING_ACTION
    with _PENDING_LOCK:
        _PENDING_ACTION = {"label": label, "fn": action_fn, "ts": _time.time()}
    return "Reply `confirm` (or `yes`) to proceed, or `cancel` to abort. (Expires in 5 minutes.)"


def _handle_pending_action(text: str) -> str | None:
    """Execute or cancel a queued web confirmation action if the user replies confirm/cancel."""
    global _PENDING_ACTION
    low = (text or "").strip().lower().rstrip(".!")
    if low not in _CONFIRM_WORDS and low not in _CANCEL_WORDS:
        # The user moved on: a later "yes" must not fire this old action.
        with _PENDING_LOCK:
            _PENDING_ACTION = None
        return None
    with _PENDING_LOCK:
        pending = _PENDING_ACTION
        if pending is None:
            return None
        _PENDING_ACTION = None
    if (_time.time() - pending["ts"]) > _PENDING_TTL_SEC:
        return f"Pending action expired ({pending['label']}). Please ask again if you still want to run it."
    if low in _CANCEL_WORDS:
        return f"Cancelled: {pending['label']}."
    try:
        return str(pending["fn"]())
    except Exception as e:
        return f"Failed to execute confirmed action ({pending['label']}): {e}"

LAST_EMAILS: list[dict] = []
LAST_EVENTS: list[dict] = []
LAST_FILES: list[dict] = []
LAST_MEMORIES: list[dict] = []
CHAT_HISTORY: list[dict] = load_recent_chat_history(limit=10)
LAST_WA_DRAFT: dict = {"contact": "", "phone": "", "label": "", "message": ""}

PERSONA = (
    "You are Idus, a sharp, witty personal assistant running locally on the user's laptop. "
    "Your current tools are: managing Google Calendar (viewing schedule, adding, rescheduling, and canceling events), "
    "reading Gmail, identifying emails that need a reply, replying to Gmail threads, "
    "sending Gmail emails directly, sending WhatsApp messages and calls using personal contact memory, "
    "remembering facts/relationships about contacts, searching the web with summaries, fast fuzzy file search across local Windows drives, "
    "launching/closing apps and folders, OBS recording and AI highlight video editing, and controlling PC volume/media/screen lock/system stats, plus general chat/help. "
    "Keep replies concise and helpful with dry humor. Never put jokes inside formal emails unless asked."
)


INTERACTIVE_CLI = (
    not any("jarvis_api" in str(a).lower() or "uvicorn" in str(a).lower() for a in sys.argv)
    and bool(sys.stdin and sys.stdin.isatty())
)


def _cli_input(prompt: str = "") -> str:
    if not INTERACTIVE_CLI:
        return ""
    return input(prompt)


def _open_uri(uri: str) -> None:
    if hasattr(os, "startfile"):
        os.startfile(uri)  # type: ignore[attr-defined]
    else:
        webbrowser.open(uri)


def _clean_reply(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = text.replace("<think>", "").replace("</think>", "").strip()
    return text


def _try_cloud_llm(prompt: str, system: str, messages: list[dict], preferred: str = "") -> str | None:
    """Call Gemini or Claude directly via jarvis_router without recursing back into :8095."""
    has_gemini = bool(get_env("GEMINI_API_KEY") or get_env("GOOGLE_API_KEY"))
    has_claude = bool(get_env("ANTHROPIC_API_KEY"))
    order = []
    if preferred == "gemini" and has_gemini:
        order.append("gemini")
    elif preferred == "claude" and has_claude:
        order.append("claude")
    else:
        if has_gemini:
            order.append("gemini")
        if has_claude:
            order.append("claude")
    if not order:
        return None
    import jarvis_router

    clean_prompt = re.sub(r"^@(gemini|claude|local)\s+", "", prompt.strip(), flags=re.IGNORECASE)
    for provider in order:
        try:
            if provider == "gemini":
                res = jarvis_router._call_gemini(clean_prompt, system=system, messages=messages)
            else:
                res = jarvis_router._call_claude(clean_prompt, system=system, messages=messages)
            if res.get("ok") and res.get("reply"):
                return _clean_reply(res["reply"])
        except Exception as exc:
            _log.warning("Cloud provider %s failed: %s", provider, exc)
    return None


def ask_llm(
    system: str,
    user: str,
    temperature: float = 0.4,
    max_tokens: int = 512,
    use_history: bool = False,
    recalled_context: str | None = None,
) -> str:
    sys_prompt = system
    if use_history:
        recalled = recalled_context if recalled_context is not None else build_recalled_context(user, top_k=4)
        if recalled:
            sys_prompt = f"{system}\n\n{recalled}"
    messages = [{"role": "system", "content": sys_prompt}]
    if use_history and CHAT_HISTORY:
        messages.extend(CHAT_HISTORY[-6:])
    messages.append({"role": "user", "content": user})

    low_user = (user or "").lstrip().lower()
    if low_user.startswith("@gemini"):
        cloud = _try_cloud_llm(user, sys_prompt, messages, preferred="gemini")
        if cloud:
            return cloud
    elif low_user.startswith("@claude"):
        cloud = _try_cloud_llm(user, sys_prompt, messages, preferred="claude")
        if cloud:
            return cloud

    llm_url = get_env("LLM_URL", LLM_URL).rstrip("/")
    model_name = get_env("LLAMA_MODEL", "").strip() or "local"
    body = {
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        r = requests.post(f"{llm_url}/chat/completions", json=body, timeout=120)
        r.raise_for_status()
    except requests.exceptions.RequestException:
        if not low_user.startswith("@local"):
            cloud = _try_cloud_llm(user, sys_prompt, messages)
            if cloud:
                return cloud
        raise
    choices = r.json().get("choices") or []
    if not choices:
        return "I drew a blank on that one. Try rephrasing."
    msg = choices[0].get("message") or {}
    reply = _clean_reply(msg.get("content") or "")
    if not reply and msg.get("reasoning_content"):
        reply = _clean_reply(msg["reasoning_content"])
    return reply or "I drew a blank on that one. Try rephrasing."


def _remember_turn(user_text: str, assistant_text: str, extract_facts: bool = False):
    CHAT_HISTORY.append({"role": "user", "content": user_text})
    CHAT_HISTORY.append({"role": "assistant", "content": assistant_text})
    if len(CHAT_HISTORY) > 10:
        del CHAT_HISTORY[:-10]
    save_chat_turn(user_text, assistant_text, keep_last=40)
    if extract_facts:
        maybe_extract_passive_memory(user_text, assistant_text, LLM_URL)


def _send_whatsapp_desktop(
    phone: str,
    msg: str = "",
    file_path: str = "",
    stage_only: bool = False,
) -> tuple[bool, str]:
    ps_script = os.path.join(os.path.dirname(__file__), "wa_send.ps1")
    if not os.path.exists(ps_script):
        return False, "MISSING_WA_SEND_PS1"

    b64 = base64.b64encode((msg or "").encode("utf-8")).decode("ascii") if msg else ""
    cmd = [
        "powershell", "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", ps_script, "-Phone", phone,
    ]
    if b64:
        cmd.extend(["-MessageB64", b64])
    if file_path:
        cmd.extend(["-FilePath", file_path])
    if stage_only:
        cmd.append("-StageOnly")

    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=45 if file_path else 30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    lines = (res.stdout or "").strip().splitlines()
    status = lines[-1].strip() if lines else "UNKNOWN"
    ok = res.returncode == 0 and status in ("SENT", "SENT_MEDIA", "STAGED")
    return ok, status



def _frida_disambiguate(user_request: str, candidates: list[dict]) -> tuple[dict | None, float]:
    if len(candidates) < 2:
        return (candidates[0], 1.0) if candidates else (None, 0.0)

    criteria = {str(i): c.get("profile_text") or c["name"] for i, c in enumerate(candidates)}
    req = {
        "state": user_request,
        "questions": {
            "person": {
                "type": "choice",
                "instructions": "Which contact is the user referring to in this request?",
                "criteria": criteria,
            }
        },
    }
    res = get_pipeline()(req)["person"]
    idx = int(res["choice"])
    probs = res.get("probs") or res.get("probabilities") or {}
    conf = float(probs.get(str(idx), 0.5)) if isinstance(probs, dict) else 0.5
    return candidates[idx], conf


def _select_contact(query_name: str, full_text: str, require_phone: bool = True) -> dict | None:
    matches = resolve_contact(query_name, context=full_text, require_phone=require_phone, limit=5)
    if not matches:
        return None

    if matches[0]["match_type"] == "alias":
        return matches[0]
    if len(matches) == 1 and matches[0]["score"] >= 0.72:
        return matches[0]
    if len(matches) >= 2 and (matches[0]["score"] - matches[1]["score"]) >= 0.18 and matches[0]["score"] >= 0.78:
        return matches[0]

    top_k = matches[:4]
    frida_pick, frida_conf = _frida_disambiguate(full_text, top_k)
    if frida_pick and frida_conf >= 0.80:
        print(f"[Memory+FRIDA] Matched '{query_name}' -> {frida_pick['name']} (conf={frida_conf:.2f})")
        return frida_pick

    if not INTERACTIVE_CLI:
        if frida_pick and frida_conf >= 0.55:
            print(f"[Memory+FRIDA] Headless matched '{query_name}' -> {frida_pick['name']} (conf={frida_conf:.2f})")
            return frida_pick
        if top_k and top_k[0]["score"] >= 0.65:
            print(f"[Memory] Headless top match '{query_name}' -> {top_k[0]['name']} (score={top_k[0]['score']:.2f})")
            return top_k[0]
        return None

    print(f"\nWho did you mean by '{query_name}'?")
    for i, c in enumerate(top_k, 1):
        info = c["phone"] if require_phone else (c["email"] or c["phone"])
        print(f"  {i}. {c['name']} ({info})  [{c['profile_text']}]")
    pick = _cli_input("Pick a number (or Enter to cancel): ").strip()
    if pick.isdigit() and 1 <= int(pick) <= len(top_k):
        chosen = top_k[int(pick) - 1]
        if query_name.strip().lower() != chosen["name"].lower():
            learn_alias(query_name, chosen["id"])
            print(f"[Memory] Learned: '{query_name}' -> {chosen['name']}")
        return chosen
    return None



def _is_study_question(text: str) -> bool:
    low = text.lower()
    asking = re.match(r"\s*(can you )?(explain|define|why|how (do|does)|what is an? )", low)
    return bool(asking) and not re.search(r"\bmy\b", low)


def _is_calendar_request(text: str) -> bool:
    if _is_study_question(text):
        return False
    low = text.lower()
    if low.startswith(("send whatsapp", "whatsapp ", "send gmail", "check gmail", "read email", "check email")):
        return False
    patterns = (
        r"\bcalendar\b",
        r"\bschedule\b",
        r"\breschedule\b",
        r"\bagenda\b",
        r"\bappointment(s)?\b",
        r"\bmeeting(s)?\b",
        r"\bevent(s)?\b",
        r"\breminder(s)?\b",
        r"\bremind me\b",
        r"\bbook\b.*\b(slot|time|meeting|call)\b",
        r"\bblock\b.*\b(time|hour|slot|calendar)\b",
        r"\b(am i|are we)\s+(free|busy)\b",
        r"\bwhat('?s| is)\s+(on\s+my\s+)?(plan|plans|day|week|today|tomorrow)\b",
        r"\b(move|postpone|cancel|delete|shift)\b.*\b(event|meeting|appointment|call|class|lab)\b",
        r"\b(daily|weekly|every\s+(day|morning|evening|night|monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekday))\b.*\b(\d{1,2}(:\d{2})?\s*(am|pm)|at\s+\d{1,2})\b",
    )
    return any(re.search(p, low) for p in patterns)


def _resolve_target_event(events: list[dict], event_index: int | None, match_title: str, raw_text: str) -> dict | None:
    if not events:
        return None
    if isinstance(event_index, int) and 1 <= event_index <= len(events):
        return events[event_index - 1]

    num_match = re.search(r"(?:event|meeting|appointment|#)\s*#?(\d{1,2})\b", raw_text.lower())
    if num_match:
        idx = int(num_match.group(1)) - 1
        if 0 <= idx < len(events):
            return events[idx]

    needle = (match_title or "").strip().lower()
    if needle:
        for ev in events:
            if needle in ev["summary"].lower():
                return ev
        tokens = [t for t in re.split(r"[^a-z0-9]+", needle) if len(t) >= 3]
        for ev in events:
            if any(tok in ev["summary"].lower() for tok in tokens):
                return ev

    print("\nWhich calendar event did you mean?")
    for i, ev in enumerate(events[:6], 1):
        print(f"  {i}. {ev['summary']} ({ev['when']})")
    pick = _cli_input("Pick a number (or Enter to cancel): ").strip()
    if pick.isdigit() and 1 <= int(pick) <= min(6, len(events)):
        return events[int(pick) - 1]
    return None


def _format_calendar_table(items: list[dict]) -> str:
    now_local = datetime.now().astimezone().date()
    tmrw_local = now_local + timedelta(days=1)

    w_num, w_day, w_time, w_event, w_det = 2, 18, 19, 30, 18
    sep = f"+-{'-' * w_num}-+-{'-' * w_day}-+-{'-' * w_time}-+-{'-' * w_event}-+-{'-' * w_det}-+"
    header = (
        f"| {'#':<{w_num}} | {'Day & Date':<{w_day}} | {'Time':<{w_time}} | "
        f"{'Event':<{w_event}} | {'Details':<{w_det}} |"
    )

    out = [sep, header, sep]
    prev_day_key = None

    for idx, ev in enumerate(items, 1):
        start_raw = (ev.get("start_raw") or "").strip()
        end_raw = (ev.get("end_raw") or "").strip()
        all_day = bool(ev.get("all_day"))

        day_key = start_raw[:10]
        day_label = day_key
        time_label = "All day"

        try:
            if all_day:
                d_obj = datetime.fromisoformat(start_raw[:10]).date()
                tag = " (Today)" if d_obj == now_local else (" (Tmrw)" if d_obj == tmrw_local else "")
                day_label = f"{d_obj.strftime('%a %d %b')}{tag}"
                time_label = "All day"
            else:
                s_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00")).astimezone()
                d_obj = s_dt.date()
                day_key = d_obj.isoformat()
                tag = " (Today)" if d_obj == now_local else (" (Tmrw)" if d_obj == tmrw_local else "")
                day_label = f"{s_dt.strftime('%a %d %b')}{tag}"
                if end_raw:
                    e_dt = datetime.fromisoformat(end_raw.replace("Z", "+00:00")).astimezone()
                    time_label = f"{s_dt.strftime('%I:%M %p')} - {e_dt.strftime('%I:%M %p')}"
                else:
                    time_label = s_dt.strftime("%I:%M %p")
        except Exception:
            pass

        if prev_day_key is not None and day_key != prev_day_key:
            out.append(sep)

        shown_day = day_label if day_key != prev_day_key else ""
        prev_day_key = day_key

        details_parts = []
        if ev.get("location"):
            details_parts.append(ev["location"].strip())
        if "[Recurring]" in (ev.get("when") or "") or ev.get("recurring_id"):
            details_parts.append("[Repeat]")
        details_str = " ".join(details_parts) or "-"

        ev_lines = textwrap.wrap(ev.get("summary") or "(Untitled)", width=w_event) or ["(Untitled)"]
        det_lines = textwrap.wrap(details_str, width=w_det) or ["-"]
        row_height = max(len(ev_lines), len(det_lines))

        for r in range(row_height):
            c_num = str(idx) if r == 0 else ""
            c_day = shown_day if r == 0 else ""
            c_time = time_label if r == 0 else ""
            c_ev = ev_lines[r] if r < len(ev_lines) else ""
            c_det = det_lines[r] if r < len(det_lines) else ""
            out.append(
                f"| {c_num:<{w_num}} | {c_day:<{w_day}} | {c_time:<{w_time}} | "
                f"{c_ev:<{w_event}} | {c_det:<{w_det}} |"
            )

    out.append(sep)
    return "\n".join(out)


def handle_calendar(text: str) -> str:
    global LAST_EVENTS
    now = datetime.now().astimezone()
    now_str = now.strftime("%Y-%m-%dT%H:%M:%S%z")
    now_str = f"{now_str[:-2]}:{now_str[-2:]} ({now.strftime('%A, %B %d, %Y, %I:%M %p')})"

    try:
        upcoming = list_events(max_results=12)
    except Exception as e:
        return f"Google Calendar error: {e}"

    if upcoming:
        LAST_EVENTS = upcoming

    catalog = "\n".join(
        f"{i}. {ev['summary']} | start={ev['start_raw']} | end={ev['end_raw']} | {ev['when']}"
        for i, ev in enumerate(LAST_EVENTS[:10], 1)
    ) or "(No upcoming events)"

    prompt = (
        f"Current local datetime: {now_str}\n"
        "Upcoming calendar events:\n"
        f"{catalog}\n\n"
        "Classify the user's calendar request and return ONLY valid JSON with these keys:\n"
        '- "action": one of "list", "create", "update", "delete"\n'
        '- "time_min": ISO 8601 datetime with offset for "list" range start (or empty string)\n'
        '- "time_max": ISO 8601 datetime with offset for "list" range end (or empty string)\n'
        '- "event_index": 1-based integer from the upcoming events list if referring to an existing event, else null\n'
        '- "match_title": title keywords of an existing event for update/delete (or empty string)\n'
        '- "summary": title of event to create or updated title (or empty string)\n'
        '- "start_iso": ISO 8601 start datetime with local offset for create/update (or empty string)\n'
        '- "end_iso": ISO 8601 end datetime with local offset if duration/end time is given (or empty string)\n'
        '- "location": location if mentioned (or empty string)\n'
        '- "description": notes/description if mentioned (or empty string)\n'
        '- "invite_name": person name to invite if user said "with <person>" (or empty string)\n'
        '- "recurrence": RFC 5545 RRULE string if the event repeats, else empty string. Examples: '
        '"RRULE:FREQ=DAILY" for every day, '
        '"RRULE:FREQ=WEEKLY;BYDAY=MO" for every Monday, '
        '"RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR" for every Mon/Wed/Fri, '
        '"RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR" for weekdays. '
        'For recurring events, set start_iso to the NEXT upcoming occurrence of that day and time.\n'
        '- "slots": optional list of objects [{"start_iso": "...", "end_iso": "...", "recurrence": "..."}] ONLY when the same class/event repeats at DIFFERENT times on different days of the week (leave empty list [] otherwise).\n\n'
        f"User request: {text}"
    )

    raw = ask_llm("You convert natural language calendar commands into strict JSON only.", prompt, 0.1, max_tokens=400)
    data = extract_json_object(raw)
    if not data:
        return f"Could not parse that calendar request:\n{raw}"

    action = (data.get("action") or "list").strip().lower()

    if action == "list":
        t_min = (data.get("time_min") or "").strip() or None
        t_max = (data.get("time_max") or "").strip() or None
        try:
            items = list_events(time_min=t_min, time_max=t_max, max_results=12)
        except Exception as e:
            return f"Calendar fetch failed: {e}"

        if not items:
            return "You have no events scheduled in that time window."

        LAST_EVENTS = items
        table = _format_calendar_table(items)
        return (
            f"\n{table}\n"
            "(Say 'reschedule event <number> to ...' or 'cancel event <number>' to update.)"
        )

    if action == "create":
        summary = (data.get("summary") or "").strip() or "Meeting"
        location = (data.get("location") or "").strip()
        description = (data.get("description") or "").strip()
        invite_name = (data.get("invite_name") or "").strip()

        raw_slots = data.get("slots") or []
        if not raw_slots:
            raw_slots = [{
                "start_iso": data.get("start_iso") or "",
                "end_iso": data.get("end_iso") or "",
                "recurrence": data.get("recurrence") or "",
            }]

        slots = []
        for s in raw_slots:
            s_start = (s.get("start_iso") or "").strip()
            if not s_start:
                continue
            s_end = (s.get("end_iso") or "").strip() or None
            s_rrule = (s.get("recurrence") or "").strip()
            if s_rrule and not s_rrule.upper().startswith("RRULE:"):
                s_rrule = f"RRULE:{s_rrule}"
            slots.append({"start_iso": s_start, "end_iso": s_end, "recurrence": s_rrule})

        if not slots:
            return "Tell me what date and time you want to schedule that event."

        attendees = []
        if invite_name:
            chosen = _select_contact(invite_name, text, require_phone=False)
            if chosen and chosen.get("email"):
                attendees.append(chosen["email"])

        print("\n--- CALENDAR ADD ---")
        print(f"Event:    {summary}")
        for idx, s in enumerate(slots, 1):
            prefix = f"Slot {idx}:   " if len(slots) > 1 else "Start:    "
            print(f"{prefix}{s['start_iso']}" + (f" -> {s['end_iso']}" if s["end_iso"] else ""))
            if s["recurrence"]:
                print(f"Repeat:   {s['recurrence']}")
        if location:
            print(f"Location: {location}")
        if attendees:
            print(f"Invite:   {', '.join(attendees)}")
        print("--------------------")

        def _do_create() -> str:
            global LAST_EVENTS
            try:
                created_list = []
                for s in slots:
                    ev = create_event(
                        summary=summary,
                        start_iso=s["start_iso"],
                        end_iso=s["end_iso"],
                        description=description,
                        location=location,
                        attendee_emails=attendees,
                        recurrence=[s["recurrence"]] if s["recurrence"] else None,
                    )
                    created_list.append(ev)
                LAST_EVENTS = list_events(max_results=12)
                if len(created_list) == 1:
                    return f"Added to calendar: {created_list[0]['summary']} ({created_list[0]['when']})."
                whens = "; ".join(c["when"] for c in created_list)
                return f"Added {len(created_list)} recurring slots for {summary}: {whens}."
            except Exception as e:
                return f"Failed to add event: {e}"

        if CONFIRM_CALENDAR:
            if not INTERACTIVE_CLI:
                slot_desc = "; ".join(s["start_iso"] for s in slots)
                hint = _queue_pending_action(f"add calendar event '{summary}'", _do_create)
                return (
                    f"**Drafted calendar event** (awaiting confirmation):\n"
                    f"- Title: {summary}\n- When: {slot_desc}\n\n{hint}"
                )
            if _cli_input("Add to Google Calendar? (y/n): ").strip().lower() != "y":
                return "Event cancelled."

        return _do_create()

    if action == "update":
        target = _resolve_target_event(
            LAST_EVENTS,
            data.get("event_index"),
            data.get("match_title") or "",
            text,
        )
        if not target:
            return "Couldn't find which calendar event you want to update."

        new_summary = (data.get("summary") or "").strip() or None
        new_start = (data.get("start_iso") or "").strip() or None
        new_end = (data.get("end_iso") or "").strip() or None
        new_loc = (data.get("location") or "").strip() or None
        new_desc = (data.get("description") or "").strip() or None

        if not any([new_summary, new_start, new_end, new_loc, new_desc]):
            return f"Found '{target['summary']}' ({target['when']}), but tell me what new time or title to set."

        print("\n--- CALENDAR UPDATE ---")
        print(f"Current: {target['summary']} ({target['when']})")
        if new_summary:
            print(f"New Title: {new_summary}")
        if new_start:
            print(f"New Start: {new_start}")
        if new_end:
            print(f"New End:   {new_end}")
        if new_loc:
            print(f"Location:  {new_loc}")
        print("-----------------------")

        def _do_update() -> str:
            global LAST_EVENTS
            try:
                updated = update_event(
                    event_id=target["id"],
                    summary=new_summary,
                    start_iso=new_start,
                    end_iso=new_end,
                    description=new_desc,
                    location=new_loc,
                )
                LAST_EVENTS = list_events(max_results=12)
                return f"Updated: {updated['summary']} ({updated['when']})."
            except Exception as e:
                return f"Failed to update event: {e}"

        if CONFIRM_CALENDAR:
            if not INTERACTIVE_CLI:
                hint = _queue_pending_action(f"update calendar event '{target['summary']}'", _do_update)
                return f"**Prepared update** for '{target['summary']}' (awaiting confirmation).\n\n{hint}"
            if _cli_input("Update this event? (y/n): ").strip().lower() != "y":
                return "Update cancelled."

        return _do_update()

    if action == "delete":
        target = _resolve_target_event(
            LAST_EVENTS,
            data.get("event_index"),
            data.get("match_title") or "",
            text,
        )
        if not target:
            return "Couldn't find which calendar event you want to cancel."

        print("\n--- CALENDAR DELETE ---")
        print(f"Event: {target['summary']} ({target['when']})")
        print("-----------------------")

        def _do_delete() -> str:
            global LAST_EVENTS
            try:
                delete_event(target["id"])
                LAST_EVENTS = list_events(max_results=12)
                return f"Removed '{target['summary']}' from your calendar."
            except Exception as e:
                return f"Failed to delete event: {e}"

        if CONFIRM_CALENDAR:
            if not INTERACTIVE_CLI:
                hint = _queue_pending_action(f"delete calendar event '{target['summary']}'", _do_delete)
                return (
                    f"**Prepared deletion** of '{target['summary']}' ({target['when']}) — awaiting confirmation.\n\n"
                    f"{hint}"
                )
            if _cli_input("Delete this event from Google Calendar? (y/n): ").strip().lower() != "y":
                return "Deletion cancelled."

        return _do_delete()

    return "Tell me whether you want to check, add, reschedule, or cancel a calendar event."


def handle_remember(text: str) -> str:
    phone_match = re.search(r"\+?\d[\d\s\-]{8,15}\d", text)
    raw_phone = normalize_phone(phone_match.group(0)) if phone_match else ""

    prompt = (
        "Extract the person, relationship/alias, and optional note from this memory statement.\n"
        'Return ONLY valid JSON with keys: "contact" (person name or empty), '
        '"relation" (e.g. mother, lab partner, professor), '
        '"alias" (alternative name if any, e.g. mummy), and "note" (extra context, or empty string).\n'
        f"Statement: {text}"
    )
    raw = ask_llm("You extract personal contact facts into strict JSON.", prompt, 0.1)
    data = extract_json_object(raw)
    if not data:
        return f"Could not parse that memory:\n{raw}"

    contact = (data.get("contact") or "").strip()
    relation = (data.get("relation") or "").strip()
    alias = (data.get("alias") or "").strip()
    note = (data.get("note") or "").strip()

    if raw_phone:
        chosen = find_or_create_by_phone(raw_phone, fallback_name=alias or relation or raw_phone)
    elif contact and contact.lower() in text.lower():
        chosen = _select_contact(contact, text, require_phone=False)
    else:
        res = add_memory(re.sub(r"^remember\s+(?:that\s+)?", "", text, flags=re.IGNORECASE).strip(), category="general")
        return f"Saved to long-term memory (#{res.get('id')}): {res.get('content')}"

    if not chosen:
        return f"Couldn't find '{contact}' in your contacts."

    if relation:
        add_relation(chosen["id"], relation)
    if alias:
        learn_alias(alias, chosen["id"])
    if note:
        add_note(chosen["id"], note)

    saved = ", ".join(
        x for x in (
            f"relation={relation}" if relation else "",
            f"alias={alias}" if alias else "",
            f"note={note}" if note else "",
        ) if x
    )
    return f"Got it. Updated {chosen['name']} ({chosen['phone'] or 'no phone'}) [{saved or 'saved'}]."


LAST_ACTIVE_EMAIL = None
_ORDINAL_WORDS = ORDINAL_WORDS


def _extract_email_index(text: str) -> int | None:
    low = (text or "").lower()

    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", low)
    if m:
        return int(m.group(1)) - 1

    m = re.search(r"(?:email|mail|gmail|message|#|number|no\.?|to)\s*#?(\d{1,2})\b", low)
    if m:
        return int(m.group(1)) - 1

    m = re.search(r"\b(?:read|open|show|view|check)\s+#?(\d{1,2})\b", low)
    if m:
        return int(m.group(1)) - 1

    for word, num in _ORDINAL_WORDS.items():
        if word in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"):
            if re.search(rf"\b(?:email|mail|gmail|message|number)\s+{word}\b", low):
                return num - 1
        elif re.search(
            rf"\b{word}\s+(?:email|mail|gmail|message|one)\b|\b(?:read|open|show|view|reply\s+to)\s+(?:the\s+)?{word}\b",
            low,
        ):
            return num - 1

    return None


def _email_gmail_url(m: dict) -> str:
    tid = m.get("thread_id") or m.get("id") or ""
    if tid:
        return f"https://mail.google.com/mail/u/0/#all/{tid}"
    return "https://mail.google.com/mail/u/0/#inbox"


def _is_gmail_request(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low or re.search(r"https?://", low):
        return False
    if re.search(r"\b(gmail|inbox)\b", low) and not re.search(r"\b(search\s+the\s+web|google\s+for)\b", low):
        return True
    if re.search(r"\b(email|emails|mail|mails)\b", low):
        if re.search(
            r"\b(open|read|show|check|list|view|unread|latest|newest|reply|send|write|draft|compose|triage|summarize|which|need|have to)\b",
            low,
        ) or _extract_email_index(low) is not None:
            return True
    if LAST_EMAILS and not re.search(r"\b(file|files|folder|folders|path|item|pdf|doc|docx|event|meeting)\b", low):
        if re.search(
            r"\b(read|open|show|view)\s+(the\s+)?(#?\d{1,2}|\d{1,2}(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)(\s+one)?\b",
            low,
        ):
            return True
    if LAST_ACTIVE_EMAIL and re.search(r"\b(open\s+(it|this|that)(\s+in\s+gmail)?|reply\s+to\s+(it|this|that))\b", low):
        return True
    return False


def _pick_target_email(text: str, interactive: bool = False) -> dict | None:
    global LAST_EMAILS, LAST_ACTIVE_EMAIL
    if not LAST_EMAILS:
        LAST_EMAILS = fetch_emails(limit=10, query="in:inbox")
    if not LAST_EMAILS:
        return None

    low = (text or "").lower()

    idx = _extract_email_index(low)
    if idx is not None and 0 <= idx < len(LAST_EMAILS):
        return LAST_EMAILS[idx]

    if LAST_ACTIVE_EMAIL and re.search(r"\b(it|this email|that email|this mail|that mail|this one|that one)\b", low):
        return LAST_ACTIVE_EMAIL

    if any(w in low for w in ("latest", "last email", "newest", "most recent")):
        return LAST_EMAILS[0]

    for m in LAST_EMAILS:
        sender_tokens = [t for t in re.split(r"[^a-z0-9]+", (m.get("sender_name") or "").lower()) if len(t) >= 3]
        subject_tokens = [t for t in re.split(r"[^a-z0-9]+", (m.get("subject") or "").lower()) if len(t) >= 4]
        if any(re.search(rf"\b{re.escape(tok)}\b", low) for tok in sender_tokens):
            return m
        if m.get("sender_email") and m["sender_email"].lower() in low:
            return m
        if any(re.search(rf"\b{re.escape(tok)}\b", low) for tok in subject_tokens[:5]):
            return m

    if interactive:
        import sys
        if sys.stdin and sys.stdin.isatty():
            print("\nWhich email do you want?")
            for i, m in enumerate(LAST_EMAILS[:8], 1):
                print(f"  {i}. {m['sender_name']} <{m['sender_email']}> - {m['subject']}")
            pick = _cli_input("Pick a number (or Enter to cancel): ").strip()
            if pick.isdigit() and 1 <= int(pick) <= min(8, len(LAST_EMAILS)):
                return LAST_EMAILS[int(pick) - 1]
    return None


def _format_opened_email(m: dict, index_num: int | None = None, opened_browser: bool = False) -> str:
    url = _email_gmail_url(m)
    num_tag = f" (#{index_num})" if index_num else ""
    status_line = f"Opened email{num_tag} in Gmail.\n\n" if opened_browser else f"**Email{num_tag}**\n\n"
    body_text = (m.get("body") or m.get("snippet") or "(No body text)").strip()
    if len(body_text) > 2200:
        body_text = body_text[:2200].rstrip() + "\n...(truncated)"

    return (
        f"{status_line}"
        f"**From:** {m.get('sender_name', '')} <{m.get('sender_email', '')}>\n"
        f"**Subject:** {m.get('subject', '(No subject)')}\n"
        f"**Date:** {m.get('date', '')}\n"
        f"**Link:** [Open in Gmail]({url})\n\n"
        f"---\n\n"
        f"{body_text}\n\n"
        f"_(Say 'open it in gmail' to launch in browser, or 'reply to it saying ...' to respond.)_"
    )


def handle_inbox(text: str) -> str:
    global LAST_EMAILS, LAST_ACTIVE_EMAIL
    low = (text or "").strip().lower()

    if re.search(r"\breply\b", low) and not any(
        p in low for p in ("which", "need to reply", "have to reply", "should i reply", "to reply to")
    ):
        return handle_email_reply(text)

    # 1. Explicit request to open or read a specific email (#N, 3rd email, sender, or last active email)
    idx_req = _extract_email_index(low)
    wants_open_browser = bool(re.search(r"\b(open|launch|browser|chrome|edge)\b", low))
    has_sender_target = bool(re.search(r"\b(email|mail|gmail|message)\s+(from|about|by)\s+\w+", low))
    refers_active = bool(LAST_ACTIVE_EMAIL and re.search(r"\b(open|read)\s+(it|this|that)(\s+in\s+gmail)?\b", low))

    if idx_req is not None or has_sender_target or refers_active:
        try:
            target = _pick_target_email(text, interactive=False)
        except Exception as e:
            return f"Gmail error: {e}"

        if not target:
            count = len(LAST_EMAILS)
            return f"I couldn't find that email (currently holding {count} inbox emails). Say 'open gmail' to refresh the list."

        LAST_ACTIVE_EMAIL = target
        try:
            index_num = LAST_EMAILS.index(target) + 1
        except ValueError:
            index_num = (idx_req + 1) if idx_req is not None else None

        opened = False
        if wants_open_browser:
            webbrowser.open(_email_gmail_url(target))
            opened = True

        if "summarize" in low or "summary" in low:
            summary = ask_llm(
                "Summarize this email concisely in 2-4 crisp bullet points and note if a reply or action is needed.",
                f"From: {target['from_raw']}\nDate: {target['date']}\nSubject: {target['subject']}\n\n{target['body'][:2000]}",
                0.2,
            )
            url = _email_gmail_url(target)
            prefix = f"Opened email #{index_num} in Gmail.\n\n" if opened else ""
            return (
                f"{prefix}**From:** {target['sender_name']} <{target['sender_email']}>\n"
                f"**Subject:** {target['subject']}\n"
                f"**Date:** {target['date']}\n"
                f"**Link:** [Open in Gmail]({url})\n\n"
                f"{summary}"
            )

        return _format_opened_email(target, index_num=index_num, opened_browser=opened)

    # 2. Fetch fresh list (unread-only if requested, otherwise inbox)
    unread_only = bool(re.search(r"\bunread\b", low))
    gmail_query = "is:unread in:inbox" if unread_only else "in:inbox"

    opened_inbox_browser = False
    if re.search(r"\b(open\s+gmail\s+in\s+browser|launch\s+gmail|open\s+gmail\s+(website|app|page|tab)|open\s+inbox\s+in\s+browser)\b", low):
        webbrowser.open("https://mail.google.com/mail/u/0/#inbox")
        opened_inbox_browser = True

    try:
        emails = fetch_emails(limit=10, query=gmail_query)
    except Exception as e:
        return f"Gmail error: {e}"

    if not emails:
        if unread_only:
            return "You have no unread emails in your inbox. ([Open Gmail](https://mail.google.com/mail/u/0/#inbox))"
        return "Your inbox is empty."

    LAST_EMAILS = emails

    if any(w in low for w in ("latest", "newest", "last email", "recent email")) and "reply" not in low:
        m = emails[0]
        LAST_ACTIVE_EMAIL = m
        opened = False
        if wants_open_browser:
            webbrowser.open(_email_gmail_url(m))
            opened = True
        summary = ask_llm(
            "Summarize this email concisely in 2-3 lines and state if a reply is needed.",
            f"From: {m['from_raw']}\nDate: {m['date']}\nSubject: {m['subject']}\n\n{m['body'][:1500]}",
            0.2,
        )
        prefix = "Opened latest email (#1) in Gmail.\n\n" if opened else "Latest email (#1):\n"
        return (
            f"{prefix}"
            f"**From:** {m['sender_name']} <{m['sender_email']}>\n"
            f"**Subject:** {m['subject']}\n"
            f"**Date:** {m['date']}\n"
            f"**Link:** [Open in Gmail]({_email_gmail_url(m)})\n\n"
            f"{summary}\n\n"
            f"_(Say 'read email 1' for full text, 'open email 1' to open in Gmail, or 'reply to email 1 saying ...'.)_"
        )

    if any(w in low for w in ("need", "have to reply", "should i reply", "important", "action", "triage", "reply to")):
        compact = []
        for i, m in enumerate(emails, 1):
            status = "UNREAD" if m["is_unread"] else "READ"
            compact.append(
                f"{i}. [{status}] From: {m['sender_name']} <{m['sender_email']}> | "
                f"Subject: {m['subject']} | Snippet: {m['snippet'][:160]}"
            )
        prompt = (
            "Review these inbox emails and identify ONLY the ones written by a real person or organization "
            "that actually expect a reply or action from the user. Ignore newsletters, promotions, OTPs, "
            "and automated no-reply notifications.\n"
            "For each email that needs a reply, list its number (#1, #2, etc.), sender, subject, and a 1-line reason.\n"
            "If none need a reply, say so clearly.\n\n" + "\n".join(compact)
        )
        triage_txt = ask_llm("You are an executive email triage assistant. Be crisp and accurate.", prompt, 0.2)
        return f"{triage_txt}\n\n_(Say 'open email <number>' to open in Gmail or 'reply to email <number> saying ...'.)_"

    heading = "Unread inbox emails:" if unread_only else "Latest inbox emails:"
    prefix = "Opened Gmail in your browser.\n\n" if opened_inbox_browser else ""
    lines = [f"{prefix}**{heading}** ([Open Gmail](https://mail.google.com/mail/u/0/#inbox))"]
    for i, m in enumerate(emails[:8], 1):
        tag = "[UNREAD] " if m["is_unread"] else ""
        lines.append(f"{i}. {tag}**{m['sender_name']}** - {m['subject']}")
    lines.append(
        "\n_(Say 'read the 3rd email' to read here, 'open the 3rd email' to open it in Gmail, or 'open gmail in browser'.)_"
    )
    return "\n".join(lines)


def handle_email_reply(text: str) -> str:
    try:
        target = _pick_target_email(text)
    except Exception as e:
        return f"Gmail error: {e}"

    if not target:
        return "No matching email found to reply to."

    prompt = (
        "Write a clear, natural plain-text email reply to the original message based on the user's instruction.\n"
        "Return ONLY the plain-text reply body (no Subject line, no Markdown, no placeholder signatures).\n\n"
        f"Original From: {target['from_raw']}\n"
        f"Original Subject: {target['subject']}\n"
        f"Original Body:\n{target['body'][:1400]}\n\n"
        f"User instruction: {text}"
    )
    reply_body = ask_llm("You write concise, polite plain-text email replies.", prompt, 0.3)

    subj = target["subject"] if target["subject"].lower().startswith("re:") else f"Re: {target['subject']}"
    print(f"\n--- GMAIL REPLY ---\nTo: {target['reply_email']}\nSubject: {subj}\n\n{reply_body}\n-------------------")
    def _do_reply() -> str:
        try:
            reply_to_email(target, reply_body)
            return f"Reply sent to {target['sender_name']} ({target['reply_email']})."
        except Exception as e:
            return f"Failed to send reply: {e}"

    if CONFIRM_EMAIL:
        if not INTERACTIVE_CLI:
            hint = _queue_pending_action(f"send email reply to {target['reply_email']}", _do_reply)
            return (
                f"**Drafted Reply** (awaiting confirmation):\n"
                f"**To:** {target['reply_email']}\n**Subject:** {subj}\n\n{reply_body}\n\n{hint}"
            )
        if _cli_input("Send this reply now? (y/n): ").strip().lower() != "y":
            return "Reply cancelled."

    return _do_reply()


def handle_email_send(text: str) -> str:
    prompt = (
        "Draft an email for this request. Return ONLY valid JSON with keys "
        '"to_name" (recipient name/relation if mentioned, else empty), "to" (email address if given, else empty), '
        '"subject", and "body" (plain text only, no Markdown, no placeholder signature).\n'
        f"Request: {text}"
    )
    raw = ask_llm("You draft clear, polite emails and output strict JSON only.", prompt, 0.2)
    data = extract_json_object(raw)
    if not data:
        return f"Draft:\n{raw}"

    to = (data.get("to") or "").strip()
    to_name = (data.get("to_name") or "").strip()
    chosen = None
    if not to and to_name:
        chosen = _select_contact(to_name, text, require_phone=False)
        if chosen and chosen.get("email"):
            to = chosen["email"]

    if not to:
        if not INTERACTIVE_CLI:
            who = to_name or "that contact"
            return f"No email address found for '{who}'. Include their email address (or say 'on whatsapp' if you meant WhatsApp)."
        to = _cli_input("No email address found for that contact. Enter recipient email (or Enter to cancel): ").strip()
        if not to:
            return "Email cancelled."

    subj = (data.get("subject") or "").strip()
    body = (data.get("body") or "").strip()
    print(f"\n--- GMAIL SEND ---\nTo: {to}\nSubject: {subj}\n\n{body}\n------------------")

    def _do_send() -> str:
        try:
            send_email(to, subj, body)
            if chosen:
                record_usage(chosen["id"])
            return f"Email sent to {to}."
        except Exception as e:
            return f"Failed to send email: {e}"

    if CONFIRM_EMAIL:
        if not INTERACTIVE_CLI:
            hint = _queue_pending_action(f"send email to {to}", _do_send)
            return (
                f"**Drafted Email** (awaiting confirmation):\n"
                f"**To:** {to}\n**Subject:** {subj}\n\n{body}\n\n{hint}"
            )
        if _cli_input("Send this email now via Gmail? (y/n): ").strip().lower() != "y":
            return "Email cancelled."

    return _do_send()


def handle_email(text: str) -> str:
    low = (text or "").lower()
    if re.search(r"\b(send|write|draft|compose)\s+(an?\s+)?(email|mail|gmail)\b", low):
        return handle_email_send(text)
    if re.search(r"\breply\b", low) and not any(
        p in low for p in ("which", "need to reply", "have to reply", "should i reply", "to reply to")
    ):
        return handle_email_reply(text)
    if (
        _extract_email_index(low) is not None
        or any(
            p in low
            for p in (
                "open gmail", "open inbox", "open email", "open mail", "launch gmail",
                "open it", "open this", "open that",
                "latest email", "check email", "check gmail", "read email", "read my mail",
                "read the ", "show email", "unread", "inbox", "which email", "need to reply",
                "have to reply", "triage", "summarize email", "email from", "mail from",
            )
        )
    ):
        return handle_inbox(text)
    return handle_email_send(text)


def handle_whatsapp(text: str) -> str:
    low = text.lower()
    phone_match = re.search(r"\+?\d[\d\s\-]{8,15}\d", text)
    raw_phone = normalize_phone(phone_match.group(0)) if phone_match else ""
    has_send_word = any(w in low for w in ("send", "sent", "message", "text", "tell", "say", "msg", "write", "draft"))

    if "open" in low and not has_send_word and not raw_phone:
        _open_uri("whatsapp:")
        return "Opened WhatsApp."

    if has_send_word and looks_like_wa_media_request(text):
        return start_wa_media_flow(
            text,
            ask_llm_fn=ask_llm,
            select_contact_fn=_select_contact,
            normalize_phone_fn=normalize_phone,
            last_files=LAST_FILES,
            last_wa_draft=LAST_WA_DRAFT,
        )

    recent_ctx = "\n".join(f"{m['role']}: {m['content']}" for m in CHAT_HISTORY[-4:])
    prompt = (
        "Extract the WhatsApp recipient and message. Return ONLY valid JSON with keys "
        '"contact" (person name or relation like mom/dad, or empty string if none), '
        '"phone" (digits only if a number is given, else empty string), '
        'and "message" (the exact text to send; if user says "send it" or "send that", use the drafted message from recent context, else empty string).\n'
        f"Recent context:\n{recent_ctx}\n"
        f"Last saved draft: {LAST_WA_DRAFT.get('message', '')}\n"
        f"Request: {text}"
    )
    raw = ask_llm("You extract WhatsApp recipient and message text as strict JSON.", prompt, 0.1)
    data = extract_json_object(raw)
    if not data:
        return f"Could not parse WhatsApp draft:\n{raw}"

    name = (data.get("contact") or "").strip()
    llm_phone = normalize_phone(data.get("phone") or "")
    msg = (data.get("message") or "").strip()

    if not msg and LAST_WA_DRAFT.get("message"):
        msg = LAST_WA_DRAFT["message"]
    if not name and not raw_phone and not llm_phone and any(w in low for w in ("again", "retry", "send it", "sent it")):
        name = LAST_WA_DRAFT.get("contact", "")
        raw_phone = LAST_WA_DRAFT.get("phone", "")

    phone = raw_phone or llm_phone
    label = phone
    chosen = None

    if not phone and name:
        chosen = _select_contact(name, text, require_phone=True)
        if not chosen:
            return f"No contact matched '{name}'."
        phone = chosen["phone"]
        label = chosen["name"]

    if msg:
        LAST_WA_DRAFT["message"] = msg
    if name:
        LAST_WA_DRAFT["contact"] = name
    if phone:
        LAST_WA_DRAFT["phone"] = phone
        LAST_WA_DRAFT["label"] = label

    if not phone and msg:
        return f"Drafted: \"{msg}\" - tell me who to send it to."

    if not phone:
        return "Tell me who to send the WhatsApp message to."

    if not msg:
        _open_uri(f"whatsapp://send?phone={phone}")
        return f"Opened chat with {label} (no message text was provided)."

    print(f"\n--- WHATSAPP ---\nTo: {label} ({phone})\nMessage: {msg}\n----------------")
    def _do_wa_send() -> str:
        sent, status = _send_whatsapp_desktop(phone, msg)
        if sent:
            if chosen:
                record_usage(chosen["id"])
            return f"Sent to {label}."
        if status == "DRAFT_NOT_LOADED":
            return f"Opened WhatsApp for {label} ({phone}), but the draft never finished loading - check if that number is on WhatsApp."
        return f"Opened WhatsApp draft for {label} ({phone}), status: {status}."

    if CONFIRM_WHATSAPP:
        if not INTERACTIVE_CLI:
            hint = _queue_pending_action(f"send WhatsApp message to {label}", _do_wa_send)
            return (
                f"**Drafted WhatsApp Message** (awaiting confirmation):\n"
                f"**To:** {label} ({phone})\n**Message:** {msg}\n\n{hint}"
            )
        if _cli_input("Send now? (y/n): ").strip().lower() != "y":
            return "Message cancelled."

    return _do_wa_send()


def handle_search(text: str) -> str:
    return search_and_answer(text, ask_llm_fn=ask_llm)



def _is_whatsapp_request(text: str) -> bool:
    low = (text or '').strip().lower()
    return bool(re.search(r'\bwhatsapp\b', low))


def _is_pc_request(text: str) -> bool:
    low = text.strip().lower()
    if re.search(r"\b(gmail|email|emails|mail|mails|inbox)\b", low):
        return False
    if _is_gmail_request(text):
        return False
    if _is_whatsapp_request(text):
        return False
    if is_vision_screen_request(text):
        return False
    if is_pdf_request(text):
        return False
    if low.startswith(("send whatsapp", "whatsapp ", "send gmail", "check gmail", "read email", "check email", "open gmail", "open inbox", "open email", "open mail")):
        return False
    if _is_calendar_request(text):
        return False
    if re.match(r"^(open|launch|start|close|quit|kill)\s+[a-z0-9_\-\.\s]{2,}$", low):
        return True

    patterns = (
        r"\b(find|locate|search)\b.*\b(file|files|folder|folders|pdf|doc|docx|ppt|pptx|xlsx|csv|py|c|cpp|mp4|zip|notes|assignment|lab)\b",
        r"\b(find|locate)\s+(my\s+)?[a-z0-9_\-\.]{2,}",
        r"\b(reindex|refresh)\b.*\b(file|files|index)\b",
        r"\b(open|reveal|copy path|run)\s+(file|folder|path|item|#)?\s*#?\d{1,2}\b",
        r"\b(open|launch|start|close|quit|kill)\s+(notepad|calculator|calc|paint|cmd|command prompt|powershell|terminal|windows terminal|explorer|file explorer|task manager|control panel|settings|camera|snipping tool|vscode|vs code|visual studio code|chrome|google chrome|edge|microsoft edge|spotify|word|excel|powerpoint|downloads|documents|desktop|pictures|videos|music|jarvis|c drive|d drive|e drive)\b",
        r"\b(open|launch)\s+(app|application|folder|program)\b",
        r"\b(mute|unmute|volume|sound)\b",
        r"\b(play|pause|next track|previous track|prev track|skip song|stop media|stop music)\b",
        r"\b(lock|sleep)\s+(my\s+)?(pc|computer|laptop|screen|windows)\b",
        r"\block screen\b",
        r"\b(turn off|shut off)\s+(the\s+)?(screen|display|monitor)\b",
        r"\b(take\s+a\s+)?screenshot\b",
        r"\b(system status|pc stats|ram usage|battery|disk space|storage space)\b",
    )
    return any(re.search(p, low) for p in patterns)


def handle_pc(text: str) -> str:
    global LAST_FILES
    low = text.strip().lower()

    # Fast deterministic follow-ups on the last file search table (#1, #2, ...)
    m_follow = re.search(r"\b(open folder|reveal|open file|open|copy path|copy)\s+(?:file|folder|path|item|#)?\s*#?(\d{1,2})\b", low)
    if m_follow and LAST_FILES:
        verb = m_follow.group(1)
        idx = int(m_follow.group(2)) - 1
        if 0 <= idx < len(LAST_FILES):
            chosen = LAST_FILES[idx]
            if "folder" in verb or "reveal" in verb:
                return reveal_in_explorer(chosen["path"])
            if "copy" in verb:
                return copy_path_to_clipboard(chosen["path"])
            return open_file_or_folder(chosen["path"])

    if any(k in low for k in ("reindex", "refresh index", "refresh file index", "rebuild index")):
        count, elapsed = rebuild_index(force=True)
        return f"Reindexed {count:,} files across your drives in {elapsed:.2f}s."

    prompt = (
        "Classify this Windows PC / local file request and return ONLY valid JSON with keys:\n"
        '- "action": one of "find_file", "find_and_open", "launch", "close", "system"\n'
        '- "query": filename keywords or app/folder name (or empty string)\n'
        '- "ext": file extension filter like ".pdf", ".py", ".docx" if mentioned, else empty string\n'
        '- "sys_action": when action is "system", one of "volume_up", "volume_down", "volume_mute", '
        '"volume_set", "media_play_pause", "media_next", "media_prev", "media_stop", '
        '"lock_screen", "screen_off", "screenshot", "system_status" (else empty string)\n'
        '- "value": integer 0-100 if user specified a volume percentage/amount, else null\n\n'
        f"User request: {text}"
    )
    raw = ask_llm("You convert Windows PC and file commands into strict JSON only.", prompt, 0.1, max_tokens=220)
    data = extract_json_object(raw)
    if not data:
        return f"Could not parse that PC command:\n{raw}"

    action = (data.get("action") or "find_file").strip().lower()
    query = (data.get("query") or "").strip()
    ext = (data.get("ext") or "").strip()

    if action in ("find_file", "find_and_open"):
        if not query and not ext:
            return "Tell me the file name or extension you want to find."
        matches = fuzzy_search_files(query, ext_filter=ext, limit=10)
        if not matches:
            return f"No files matched '{query or ext}'."
        LAST_FILES = matches
        if action == "find_and_open":
            return open_file_or_folder(matches[0]["path"])
        table = format_files_table(matches)
        return (
            f"\n{table}\n"
            "(Say 'open file <number>', 'open folder <number>', or 'copy path <number>'.)"
        )

    if action == "launch":
        return launch_app_or_folder(query)

    if action == "close":
        return close_app(query)

    if action == "system":
        sys_act = (data.get("sys_action") or "").strip().lower()
        val = data.get("value")
        return run_system_action(sys_act, int(val) if isinstance(val, (int, float)) else None)

    return "Tell me which file to find, app to open, or system control to run."


def _normalize_remember_typos(text: str) -> str:
    return re.sub(r"^(?:remeber|rember|remembr|rememeber)\b", "remember", (text or "").strip(), flags=re.IGNORECASE)


def _is_semantic_memory_request(text: str) -> bool:
    low = _normalize_remember_typos(text).lower()
    if low.startswith(("send whatsapp", "whatsapp ", "send gmail", "check gmail", "read email", "check email")):
        return False

    # Keep contact-specific saves (phone numbers, emails, relationship aliases) routed to contact memory
    if re.search(r"\b\d{10,13}\b", low) or "@" in low:
        return False
    if re.match(r"^remember\s+[a-z]+(?:\s+[a-z]+)?\s+is\s+(?:my\s+)?(mom|mummy|mother|dad|papa|father|brother|sister|friend|boss|professor|sir|maam|uncle|aunt|cousin|partner|teammate)\b", low):
        return False
    if re.match(r"^remember\s+(?:contact|number|phone|email)\b", low):
        return False

    patterns = (
        r"^(remember|note that|save note|save memory|memorize|keep in mind|don't forget|dont forget)\b",
        r"^(recall|what do you remember|do you remember|search memories|search my notes|my notes on|from memory)\b",
        r"^(list|show|view)\s+(all\s+)?(my\s+)?(memories|notes|saved facts|graph|knowledge graph)\b",
        r"^(show|view)\s+graph\b",
        r"^(forget|delete|remove)\s+(memory|note|fact)\b",
        r"^(forget|delete|remove)\s+#?\d{1,2}\b",
    )
    return any(re.search(p, low) for p in patterns)


def handle_memory(text: str) -> str:
    global LAST_MEMORIES
    low = text.strip().lower()

    # Fast deterministic deletion from the last displayed memory table (syncs SQLite + Neo4j)
    m_del = re.search(r"\b(?:forget|delete|remove)\s+(?:memory|note|fact|#)?\s*#?(\d{1,2})\b", low)
    if m_del and LAST_MEMORIES:
        idx = int(m_del.group(1)) - 1
        if 0 <= idx < len(LAST_MEMORIES):
            removed = delete_memory(LAST_MEMORIES[idx]["id"])
            if removed:
                delete_memory_links(removed["id"])
                LAST_MEMORIES.pop(idx)
                return f"Forgot memory (and cleared its graph links): {removed['content']}"

    # Direct Neo4j graph inspection: "show graph" or "show graph for microprocessor"
    m_graph = re.match(r"^(?:show|view|list)\s+(?:my\s+)?(?:knowledge\s+)?graph(?:\s+(?:for|about|of|on)\s+(.+))?$", low)
    if m_graph:
        topic = (m_graph.group(1) or "").strip()
        links = list_graph_links(topic=topic, limit=25)
        if not links:
            return "No graph links found (or Neo4j is currently stopped)."
        return "\n" + format_graph_links(links)

    # Fast deterministic list
    if re.match(r"^(list|show|view)\s+(all\s+)?(my\s+)?(memories|notes|saved facts)\b", low):
        rows = list_memories(limit=25)
        if not rows:
            return "No long-term memories saved yet. Say 'remember that ...' to save one."
        LAST_MEMORIES = rows
        return (
            f"\n{format_memories_table(rows, show_score=False)}\n"
            "(Say 'forget memory <number>' to remove an entry, or 'show graph' to view Neo4j links.)"
        )

    today_str = datetime.now().strftime("%A, %d %B %Y")
    prompt = (
        f"Today is {today_str}. Classify this long-term memory command and return ONLY valid JSON with keys:\n"
        '- "action": one of "save", "recall", "list", "delete"\n'
        '- "content": when action is "save", a clean standalone factual statement (resolve relative dates using today\'s date), else empty string\n'
        '- "category": one of "academic", "deadline", "project", "preference", "fact", "note"\n'
        '- "tags": short comma-separated keywords\n'
        '- "query": when action is "recall" or "delete", the core search topic (else empty string)\n'
        '- "triples": when action is "save", a list of 1 to 4 relationship objects connecting key entities: '
        '[{"subject": "Prof. Verma", "subject_type": "person", "relation": "TEACHES", "object": "Microprocessor Lab", "object_type": "course"}]. '
        'Allowed types: person, course, project, event, tool, place, date, item, concept. Use UPPER_SNAKE_CASE relations.\n\n'
        f"User request: {text}"
    )
    raw = ask_llm(
        "You convert personal memory requests into strict JSON with entity-relationship triples.",
        prompt,
        0.1,
        max_tokens=360,
    )
    data = extract_json_object(raw)
    if not data:
        return f"Could not parse that memory command:\n{raw}"

    action = (data.get("action") or "recall").strip().lower()
    content = (data.get("content") or "").strip()
    category = (data.get("category") or "note").strip().lower()
    tags = (data.get("tags") or "").strip()
    query = (data.get("query") or text).strip()
    triples = data.get("triples") if isinstance(data.get("triples"), list) else []

    if action == "save":
        if not content:
            return "Tell me what fact or note you want me to remember."
        res = add_memory(content, category=category, tags=tags)
        if res.get("status") == "updated" and res.get("id") is not None:
            delete_memory_links(res["id"])
        linked = upsert_triples(triples, memory_id=res.get("id"))
        verb = "Updated existing memory" if res.get("status") == "updated" else "Saved to long-term memory"
        graph_note = f" + {linked} Neo4j link(s)" if linked else ""
        return f"{verb} [{res['category']}]{graph_note}: {res['content']}"

    if action == "list":
        rows = list_memories(limit=25)
        if not rows:
            return "No long-term memories saved yet."
        LAST_MEMORIES = rows
        return (
            f"\n{format_memories_table(rows, show_score=False)}\n"
            "(Say 'forget memory <number>' to remove an entry.)"
        )

    if action == "delete":
        hits = search_memories(query, top_k=3, min_score=0.55)
        if not hits:
            return f"No saved memory closely matched '{query}'."
        removed = delete_memory(hits[0]["id"])
        if removed:
            delete_memory_links(removed["id"])
            return f"Forgot memory (and cleared its graph links): {removed['content']}"
        return "Memory not found."

    # action == "recall": Hybrid Vector (SQLite + BGE) + Graph (Neo4j 2-hop)
    hits = search_memories(query, top_k=5, min_score=0.45)
    graph_links = query_graph(query, extra_texts=[h["content"] for h in hits], limit=15)

    if not hits and not graph_links:
        return f"I don't have any saved memory or graph links matching '{query}'."

    LAST_MEMORIES = hits
    parts = []
    if hits:
        parts.append(
            "Vector memories:\n"
            + "\n".join(f"- [{h['category']}, {h['date_str']}] {h['content']}" for h in hits)
        )
    if graph_links:
        parts.append(
            "Knowledge graph relationships:\n"
            + "\n".join(f"- {lk['subject']} --[{lk['relation']}]--> {lk['object']}" for lk in graph_links)
        )

    answer = ask_llm(
        "Answer the user's question directly and concisely using ONLY the retrieved memories and knowledge graph links below.",
        f"Question: {text}\n\n" + "\n\n".join(parts),
        0.2,
        max_tokens=220,
    )

    sections = [answer]
    if hits:
        sections.append(format_memories_table(hits, show_score=True))
    if graph_links:
        sections.append(format_graph_links(graph_links))
    if hits:
        sections.append("(Say 'forget memory <number>' to delete an entry and its graph links.)")
    return "\n\n".join(sections)


def handle_briefing(text: str) -> str:
    return build_briefing(ask_llm_fn=ask_llm)



def _is_open_email_request(text: str) -> bool:
    low = text.lower().strip()
    return bool(re.search(
        r"\b(?:open|view|launch|pull\s+up|show\s+in\s+gmail)\s+(?:the\s+|my\s+|that\s+|this\s+)?(?:(?:latest|newest|last|first|second|third|\d+(?:st|nd|rd|th))\s+)?(?:e-?mail|mail|message|thread)(?:\s*#?\d+)?\b",
        low,
    ))


def handle_open_email(text: str) -> str:
    global LAST_EMAILS
    low = text.lower().strip()

    # Ensure we have a recent email list for indexed requests
    if not LAST_EMAILS:
        try:
            LAST_EMAILS = fetch_emails(limit=10, query="in:inbox")
        except Exception as e:
            return f"Could not fetch emails from Gmail: {e}"

    # Case A: "open email #2" / "open the 2nd email" / "open second email"
    idx = None
    m_num = re.search(r"(?:e-?mail|mail|message|thread)\s*#?\s*(\d+)\b", low)
    if m_num:
        idx = int(m_num.group(1))
    else:
        m_ord = re.search(r"\b(\d+)(?:st|nd|rd|th)\s+(?:e-?mail|mail|message|thread)\b", low)
        if m_ord:
            idx = int(m_ord.group(1))
        else:
            for word, val in ORDINAL_WORDS.items():
                if word in ("first", "second", "third", "fourth", "fifth") and re.search(rf"\b{word}\s+(?:e-?mail|mail|message|thread)\b", low):
                    idx = val
                    break
    if idx is not None:
        if 1 <= idx <= len(LAST_EMAILS):
            target = LAST_EMAILS[idx - 1]
            url = open_email(target)
            subj = target.get("subject", "(no subject)")
            sender = (target.get("sender_name") or target.get("from_raw") or target.get("sender_email") or target.get("from") or "unknown sender")
            return f"Opened email #{idx}: '{subj}' from {sender}\n{url}"
        return f"I only have {len(LAST_EMAILS)} emails loaded right now. Try 'check my emails' first."

    # Case B: "open latest/newest/last email"
    if re.search(r"\b(?:latest|newest|last|most\s+recent)\s+(?:e-?mail|mail|message|thread)\b", low):
        if LAST_EMAILS:
            target = LAST_EMAILS[0]
            url = open_email(target)
            subj = target.get("subject", "(no subject)")
            sender = (target.get("sender_name") or target.get("from_raw") or target.get("sender_email") or target.get("from") or "unknown sender")
            return f"Opened latest email: '{subj}' from {sender}\n{url}"

    # Case C: "open the email from <name/query>" or "open email about <subject>"
    m_q = re.search(r"(?:from|about|regarding|by|with)\s+(.+)$", text.strip(), re.I)
    if m_q:
        q = m_q.group(1).strip().rstrip("?.!")
        q_low = q.lower()
        for em in LAST_EMAILS:
            blob = f"{em.get('from', '')} {em.get('subject', '')} {em.get('snippet', '')}".lower()
            if q_low in blob:
                url = open_email(em)
                return f"Opened email: '{em.get('subject', '(no subject)')}' from {(em.get('sender_name') or em.get('from_raw') or em.get('sender_email') or em.get('from') or 'unknown')}\n{url}"
        try:
            hits = fetch_emails(limit=3, query=q)
            if hits:
                url = open_email(hits[0])
                return f"Opened matching email: '{hits[0].get('subject', '(no subject)')}' from {(hits[0].get('sender_name') or hits[0].get('from_raw') or hits[0].get('sender_email') or hits[0].get('from') or 'unknown')}\n{url}"
        except Exception:
            pass
        url = open_email(q)
        return f"No exact match in recent inbox; opened Gmail search for '{q}'.\n{url}"

    # Fallback: open latest email
    target = LAST_EMAILS[0]
    url = open_email(target)
    return f"Opened latest email: '{target.get('subject', '(no subject)')}' from {(target.get('sender_name') or target.get('from_raw') or target.get('sender_email') or target.get('from') or 'unknown')}\n{url}"


LAST_YT_RESULTS: list[dict] = []


def _minimize_hud_window() -> None:
    """Minimize only the Jarvis HUD / Hologram window (avoid minimizing unrelated browser tabs)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        SW_MINIMIZE = 6
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value.lower()
                    if any(k in title for k in ("jarvis hud", "jarvis hologram", "hologram workbench")):
                        user32.ShowWindow(hwnd, SW_MINIMIZE)
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception as exc:
        _log.debug("HUD minimize skipped: %s", exc)


def _yt_search_videos(query: str, max_results: int = 5, order: str = "relevance") -> list[dict]:
    """Search YouTube via youtube_token.json (persisting refreshed tokens) or watch-link fallback."""
    import html as _html
    import urllib.request
    token_path = os.path.join(os.path.dirname(__file__), "youtube_token.json")
    if os.path.exists(token_path):
        try:
            yt = get_google_service(
                "youtube",
                "v3",
                token_path=token_path,
                scopes=("https://www.googleapis.com/auth/youtube.readonly",),
                allow_interactive=False,
            )

            channel_id = None
            if order == "date":
                ch_resp = yt.search().list(part="snippet", q=query, type="channel", maxResults=1).execute()
                ch_items = ch_resp.get("items", [])
                if ch_items:
                    channel_id = ch_items[0].get("id", {}).get("channelId")

            kwargs = dict(part="snippet", type="video", order=order, maxResults=max_results)
            if channel_id:
                kwargs["channelId"] = channel_id
            else:
                kwargs["q"] = query

            resp = yt.search().list(**kwargs).execute()
            items = []
            for it in resp.get("items", []):
                vid = it.get("id", {}).get("videoId")
                sn = it.get("snippet", {})
                if vid:
                    items.append({
                        "id": vid,
                        "title": _html.unescape(sn.get("title", "Untitled")),
                        "channel": _html.unescape(sn.get("channelTitle", "")),
                        "url": f"https://www.youtube.com/watch?v={vid}",
                    })
            if items:
                return items
        except Exception as exc:
            _log.debug("YouTube API search fallback: %s", exc)

    try:
        search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
        req = urllib.request.Request(search_url, headers={"User-Agent": "Mozilla/5.0"})
        html_text = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", errors="ignore")
        seen = []
        for vid in re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html_text):
            if vid not in seen:
                seen.append(vid)
            if len(seen) >= max_results:
                break
        return [{"id": v, "title": f"Video #{i + 1}", "channel": "", "url": f"https://www.youtube.com/watch?v={v}"} for i, v in enumerate(seen)]
    except Exception as exc:
        _log.debug("YouTube HTML search failed: %s", exc)
        return []


def _is_youtube_request(text: str) -> bool:
    if _is_study_question(text):
        return False
    low = text.lower().strip()
    if re.search(r"\b(?:remember|email|gmail|inbox|calendar|whatsapp)\b", low):
        return False
    if re.search(r"\.(?:mp4|mkv|mov|avi|webm)\b", low):
        return False
    if re.search(r"\b(?:youtube|yt)\b", low):
        return True
    if re.search(r"\b(?:video|videos|channel|youtuber|creator)\b", low) and re.search(
        r"\b(?:play|open|watch|latest|newest|last|first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))\b", low
    ):
        return True
    if LAST_YT_RESULTS and re.search(
        r"\b(?:play|open|watch)\s+(?:the\s+)?(?:(?:first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))|video\s*#?\d+)\b",
        low,
    ):
        return True
    return False


def handle_youtube(text: str) -> str:
    global LAST_YT_RESULTS

    low = text.lower().strip()

    # Case 1: "play the 1st video" / "play 2nd video" / "play video #3"
    idx = None
    m_num = re.search(r"\bvideo\s*#?\s*(\d+)\b", low)
    if m_num:
        idx = int(m_num.group(1))
    else:
        m_ord = re.search(r"\b(\d+)(?:st|nd|rd|th)\s+(?:video|one)?\b", low)
        if m_ord:
            idx = int(m_ord.group(1))
        else:
            for word, val in ORDINAL_WORDS.items():
                if word in ("first", "second", "third", "fourth", "fifth") and re.search(rf"\b{word}\b", low):
                    idx = val
                    break
    if idx is not None and not re.search(r"\b(?:latest|newest|search)\b", low):
        if not LAST_YT_RESULTS:
            return "No recent YouTube search loaded yet. Try 'search youtube for <topic>' first."
        if 1 <= idx <= len(LAST_YT_RESULTS):
            v = LAST_YT_RESULTS[idx - 1]
            _minimize_hud_window()
            webbrowser.open(v["url"])
            return f"Playing video #{idx}: '{v['title']}'\n{v['url']}"
        return f"I only have {len(LAST_YT_RESULTS)} videos loaded from the last search."

    # Case 2: "play latest video of <creator>" OR "play <creator>'s latest video"
    creator = ""
    m_latest_1 = re.search(r"(?:latest|newest|last)\s+video\s+(?:of|by|from)\s+(.+)$", text.strip(), re.I)
    m_latest_2 = re.search(r"^(?:play|watch|open)\s+(?:the\s+)?(.+?)(?:'s)?\s+(?:latest|newest|last)\s+video\b", text.strip(), re.I)
    if m_latest_1:
        creator = m_latest_1.group(1)
    elif m_latest_2:
        creator = m_latest_2.group(1)
    creator = re.sub(r"\b(?:on\s+)?(?:youtube|yt)\b", "", creator, flags=re.I).strip(" ?.!,'\"")

    if creator:
        results = _yt_search_videos(creator, max_results=5, order="date")
        if results:
            LAST_YT_RESULTS = results
            v = results[0]
            _minimize_hud_window()
            webbrowser.open(v["url"])
            ch = f" ({v['channel']})" if v.get("channel") else ""
            return f"Playing latest video from {creator}{ch}: '{v['title']}'\n{v['url']}"
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(creator)}"
        _minimize_hud_window()
        webbrowser.open(url)
        return f"Opened YouTube search for '{creator}'.\n{url}"

    # Case 3: Extract any search topic
    cleaned = re.sub(
        r"\b(?:open|launch|go\s+to|search|find|look\s+up|show|play|watch|on|in|for|about|and|the|a|youtube|yt|video|videos)\b",
        " ",
        text.strip(),
        flags=re.I,
    )
    query = re.sub(r"\s+", " ", cleaned).strip(" ?.!")

    if query:
        results = _yt_search_videos(query, max_results=5, order="relevance")
        LAST_YT_RESULTS = results
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
        _minimize_hud_window()
        webbrowser.open(url)
        if results:
            lines = [f"Minimized HUD & opened YouTube search for '{query}':"]
            for i, v in enumerate(results, 1):
                lines.append(f"  {i}. {v['title']}")
            lines.append("Say 'play the 1st video' or 'play the 2nd video' to watch one.")
            return "\n".join(lines)
        return f"Minimized HUD & opened YouTube search for '{query}'.\n{url}"

    # Case 4: Plain "open youtube"
    _minimize_hud_window()
    url = "https://www.youtube.com"
    webbrowser.open(url)
    return f"Minimized HUD & opened YouTube.\n{url}"


def handle(text: str, images: list[str] | None = None) -> str:
    text = _normalize_remember_typos(text)
    low = text.lower().strip()

    if images:
        _log.info("intent=vision_upload (%d image(s))", len(images))
        reply = handle_vision_request(text, images=images)
        _remember_turn(f"[Image] {text}", reply)
        return reply

    if has_pending_wa_media():
        pending_reply = handle_pending_wa_media(
            text,
            send_fn=_send_whatsapp_desktop,
            record_usage_fn=record_usage,
        )
        if pending_reply is not None:
            _log.info("intent=whatsapp_media_confirm")
            _remember_turn(text, pending_reply)
            return pending_reply

    pending_action_reply = _handle_pending_action(text)
    if pending_action_reply is not None:
        _log.info("intent=pending_action_confirm")
        _remember_turn(text, pending_action_reply)
        return pending_action_reply

    if re.match(r"^(?:clear|reset|wipe)\s+(?:the\s+|my\s+)?(?:chat\s+history|conversation\s+history|session\s+history)$", low):
        CHAT_HISTORY.clear()
        deleted = clear_chat_history()
        return f"Cleared persistent chat history ({deleted} saved messages removed). Long-term memories remain intact."

    if _is_semantic_memory_request(text):
        _log.info("intent=memory")
        reply = handle_memory(text)
        _remember_turn(text, reply)
        return reply

    if low.startswith("remember"):
        reply = handle_remember(text)
        _remember_turn(text, reply)
        return reply

    if is_briefing_request(text):
        _log.info("intent=briefing")
        reply = handle_briefing(text)
        _remember_turn(text, reply)
        return reply

    if _is_open_email_request(text):
        _log.info("intent=open_email")
        reply = handle_open_email(text)
        _remember_turn(text, reply)
        return reply

    if _is_gmail_request(text):
        _log.info("intent=gmail")
        reply = handle_inbox(text)
        _remember_turn(text, reply)
        return reply

    if _is_calendar_request(text):
        _log.info("intent=calendar")
        reply = handle_calendar(text)
        _remember_turn(text, reply)
        return reply

    if _is_youtube_request(text):
        _log.info("intent=youtube")
        reply = handle_youtube(text)
        _remember_turn(text, reply)
        return reply

    if is_vision_screen_request(text):
        _log.info("intent=vision_screen")
        reply = handle_vision_request(text)
        _remember_turn(text, reply)
        return reply

    if is_pdf_request(text):
        _log.info("intent=pdf_rag")
        reply = handle_pdf_request(text, last_files=LAST_FILES)
        _remember_turn(text, reply)
        return reply

    if is_web_search_request(text):
        _log.info("intent=web_search")
        reply = handle_search(text)
        _remember_turn(text, reply)
        return reply

    if _is_pc_request(text):
        _log.info("intent=pc")
        reply = handle_pc(text)
        _remember_turn(text, reply)
        return reply

    # Compute recalled context once and reuse it inside ask_llm
    has_tool_cue = bool(re.search(r"\b(gmail|e-?mail|inbox|unread|whatsapp|calendar|schedule|meeting|event|weather|news)\b", low))
    recalled_ctx = "" if has_tool_cue else build_recalled_context(text, top_k=3)
    if recalled_ctx:
        _log.info("intent=memory_recall_chat")
        reply = ask_llm(PERSONA, text, use_history=True, recalled_context=recalled_ctx)
        _remember_turn(text, reply, extract_facts=True)
        return reply

    try:
        intent, conf = route(text)
        _log.info("[FRIDA] intent=%s (conf=%.2f)", intent, conf)
    except (ImportError, ModuleNotFoundError, ValueError) as exc:
        _log.warning("[FRIDA] router unavailable (%s); defaulting to chat.", exc)
        intent, conf = "chat", 0.0
    except Exception as exc:  # offline model download, GPU errors, unknown pipeline task
        _log.warning("[FRIDA] router unavailable (%s); defaulting to chat.", exc)
        intent, conf = "chat", 0.0

    has_mail_cue = bool(re.search(r"\b(gmail|e-?mail|inbox|mail|mails|unread|subject|sent|reply)\b", low))
    if intent == "inbox" and has_mail_cue:
        reply = handle_inbox(text)
    elif intent == "email" and has_mail_cue:
        reply = handle_email(text)
    elif intent == "whatsapp":
        reply = handle_whatsapp(text)
    elif intent == "search":
        reply = handle_search(text)
    elif intent == "hologram":
        reply = "Open the 3D Hologram Lab at http://127.0.0.1:8096/hud/3d (or say 'open 3d lab' in the HUD)."
    else:
        reply = ask_llm(PERSONA, text, use_history=True, recalled_context="")
        _remember_turn(text, reply, extract_facts=True)
        return reply

    _remember_turn(text, reply)
    return reply


if __name__ == "__main__":
    n = sync_contacts()
    print(f"Jarvis online (FRIDA + MiniCPM-o 4.5 + Memory + Gmail + Calendar | {n} contacts). Type 'exit' to quit.\n")
    while True:
        try:
            user_in = _cli_input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user_in or user_in.lower() in ("exit", "quit"):
            break
        try:
            print(f"Jarvis: {handle(user_in)}\n")
        except requests.exceptions.ConnectionError:
            print(f"Jarvis: MiniCPM-o 4.5 isn't running on {LLM_URL}. Start 'llama serve' in another window first.\n")
