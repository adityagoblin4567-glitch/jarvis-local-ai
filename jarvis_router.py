import ctypes
import json
import re
from typing import Callable
import requests


def get_active_window_title() -> str:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return (buf.value or "").strip()
    except Exception:
        return ""


def get_clipboard_text(max_chars: int = 3500) -> str:
    """Safely read Unicode text from the Windows clipboard via ctypes."""
    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                text = ctypes.wstring_at(ptr)
                return (text or "").strip()[:max_chars]
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


_DEICTIC_CLIPBOARD_RE = re.compile(
    r"\b(explain|summarize|summarise|translate|rewrite|fix|debug|analyze|analyse|check|review|"
    r"what\s+is|what\s+does|save|remember|note|reply\s+to|respond\s+to)\s+"
    r"(this|that|it|these|the\s+copied\s+text|my\s+clipboard|what\s+i\s+copied)\b",
    re.IGNORECASE,
)


def enrich_with_clipboard_context(text: str) -> tuple[str, bool]:
    """If the user refers to 'this/that/clipboard' without pasting content, attach clipboard text."""
    q = (text or "").strip()
    if len(q) > 220 or not _DEICTIC_CLIPBOARD_RE.search(q):
        return q, False

    clip = get_clipboard_text(max_chars=3000)
    if len(clip) < 4:
        return q, False

    win_title = get_active_window_title()
    win_note = f" (active window: {win_title})" if win_title else ""
    enriched = f"{q}\n\n[Clipboard Content{win_note}]:\n{clip}"
    return enriched, True


_PURE_CHAT_FAST_RE = re.compile(
    r"^(hi|hello|hey|yo|sup|good\s+(morning|afternoon|evening|night)|thanks|thank\s+you|ok|okay|cool|nice|bye|who\s+are\s+you|how\s+are\s+you)\b[!.?]*$",
    re.IGNORECASE,
)

VALID_INTENTS = {
    "chat",
    "whatsapp",
    "inbox",
    "email",
    "calendar",
    "memory",
    "pc",
    "pdf",
    "vision",
    "search",
    "briefing",
    "hologram",
    "chain",
}

_ROUTER_SYSTEM_PROMPT = """You are Jarvis's semantic intent planner. Classify the user's natural request into the right local tool(s) and rewrite it into a clean action instruction.
Return ONLY valid JSON with these keys:
- "intent": one of "chat", "whatsapp", "inbox", "email", "calendar", "memory", "pc", "pdf", "vision", "search", "briefing", "hologram", "chain"
- "rewritten_query": clear action phrasing for the chosen tool (preserve names, dates, numbers, and message content exactly)
- "chain_steps": list of 2 objects [{"intent": "...", "query": "..."}] ONLY when the user asks to perform two connected actions in one sentence (e.g. find a file AND send it on WhatsApp/email, or recall a date AND add a calendar event); otherwise []
- "confidence": float between 0.0 and 1.0

Routing rules:
- "whatsapp": messaging/pinging/texting/telling someone on WhatsApp (e.g. "ping mummy I reached", "let Rohit know I'll be late", "send the notes to dad")
- "inbox": checking/reading/searching existing emails or asking if someone mailed/emailed (e.g. "did prof mail about the lab?", "any unread mails?", "what did Neo4j send?")
- "email": composing/sending a new email or replying to an email
- "calendar": scheduling events, reminders, meetings, or checking upcoming schedule/agenda
- "memory": explicitly saving a personal fact/code/exam date OR asking about previously saved personal facts/notes/memories/graph
- "pc": finding/opening/revealing local files/folders, launching/closing Windows apps, volume/brightness/system status
- "pdf": reading, summarizing, or asking questions about a PDF document
- "vision": looking at the current screen/display/window ("what's on my screen?", "read this error on screen")
- "search": live web/internet info (weather, news, live scores, current prices, recent events)
- "briefing": daily morning/day summary across calendar, emails, and reminders
- "hologram": opening, showing, launching, or controlling the 3D Hologram HUD / gesture mode
- "chat": general knowledge, explanations, coding, math, brainstorming, or normal conversation
"""


def plan_natural_intent(text: str, llm_url: str, chat_history: list[dict] | None = None) -> dict:
    q = (text or "").strip()
    if not q or _PURE_CHAT_FAST_RE.match(q):
        return {"intent": "chat", "rewritten_query": q, "chain_steps": [], "confidence": 1.0}

    recent = ""
    if chat_history:
        tail = chat_history[-2:]
        recent = "\nRecent context:\n" + "\n".join(f"- {m['role']}: {m['content'][:160]}" for m in tail)

    user_prompt = f"User request: {q}{recent}"
    body = {
        "model": "local",
        "messages": [
            {"role": "system", "content": _ROUTER_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "max_tokens": 220,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    try:
        r = requests.post(f"{llm_url.rstrip('/')}/chat/completions", json=body, timeout=25)
        if r.status_code != 200:
            return {"intent": "chat", "rewritten_query": q, "chain_steps": [], "confidence": 0.0}
        raw = (r.json()["choices"][0]["message"].get("content") or "").strip()
        s, e = raw.find("{"), raw.rfind("}") + 1
        if s < 0 or e <= s:
            return {"intent": "chat", "rewritten_query": q, "chain_steps": [], "confidence": 0.0}
        data = json.loads(raw[s:e])
        intent = str(data.get("intent") or "chat").strip().lower()
        if intent not in VALID_INTENTS:
            intent = "chat"
        rewritten = str(data.get("rewritten_query") or q).strip() or q
        conf = float(data.get("confidence", 0.75))
        steps = data.get("chain_steps") if isinstance(data.get("chain_steps"), list) else []
        clean_steps = []
        for st in steps[:2]:
            if isinstance(st, dict):
                st_intent = str(st.get("intent") or "").strip().lower()
                st_query = str(st.get("query") or "").strip()
                if st_intent in (VALID_INTENTS - {"chain"}) and st_query:
                    clean_steps.append({"intent": st_intent, "query": st_query})
        if intent == "chain" and len(clean_steps) < 2:
            intent = clean_steps[0]["intent"] if clean_steps else "chat"
        return {
            "intent": intent,
            "rewritten_query": rewritten,
            "chain_steps": clean_steps,
            "confidence": conf,
        }
    except Exception as e:
        print(f"[BrainRouter] Planner fallback to chat ({e})")
        return {"intent": "chat", "rewritten_query": q, "chain_steps": [], "confidence": 0.0}


def dispatch_single_intent(
    intent: str,
    query: str,
    raw_text: str,
    handlers: dict[str, Callable[[str], str]],
) -> str:
    if intent == "whatsapp":
        return handlers["whatsapp"](query)
    if intent == "inbox":
        return handlers["inbox"](query)
    if intent == "email":
        return handlers["email"](query)
    if intent == "calendar":
        return handlers["calendar"](query)
    if intent == "memory":
        return handlers["memory"](query)
    if intent == "pc":
        return handlers["pc"](query)
    if intent == "pdf":
        return handlers["pdf"](query)
    if intent == "vision":
        return handlers["vision"](query)
    if intent == "search":
        return handlers["search"](query)
    if intent == "briefing":
        return handlers["briefing"](query)
    if intent == "hologram":
        return handlers["hologram"](query)
    return handlers["chat"](raw_text)


def execute_chained_steps(
    steps: list[dict],
    raw_text: str,
    handlers: dict[str, Callable[[str], str]],
) -> str:
    outputs: list[str] = []
    prev_out = ""
    for idx, step in enumerate(steps[:2], start=1):
        st_intent = step["intent"]
        st_query = step["query"]
        if idx == 2 and prev_out and st_intent in {"calendar", "email", "whatsapp", "memory"}:
            # Pass compact step-1 context when step 2 uses recalled/found info
            if st_intent != "whatsapp":
                st_query = f"{st_query}\n[Context from step 1]: {prev_out[:500]}"
        print(f"[BrainRouter] chain step {idx}/{len(steps)} -> {st_intent}: {st_query!r}")
        res = dispatch_single_intent(st_intent, st_query, raw_text, handlers)
        prev_out = res or ""
        outputs.append(f"**Step {idx} ({st_intent.upper()}):**\n{res}")
    return "\n\n---\n\n".join(outputs)
