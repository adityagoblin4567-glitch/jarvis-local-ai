import os
import socket
import subprocess
import urllib.request
import urllib3.util.connection as urllib3_cn
from datetime import datetime, timedelta

# Force IPv4 to prevent WinError 10060 IPv6 timeouts on googleapis.com
urllib3_cn.allowed_gai_family = lambda: socket.AF_INET

# Inherit Windows system proxy if configured
_proxies = urllib.request.getproxies()
if _proxies.get("http") and not os.environ.get("HTTP_PROXY"):
    os.environ["HTTP_PROXY"] = _proxies["http"]
if _proxies.get("https") and not os.environ.get("HTTPS_PROXY"):
    os.environ["HTTPS_PROXY"] = _proxies["https"]

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

BASE_DIR = os.path.dirname(__file__)
CREDS_PATH = os.path.join(BASE_DIR, "credentials.json")
TOKEN_PATH = os.path.join(BASE_DIR, "calendar_token.json")

SCOPES = ["https://www.googleapis.com/auth/calendar"]

_SERVICE = None

_WIN_TO_IANA = {
    "India Standard Time": "Asia/Kolkata",
    "UTC": "UTC",
    "GMT Standard Time": "Europe/London",
    "Central European Standard Time": "Europe/Berlin",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "Singapore Standard Time": "Asia/Singapore",
    "Tokyo Standard Time": "Asia/Tokyo",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "Arabian Standard Time": "Asia/Dubai",
}


def _get_iana_timezone() -> str:
    try:
        win_tz = subprocess.check_output(["tzutil", "/g"], text=True, stderr=subprocess.DEVNULL).strip()
        if win_tz in _WIN_TO_IANA:
            return _WIN_TO_IANA[win_tz]
    except Exception:
        pass

    offset = datetime.now().astimezone().strftime("%z")
    if offset == "+0530":
        return "Asia/Kolkata"
    if offset == "+0000":
        return "UTC"
    return "Asia/Kolkata"


def get_calendar_service():
    global _SERVICE
    if _SERVICE is not None:
        return _SERVICE

    creds = None
    if os.path.exists(TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDS_PATH):
                raise FileNotFoundError(
                    f"Missing {CREDS_PATH}. Place your Google Desktop OAuth JSON there first."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDS_PATH, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "w", encoding="utf-8") as f:
            f.write(creds.to_json())

    _SERVICE = build("calendar", "v3", credentials=creds)
    return _SERVICE


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _parse_iso(dt_str: str) -> datetime:
    clean = dt_str.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_local_now().tzinfo)
    return dt


def _format_event(ev: dict) -> dict:
    start_obj = ev.get("start") or {}
    end_obj = ev.get("end") or {}
    start_raw = start_obj.get("dateTime") or start_obj.get("date") or ""
    end_raw = end_obj.get("dateTime") or end_obj.get("date") or ""

    all_day = "dateTime" not in start_obj
    if all_day:
        when_str = f"{start_raw} (All day)"
    else:
        try:
            s_dt = _parse_iso(start_raw).astimezone()
            e_dt = _parse_iso(end_raw).astimezone()
            if s_dt.date() == e_dt.date():
                when_str = f"{s_dt.strftime('%a %d %b %Y, %I:%M %p')} - {e_dt.strftime('%I:%M %p')}"
            else:
                when_str = f"{s_dt.strftime('%a %d %b, %I:%M %p')} - {e_dt.strftime('%a %d %b, %I:%M %p')}"
        except Exception:
            when_str = f"{start_raw} -> {end_raw}"

    if ev.get("recurringEventId") or ev.get("recurrence"):
        when_str += " [Recurring]"

    attendees = [a.get("email", "") for a in (ev.get("attendees") or []) if a.get("email")]
    return {
        "id": ev.get("id", ""),
        "recurring_id": ev.get("recurringEventId") or "",
        "summary": ev.get("summary") or "(Untitled event)",
        "start_raw": start_raw,
        "end_raw": end_raw,
        "all_day": all_day,
        "when": when_str,
        "location": ev.get("location") or "",
        "description": ev.get("description") or "",
        "attendees": attendees,
        "html_link": ev.get("htmlLink") or "",
    }


def list_events(
    time_min: str | None = None,
    time_max: str | None = None,
    max_results: int = 12,
    query: str | None = None,
) -> list[dict]:
    service = get_calendar_service()
    if not time_min:
        time_min = _local_now().isoformat()
    else:
        time_min = _parse_iso(time_min).isoformat()

    params = {
        "calendarId": "primary",
        "timeMin": time_min,
        "maxResults": max_results,
        "singleEvents": True,
        "orderBy": "startTime",
    }
    if time_max:
        params["timeMax"] = _parse_iso(time_max).isoformat()
    if query:
        params["q"] = query

    res = service.events().list(**params).execute()
    return [_format_event(item) for item in (res.get("items") or [])]


def create_event(
    summary: str,
    start_iso: str,
    end_iso: str | None = None,
    duration_minutes: int = 60,
    description: str = "",
    location: str = "",
    attendee_emails: list[str] | None = None,
    recurrence: list[str] | None = None,
) -> dict:
    service = get_calendar_service()
    start_dt = _parse_iso(start_iso)
    end_dt = _parse_iso(end_iso) if end_iso else (start_dt + timedelta(minutes=max(5, duration_minutes)))
    tz_name = _get_iana_timezone()

    body: dict = {
        "summary": summary.strip() or "New Event",
        "start": {"dateTime": start_dt.isoformat(), "timeZone": tz_name},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": tz_name},
    }
    if recurrence:
        clean_rules = [r.strip() for r in recurrence if r and r.strip()]
        if clean_rules:
            body["recurrence"] = clean_rules
    if description.strip():
        body["description"] = description.strip()
    if location.strip():
        body["location"] = location.strip()
    if attendee_emails:
        body["attendees"] = [{"email": e.strip()} for e in attendee_emails if "@" in e]

    created = service.events().insert(calendarId="primary", body=body).execute()
    return _format_event(created)


def update_event(
    event_id: str,
    summary: str | None = None,
    start_iso: str | None = None,
    end_iso: str | None = None,
    description: str | None = None,
    location: str | None = None,
) -> dict:
    service = get_calendar_service()
    ev = service.events().get(calendarId="primary", eventId=event_id).execute()
    tz_name = _get_iana_timezone()

    if summary:
        ev["summary"] = summary.strip()
    if description is not None and description != "":
        ev["description"] = description.strip()
    if location is not None and location != "":
        ev["location"] = location.strip()

    if start_iso:
        old_start_raw = (ev.get("start") or {}).get("dateTime")
        old_end_raw = (ev.get("end") or {}).get("dateTime")
        duration = timedelta(hours=1)
        if old_start_raw and old_end_raw:
            try:
                duration = _parse_iso(old_end_raw) - _parse_iso(old_start_raw)
                if duration.total_seconds() <= 0:
                    duration = timedelta(hours=1)
            except Exception:
                duration = timedelta(hours=1)

        new_start = _parse_iso(start_iso)
        new_end = _parse_iso(end_iso) if end_iso else (new_start + duration)
        ev["start"] = {"dateTime": new_start.isoformat(), "timeZone": tz_name}
        ev["end"] = {"dateTime": new_end.isoformat(), "timeZone": tz_name}
    elif end_iso:
        ev["end"] = {"dateTime": _parse_iso(end_iso).isoformat(), "timeZone": tz_name}

    updated = service.events().update(calendarId="primary", eventId=event_id, body=ev).execute()
    return _format_event(updated)


def delete_event(event_id: str) -> None:
    service = get_calendar_service()
    service.events().delete(calendarId="primary", eventId=event_id).execute()


if __name__ == "__main__":
    print("Authenticating with Google Calendar...")
    events = list_events(max_results=5)
    print(f"Connected ({_get_iana_timezone()}). Upcoming {len(events)} events:\n")
    for i, e in enumerate(events, 1):
        print(f"  {i}. {e['summary']} | {e['when']}")
