import base64
import html
import os
import re
from email.mime.text import MIMEText
from email.utils import parseaddr

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

BASE_DIR = os.path.dirname(__file__)
CREDS_PATH = os.path.join(BASE_DIR, "credentials.json")
TOKEN_PATH = os.path.join(BASE_DIR, "gmail_token.json")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]

_SERVICE = None


def get_gmail_service():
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
                    f"Missing {CREDS_PATH}. Download Desktop OAuth JSON from Google Cloud Console."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDS_PATH, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "w", encoding="utf-8") as f:
            f.write(creds.to_json())

    _SERVICE = build("gmail", "v1", credentials=creds)
    return _SERVICE


def _decode_b64(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="ignore")


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _extract_body(payload: dict) -> str:
    mime = (payload.get("mimeType") or "").lower()
    body_data = (payload.get("body") or {}).get("data")

    if mime == "text/plain" and body_data:
        return _decode_b64(body_data).strip()

    parts = payload.get("parts") or []
    plain_chunks = []
    html_chunks = []

    for part in parts:
        p_mime = (part.get("mimeType") or "").lower()
        if p_mime.startswith("multipart/"):
            nested = _extract_body(part)
            if nested:
                plain_chunks.append(nested)
        elif p_mime == "text/plain":
            data = (part.get("body") or {}).get("data")
            if data:
                plain_chunks.append(_decode_b64(data).strip())
        elif p_mime == "text/html":
            data = (part.get("body") or {}).get("data")
            if data:
                html_chunks.append(_strip_html(_decode_b64(data)))

    if plain_chunks:
        return "\n".join(plain_chunks).strip()
    if html_chunks:
        return "\n".join(html_chunks).strip()
    if mime == "text/html" and body_data:
        return _strip_html(_decode_b64(body_data))
    return ""


def fetch_emails(limit: int = 8, query: str = "in:inbox") -> list[dict]:
    service = get_gmail_service()
    res = service.users().messages().list(userId="me", q=query, maxResults=limit).execute()
    msg_refs = res.get("messages") or []

    emails = []
    for ref in msg_refs:
        full = service.users().messages().get(userId="me", id=ref["id"], format="full").execute()
        payload = full.get("payload") or {}
        headers = {h["name"].lower(): h["value"] for h in payload.get("headers") or []}

        from_raw = headers.get("from", "")
        reply_to_raw = headers.get("reply-to") or from_raw
        sender_name, sender_email = parseaddr(from_raw)
        _, reply_email = parseaddr(reply_to_raw)

        body = _extract_body(payload)
        snippet = html.unescape(full.get("snippet") or "").strip()

        emails.append({
            "id": full["id"],
            "thread_id": full.get("threadId", ""),
            "from_raw": from_raw,
            "sender_name": sender_name or sender_email,
            "sender_email": sender_email,
            "reply_email": reply_email or sender_email,
            "subject": headers.get("subject", "(No subject)"),
            "date": headers.get("date", ""),
            "message_id_header": headers.get("message-id", ""),
            "references": headers.get("references", ""),
            "is_unread": "UNREAD" in (full.get("labelIds") or []),
            "snippet": snippet,
            "body": (body or snippet)[:2500],
        })
    return emails


def send_email(to: str, subject: str, body: str) -> dict:
    service = get_gmail_service()
    msg = MIMEText(body, "plain", "utf-8")
    msg["To"] = to
    msg["Subject"] = subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    return service.users().messages().send(userId="me", body={"raw": raw}).execute()


def reply_to_email(original: dict, reply_body: str) -> dict:
    service = get_gmail_service()
    subj = original.get("subject") or ""
    if not subj.lower().startswith("re:"):
        subj = f"Re: {subj}"

    msg = MIMEText(reply_body, "plain", "utf-8")
    msg["To"] = original["reply_email"]
    msg["Subject"] = subj
    if original.get("message_id_header"):
        msg["In-Reply-To"] = original["message_id_header"]
        refs = (original.get("references") or "").strip()
        msg["References"] = f"{refs} {original['message_id_header']}".strip()

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    payload = {"raw": raw}
    if original.get("thread_id"):
        payload["threadId"] = original["thread_id"]
    return service.users().messages().send(userId="me", body=payload).execute()


if __name__ == "__main__":
    print("Authenticating with Gmail...")
    items = fetch_emails(limit=5)
    print(f"Connected. Latest {len(items)} inbox emails:\n")
    for i, m in enumerate(items, 1):
        tag = "[UNREAD] " if m["is_unread"] else ""
        print(f"{i}. {tag}{m['sender_name']} <{m['sender_email']}> | {m['subject']}")
        print(f"   {m['snippet'][:110]}\n")
def open_email(target: dict | str, account_index: int = 0) -> str:
    """Open a Gmail message/thread (or search query) in the default browser."""
    import urllib.parse, webbrowser

    if isinstance(target, dict):
        msg_id = target.get("threadId") or target.get("id") or ""
        if msg_id:
            url = f"https://mail.google.com/mail/u/{account_index}/#inbox/{msg_id}"
        else:
            q = target.get("subject") or target.get("from") or ""
            url = f"https://mail.google.com/mail/u/{account_index}/#search/{urllib.parse.quote(q)}"
    else:
        t = str(target).strip()
        if t and " " not in t and len(t) >= 12:
            url = f"https://mail.google.com/mail/u/{account_index}/#inbox/{t}"
        else:
            url = f"https://mail.google.com/mail/u/{account_index}/#search/{urllib.parse.quote(t)}"

    webbrowser.open(url)
    return url
