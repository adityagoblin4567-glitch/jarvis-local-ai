import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Callable

from decider import triage
from jarvis_calendar import list_events
from jarvis_graph import format_graph_links, is_graph_available, list_graph_links, query_graph
from jarvis_inbox import fetch_emails
from jarvis_memory import list_memories, search_memories

_BRIEFING_PATTERNS = [
    r"\b(morning|daily|evening|afternoon|day|today'?s)\s+(brief|briefing|rundown|digest|summary|update|overview)\b",
    r"\bbrief\s+me\b",
    r"\bgive\s+me\s+(my\s+)?(brief|briefing|rundown|digest)\b",
    r"\bstart\s+my\s+day\b",
    r"\bwhat('?s| is)\s+(my\s+)?day\s+look(ing)?\s+like\b",
    r"\bcatch\s+me\s+up(\s+on\s+(today|my\s+day))?\b",
]


def is_briefing_request(text: str) -> bool:
    low = (text or "").strip().lower()
    if low in {"briefing", "morning briefing", "daily briefing", "brief me", "my briefing"}:
        return True
    return any(re.search(pat, low) for pat in _BRIEFING_PATTERNS)


def _greeting_for_hour(hour: int) -> str:
    if hour < 12:
        return "Good morning"
    if hour < 17:
        return "Good afternoon"
    return "Good evening"


def _get_calendar_slice(now: datetime) -> dict:
    start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_tomorrow = start_today + timedelta(days=2) - timedelta(seconds=1)
    events = list_events(
        time_min=start_today.isoformat(),
        time_max=end_tomorrow.isoformat(),
        max_results=15,
    )
    today_str = now.strftime("%Y-%m-%d")
    tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")

    today_events, tomorrow_events = [], []
    for ev in events:
        raw = ev.get("start_raw", "")
        if raw.startswith(today_str):
            today_events.append(ev)
        elif raw.startswith(tomorrow_str):
            tomorrow_events.append(ev)
        else:
            today_events.append(ev)
    return {"today": today_events, "tomorrow": tomorrow_events}


def _get_inbox_slice() -> dict:
    unread = fetch_emails(limit=8, query="is:unread in:inbox")
    for m in unread:
        m["sender"] = m.get("sender_name") or m.get("sender_email") or "Unknown"

    if not unread:
        return {"unread": [], "important_ids": set(), "reply_ids": set()}

    triaged = triage(unread, threshold=0.5)
    important_ids = {m["id"] for m in triaged.get("important", [])}
    reply_ids = {m["id"] for m in triaged.get("reply_needed", [])}
    return {
        "unread": unread,
        "important_ids": important_ids,
        "reply_ids": reply_ids,
    }


def _get_memory_slice(now: datetime) -> list[dict]:
    date_terms = f"{now.strftime('%d %B %Y')} {(now + timedelta(days=1)).strftime('%d %B')}"
    query = f"deadline exam viva assignment meeting task reminder due today tomorrow {date_terms}"
    hits = search_memories(query, top_k=6, min_score=0.22) or []
    recent = list_memories(limit=5) or []

    merged, seen = [], set()
    for row in hits + recent:
        key = row.get("id") or row.get("content") or str(row)
        if key not in seen:
            seen.add(key)
            merged.append(row)
    return merged[:7]


def _format_event_line(ev: dict) -> str:
    loc = f" @ {ev['location']}" if ev.get("location") else ""
    return f"- **{ev.get('summary', '(Untitled)')}** ? {ev.get('when', '')}{loc}"


def _format_email_line(m: dict, important_ids: set, reply_ids: set) -> str:
    tags = []
    if m.get("id") in important_ids:
        tags.append("URGENT")
    if m.get("id") in reply_ids:
        tags.append("REPLY NEEDED")
    badge = f"[{' | '.join(tags)}] " if tags else ""
    sender = m.get("sender_name") or m.get("sender_email") or "Unknown"
    subject = m.get("subject") or "(No subject)"
    snippet = (m.get("snippet") or "").strip()
    if len(snippet) > 110:
        snippet = snippet[:107].rstrip() + "..."
    return f"- {badge}**{sender}** ? {subject}" + (f"\n  _{snippet}_" if snippet else "")


def _memory_text(row: dict) -> str:
    return (row.get("content") or row.get("text") or "").strip()


def build_briefing(ask_llm_fn: Callable | None = None) -> str:
    now = datetime.now().astimezone()
    errors: dict[str, str] = {}

    cal_data = {"today": [], "tomorrow": []}
    inbox_data = {"unread": [], "important_ids": set(), "reply_ids": set()}
    memories: list[dict] = []

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_cal = pool.submit(_get_calendar_slice, now)
        f_mail = pool.submit(_get_inbox_slice)
        f_mem = pool.submit(_get_memory_slice, now)

        try:
            cal_data = f_cal.result(timeout=20)
        except Exception as e:
            errors["calendar"] = str(e)

        try:
            inbox_data = f_mail.result(timeout=25)
        except Exception as e:
            errors["inbox"] = str(e)

        try:
            memories = f_mem.result(timeout=15)
        except Exception as e:
            errors["memory"] = str(e)

    # Pull Neo4j GraphRAG context tied to today's events and remembered items
    graph_links = []
    graph_status = "offline"
    try:
        if is_graph_available():
            graph_status = "online"
            extra_texts = [ev.get("summary", "") for ev in (cal_data["today"] + cal_data["tomorrow"])]
            extra_texts += [_memory_text(m) for m in memories]
            seed_query = " ".join(t for t in extra_texts if t) or now.strftime("%B %Y")
            graph_links = query_graph(seed_query, extra_texts=extra_texts, limit=8) or []
            if not graph_links:
                graph_links = list_graph_links(limit=6) or []
    except Exception as e:
        graph_status = f"error ({e})"

    # Build structured sections
    sections = []
    header = f"### {_greeting_for_hour(now.hour)} ? Daily Briefing ({now.strftime('%A, %d %B %Y')})"
    sections.append(header)

    # Calendar section
    cal_lines = ["**Today's Schedule**"]
    if "calendar" in errors:
        cal_lines.append(f"- Calendar unavailable: `{errors['calendar']}`")
    elif cal_data["today"]:
        cal_lines.extend(_format_event_line(ev) for ev in cal_data["today"])
    else:
        cal_lines.append("- No events scheduled for today.")

    if cal_data["tomorrow"]:
        cal_lines.append("\n**Tomorrow Heads-Up**")
        cal_lines.extend(_format_event_line(ev) for ev in cal_data["tomorrow"][:5])
    sections.append("\n".join(cal_lines))

    # Inbox section (prioritize urgent/reply-needed at top)
    mail_lines = ["**Inbox Triage (Unread)**"]
    if "inbox" in errors:
        mail_lines.append(f"- Gmail unavailable: `{errors['inbox']}`")
    else:
        unread = inbox_data["unread"]
        imp = inbox_data["important_ids"]
        rep = inbox_data["reply_ids"]
        if unread:
            unread_sorted = sorted(
                unread,
                key=lambda m: (m["id"] not in imp, m["id"] not in rep),
            )
            mail_lines.extend(_format_email_line(m, imp, rep) for m in unread_sorted[:6])
        else:
            mail_lines.append("- Inbox zero ? no unread emails.")
    sections.append("\n".join(mail_lines))

    # Memory & GraphRAG section
    mem_lines = [f"**Remembered Deadlines & Graph Context** *(Neo4j: {graph_status})*"]
    if "memory" in errors:
        mem_lines.append(f"- Memory unavailable: `{errors['memory']}`")
    elif memories:
        for row in memories[:5]:
            txt = _memory_text(row)
            cat = row.get("category")
            prefix = f"[{cat}] " if cat else ""
            if txt:
                mem_lines.append(f"- {prefix}{txt}")
    else:
        mem_lines.append("- No saved reminders or deadlines found.")

    if graph_links:
        formatted_graph = format_graph_links(graph_links)
        if formatted_graph:
            mem_lines.append("\n```text\n" + formatted_graph.strip() + "\n```")
    sections.append("\n".join(mem_lines))

    raw_digest = "\n\n".join(sections)

    # Optional LLM executive focus summary at the top
    if ask_llm_fn is not None:
        try:
            sys_prompt = (
                "You are Jarvis, a sharp, concise personal assistant. "
                "Read the user's raw daily briefing data and write ONLY a short 'Priority Focus' block "
                "(2 to 4 crisp bullet points) highlighting: top time-sensitive events, urgent emails needing replies, "
                "and any connected items/deadlines from the Knowledge Graph. Do not invent facts or repeat every item."
            )
            focus = ask_llm_fn(sys_prompt, raw_digest, temperature=0.25, max_tokens=220, use_history=False)
            if focus and "drew a blank" not in focus.lower():
                return f"{sections[0]}\n\n**Priority Focus**\n{focus.strip()}\n\n---\n\n" + "\n\n".join(sections[1:])
        except Exception:
            pass

    return raw_digest


if __name__ == "__main__":
    print(build_briefing(ask_llm_fn=None))
