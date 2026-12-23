"""Phase 2 (#6): Daily Calendar + Gmail Briefing adapter (multi-calendar + auto token discovery)."""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import List, Optional

from jarvis_config import JARVIS_DIR, LOGS_DIR

CACHE_PATH = LOGS_DIR / "briefing_cache.json"
CACHE_TTL_SEC = 180


def _find_oauth_token(service_hint: str) -> Optional[Path]:
    """Scan JARVIS_DIR for OAuth token JSON matching calendar or gmail scopes."""
    candidates = list(JARVIS_DIR.glob("*token*.json")) + list(JARVIS_DIR.glob("tokens/*.json"))
    fallback = None
    for p in candidates:
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if not isinstance(data, dict):
                continue
            if not any(k in data for k in ("token", "refresh_token", "client_id")):
                continue
            scopes = " ".join(data.get("scopes") or []).lower()
            name = p.name.lower()
            if service_hint in scopes or service_hint in name:
                return p
            if fallback is None:
                fallback = p
        except Exception:
            continue
    return fallback


def _load_creds(tok_path: Path):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_file(str(tok_path))
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        try:
            tok_path.write_text(creds.to_json(), encoding="utf-8")
        except Exception:
            pass
    return creds


def _fetch_all_calendars_today() -> tuple[list, str]:
    tok = _find_oauth_token("calendar")
    if not tok:
        return [], "no_calendar_token_found"
    try:
        from googleapiclient.discovery import build

        creds = _load_creds(tok)
        svc = build("calendar", "v3", credentials=creds)
        now = dt.datetime.now().astimezone()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        end = now.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()

        # Fetch across ALL calendars (primary + class timetable / secondary calendars)
        cal_list = svc.calendarList().list().execute().get("items") or [{"id": "primary", "summary": "Primary"}]
        events = []
        for cal in cal_list:
            if cal.get("selected") is False and not cal.get("primary"):
                continue
            cid = cal.get("id", "primary")
            cname = cal.get("summary") or ""
            try:
                res = svc.events().list(
                    calendarId=cid, timeMin=start, timeMax=end,
                    singleEvents=True, orderBy="startTime", maxResults=25
                ).execute()
                for e in res.get("items") or []:
                    st = (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date") or ""
                    t_disp = st[11:16] if "T" in st else "All day"
                    events.append({
                        "sort_key": st,
                        "time": t_disp,
                        "title": e.get("summary") or "Untitled event",
                        "calendar": cname,
                        "location": e.get("location") or "",
                    })
            except Exception:
                continue

        events.sort(key=lambda x: x.get("sort_key", ""))
        for ev in events:
            ev.pop("sort_key", None)
        return events[:20], f"google_calendar_all({tok.name},cals={len(cal_list)})"
    except Exception as e:
        return [], f"calendar_api_error:{e}"


def _fetch_gmail_unread() -> tuple[list, str]:
    tok = _find_oauth_token("gmail")
    if not tok:
        return [], "no_gmail_token_found"
    try:
        from googleapiclient.discovery import build

        creds = _load_creds(tok)
        svc = build("gmail", "v1", credentials=creds)
        res = svc.users().messages().list(userId="me", q="is:unread in:inbox", maxResults=8).execute()
        emails: List[dict] = []
        for m in res.get("messages") or []:
            detail = svc.users().messages().get(
                userId="me", id=m["id"], format="metadata",
                metadataHeaders=["From", "Subject"]
            ).execute()
            hdrs = {h["name"].lower(): h["value"] for h in (detail.get("payload") or {}).get("headers") or []}
            emails.append({
                "from": hdrs.get("from", "")[:48],
                "subject": hdrs.get("subject", "(No subject)")[:90],
                "snippet": (detail.get("snippet") or "")[:140],
            })
        return emails, f"gmail_api({tok.name})"
    except Exception as e:
        return [], f"gmail_api_error:{e}"


def get_briefing(force: bool = False) -> dict:
    if not force and CACHE_PATH.exists():
        try:
            cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if (time.time() - cached.get("ts", 0)) < CACHE_TTL_SEC and (cached.get("events") or cached.get("emails")):
                cached["cached"] = True
                return cached
        except Exception:
            pass

    events, cal_src = _fetch_all_calendars_today()
    emails, mail_src = _fetch_gmail_unread()

    payload = {
        "ok": True,
        "date": dt.datetime.now().strftime("%A, %d %b %Y"),
        "time": dt.datetime.now().strftime("%I:%M %p"),
        "events": events,
        "emails": emails,
        "sources": {"calendar": cal_src, "email": mail_src},
        "ts": time.time(),
        "cached": False,
    }
    try:
        CACHE_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass
    return payload
# === JARVIS_BRIEFING_COMPAT_V1: Legacy helpers required by jarvis_brain.py ===
import re as _bf_re

_BRIEFING_TRIGGERS_RE = _bf_re.compile(
    r"\b("
    r"daily\s+brief(?:ing)?|morning\s+brief(?:ing)?|evening\s+brief(?:ing)?|"
    r"my\s+brief(?:ing)?|show\s+(?:me\s+)?(?:my\s+)?brief(?:ing)?|"
    r"give\s+(?:me\s+)?(?:a|my)?\s*brief(?:ing)?|brief\s+me|"
    r"day\s+brief(?:ing)?|status\s+brief(?:ing)?|"
    r"my\s+classes(?:\s+today)?|today'?s\s+(?:classes|schedule|agenda|events|meetings|calendar)|"
    r"what(?:'s|\s+is)\s+(?:on\s+)?my\s+(?:schedule|calendar|agenda|plate)(?:\s+today)?|"
    r"check\s+(?:my\s+)?(?:emails?|inbox|gmail|calendar|schedule)|"
    r"(?:any\s+)?unread\s+(?:emails?|mails?|messages?)|"
    r"inbox\s+summary|email\s+summary"
    r")\b",
    _bf_re.IGNORECASE,
)


def is_briefing_request(text: str) -> bool:
    if not text or not isinstance(text, str):
        return False
    t = text.strip()
    if len(t) > 160:
        return False
    tl = t.lower()
    if any(skip in tl for skip in ("whatsapp", "telegram", "3d ", "record", "valorant", "obs", "youtube")):
        return False
    return bool(_BRIEFING_TRIGGERS_RE.search(t))


def _fmt_briefing_item(item) -> str:
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return str(item).strip()
    parts = []
    when = item.get("time") or item.get("start") or item.get("when") or ""
    if isinstance(when, dict):
        when = when.get("dateTime") or when.get("date") or ""
    if when:
        parts.append(str(when).strip())
    title = item.get("title") or item.get("summary") or item.get("subject") or item.get("name") or ""
    sender = item.get("from") or item.get("sender") or ""
    if sender and title:
        parts.append(f"{sender} - {title}")
    elif title:
        parts.append(str(title).strip())
    elif sender:
        parts.append(str(sender).strip())
    cal = item.get("calendar") or item.get("location") or ""
    if cal and str(cal).strip() and str(cal).strip() not in str(title):
        parts.append(f"({str(cal).strip()})")
    return " | ".join(parts) if parts else str(item)


def build_briefing(ask_llm_fn=None, force: bool = False) -> str:
    data = get_briefing(force=force) or {}
    date_str = data.get("date") or "Today"
    events = data.get("events") or []
    emails = data.get("emails") or []
    sources = data.get("sources") or {}

    lines = [f"Daily Briefing ({date_str})"]
    if events:
        lines.append(f"Calendar Events ({len(events)}):")
        for ev in events[:12]:
            lines.append("  - " + _fmt_briefing_item(ev))
    else:
        lines.append("Calendar Events: none scheduled today.")

    if emails:
        lines.append(f"Unread Emails ({len(emails)}):")
        for em in emails[:10]:
            lines.append("  - " + _fmt_briefing_item(em))
    else:
        lines.append("Unread Emails: none.")

    errs = [f"{k}: {v}" for k, v in sources.items() if "error" in str(v).lower()] if isinstance(sources, dict) else []
    if errs:
        lines.append("Source notes: " + "; ".join(errs))

    raw_summary = "\n".join(lines)
    if callable(ask_llm_fn):
        try:
            prompt = (
                "Give a brief, crisp Jarvis-style spoken summary (max 6 short lines, no markdown clutter) "
                "of this daily briefing:\n\n" + raw_summary
            )
            llm_reply = ask_llm_fn(prompt)
            if isinstance(llm_reply, str) and llm_reply.strip():
                return llm_reply.strip()
        except Exception:
            pass
    return raw_summary
