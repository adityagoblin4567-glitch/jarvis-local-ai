import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from jarvis_pc import INDEX_DB, _human_size

PENDING_WA_MEDIA: dict | None = None
PENDING_TTL_SEC = 300

MEDIA_EXTS = {
    "photo": {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".heic"},
    "video": {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".3gp"},
    "pdf": {".pdf"},
    "doc": {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".txt", ".csv", ".zip"},
    "screenshot": {".png", ".jpg", ".jpeg", ".webp"},
}

_MEDIA_HINT_RE = re.compile(
    r"\b("
    r"photo|photos|pic|pics|picture|pictures|image|images|img|"
    r"screenshot|screenshots|screen\s*shot|"
    r"pdf|pdfs|video|videos|clip|clips|recording|"
    r"file|files|document|documents|doc|docx|ppt|pptx|excel|xlsx|csv|zip|attachment|attach|"
    r"resume|cv|notes|assignment|slides|report"
    r")\b|"
    r"\.(?:pdf|png|jpe?g|webp|gif|bmp|mp4|mov|mkv|avi|webm|docx?|pptx?|xlsx?|csv|txt|zip)\b|"
    r"[a-zA-Z]:\\",
    re.IGNORECASE,
)

_LATEST_HINT_RE = re.compile(r"\b(latest|newest|last|recent|most\s+recent)\b", re.IGNORECASE)
_STAGE_HINT_RE = re.compile(r"\b(stage|preview|attach\s+only|don'?t\s+send|do\s+not\s+send|without\s+sending)\b", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"([a-zA-Z]:\\[^\n\"'<>|]+?\.[a-zA-Z0-9]{1,6})(?=\s|$|[\"'])")

_ORDINAL_TO_NUM = {
    "first": 1, "1st": 1,
    "second": 2, "2nd": 2,
    "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5,
}


def has_pending_wa_media() -> bool:
    global PENDING_WA_MEDIA
    if not PENDING_WA_MEDIA:
        return False
    if (time.time() - PENDING_WA_MEDIA.get("ts", 0)) > PENDING_TTL_SEC:
        PENDING_WA_MEDIA = None
        return False
    return True


def looks_like_wa_media_request(text: str) -> bool:
    return bool(_MEDIA_HINT_RE.search(text or ""))


def _infer_media_kind(text: str, ext_hint: str = "") -> str:
    low = (text or "").lower()
    ext = (ext_hint or "").lower()
    if ext == ".pdf" or re.search(r"\bpdfs?\b", low):
        return "pdf"
    if re.search(r"\bscreen\s*shots?\b", low):
        return "screenshot"
    if ext in MEDIA_EXTS["video"] or re.search(r"\b(video|videos|clip|clips|recording)\b", low):
        return "video"
    if ext in MEDIA_EXTS["photo"] or re.search(r"\b(photo|photos|pic|pics|picture|pictures|image|images)\b", low):
        return "photo"
    if ext in MEDIA_EXTS["doc"] or re.search(r"\b(document|documents|doc|docx|ppt|pptx|excel|xlsx|csv|zip)\b", low):
        return "doc"
    return ""


def _fast_parse_wa_media(text: str) -> dict:
    work = (text or "").strip()
    caption = ""
    m_cap = re.search(r"\b(?:with\s+caption|caption|saying)\s+(.+)$", work, re.IGNORECASE)
    if m_cap:
        caption = m_cap.group(1).strip().strip("\"'")
        work = work[: m_cap.start()].strip()

    work_clean = re.sub(r"\b(?:on|in|via|by|using|through)\s+whatsapp\b", "", work, flags=re.IGNORECASE)
    work_clean = re.sub(r"\bwhatsapp\b", "", work_clean, flags=re.IGNORECASE).strip()

    contact = ""
    file_query = ""

    m_to = re.search(
        r"^(?:please\s+)?(?:send|share|forward|attach|stage)\s+(?:the\s+|my\s+|a\s+)?(.+?)\s+to\s+([a-zA-Z0-9 _\-\.+]{2,40})$",
        work_clean,
        re.IGNORECASE,
    )
    if m_to:
        file_query = m_to.group(1).strip(" ,.-")
        contact = m_to.group(2).strip(" ,.-")
    else:
        m_rev = re.search(
            r"^(?:please\s+)?(?:send|share|forward|attach|stage)\s+([a-zA-Z][a-zA-Z0-9_\-]{1,25})\s+(?:the|my|a|latest|newest|last|recent)\s+(.+)$",
            work_clean,
            re.IGNORECASE,
        )
        if m_rev:
            contact = m_rev.group(1).strip(" ,.-")
            file_query = m_rev.group(2).strip(" ,.-")

    if re.fullmatch(r"\+?\d[\d\s\-]{7,16}", contact or ""):
        contact = ""

    media_kind = _infer_media_kind(f"{file_query} {work_clean}")
    latest_only = bool(_LATEST_HINT_RE.search(text or ""))
    return {
        "contact": contact,
        "file_query": file_query,
        "media_kind": media_kind,
        "latest_only": latest_only,
        "caption": caption,
    }


def _quick_recent_dirs(media_kind: str) -> list[Path]:
    home = Path.home()
    dirs = [
        home / "Pictures" / "Screenshots",
        home / "OneDrive" / "Pictures" / "Screenshots",
        home / "Desktop",
        home / "Downloads",
        home / "Documents",
        home / "Pictures",
        home / "Videos",
    ]
    if media_kind == "screenshot":
        dirs = [
            home / "Pictures" / "Screenshots",
            home / "OneDrive" / "Pictures" / "Screenshots",
            home / "Pictures",
            home / "Desktop",
            home / "Downloads",
        ]
    elif media_kind == "video":
        dirs = [home / "Videos", home / "Downloads", home / "Desktop", home / "Pictures"]
    elif media_kind == "photo":
        dirs = [
            home / "Pictures",
            home / "Pictures" / "Screenshots",
            home / "OneDrive" / "Pictures",
            home / "Downloads",
            home / "Desktop",
        ]
    return [d for d in dirs if d.exists() and d.is_dir()]


def _file_info(path: str, score: float = 0.85) -> dict | None:
    try:
        st = os.stat(path)
        if not os.path.isfile(path):
            return None
        p = Path(path)
        return {
            "name": p.name,
            "path": str(p),
            "parent": str(p.parent),
            "ext": p.suffix.lower(),
            "size_bytes": st.st_size,
            "size_str": _human_size(st.st_size),
            "mtime": st.st_mtime,
            "mod_str": datetime.fromtimestamp(st.st_mtime).strftime("%d %b %Y %I:%M %p"),
            "score": score,
        }
    except OSError:
        return None


def _scan_recent_files(media_kind: str, query_tokens: list[str], ext_filter: str = "", limit: int = 8) -> list[dict]:
    allowed_exts = {ext_filter} if ext_filter else MEDIA_EXTS.get(media_kind, set())
    found: list[dict] = []
    seen = set()

    for d in _quick_recent_dirs(media_kind):
        try:
            with os.scandir(d) as it:
                for entry in it:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    ext = os.path.splitext(entry.name)[1].lower()
                    if allowed_exts and ext not in allowed_exts:
                        continue
                    name_low = entry.name.lower()
                    if media_kind == "screenshot" and not query_tokens:
                        in_ss_dir = "screenshot" in str(d).lower()
                        if not in_ss_dir and "screenshot" not in name_low and "capture" not in name_low:
                            continue
                    if query_tokens and not all(t in name_low for t in query_tokens):
                        continue
                    full = os.path.normpath(entry.path)
                    key = full.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        st = entry.stat(follow_symlinks=False)
                        p = Path(full)
                        found.append(
                            {
                                "name": entry.name,
                                "path": full,
                                "parent": str(p.parent),
                                "ext": ext,
                                "size_bytes": st.st_size,
                                "size_str": _human_size(st.st_size),
                                "mtime": st.st_mtime,
                                "mod_str": datetime.fromtimestamp(st.st_mtime).strftime("%d %b %Y %I:%M %p"),
                                "score": 0.92,
                            }
                        )
                    except OSError:
                        continue
        except OSError:
            continue

    found.sort(key=lambda x: x["mtime"], reverse=True)
    return found[:limit]


def _query_index_fast(tokens: list[str], ext_filter: str = "", media_kind: str = "", limit: int = 12) -> list[dict]:
    if not os.path.exists(INDEX_DB):
        return []

    exts = [ext_filter] if ext_filter else sorted(MEDIA_EXTS.get(media_kind, set()))
    where_parts = []
    params: list = []

    if exts:
        placeholders = ",".join("?" for _ in exts)
        where_parts.append(f"ext_lower IN ({placeholders})")
        params.extend(exts)

    if tokens:
        for t in tokens[:6]:
            where_parts.append("name_lower LIKE ?")
            params.append(f"%{t}%")

    where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
    sql = (
        "SELECT name, parent, full_path, ext_lower, size_bytes, mtime "
        f"FROM files{where_sql} ORDER BY mtime DESC LIMIT ?"
    )
    params.append(max(limit * 3, 25))

    try:
        with sqlite3.connect(INDEX_DB, timeout=2.0) as conn:
            rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []

    results: list[dict] = []
    for name, parent, full_path, ext_low, size_bytes, mtime in rows:
        if not os.path.isfile(full_path):
            continue
        results.append(
            {
                "name": name,
                "path": full_path,
                "parent": parent,
                "ext": ext_low,
                "size_bytes": size_bytes,
                "size_str": _human_size(size_bytes),
                "mtime": mtime,
                "mod_str": datetime.fromtimestamp(mtime).strftime("%d %b %Y %I:%M %p"),
                "score": 0.85 if tokens else 0.78,
            }
        )
        if len(results) >= limit:
            break
    return results


def find_media_candidates(
    file_query: str,
    media_kind: str = "",
    latest_only: bool = False,
    last_files: list[dict] | None = None,
    raw_text: str = "",
    limit: int = 5,
) -> list[dict]:
    m_path = _WIN_PATH_RE.search(raw_text or "")
    if m_path:
        info = _file_info(m_path.group(1).strip(), score=1.0)
        if info:
            return [info]

    low_raw = (raw_text or "").lower()
    if last_files:
        m_idx = re.search(r"\b(?:file|item|result|#)\s*#?(\d{1,2})\b", low_raw)
        if m_idx:
            idx = int(m_idx.group(1)) - 1
            if 0 <= idx < len(last_files):
                info = _file_info(last_files[idx]["path"], score=1.0)
                if info:
                    return [info]
        if re.search(r"\b(that\s+file|this\s+file|that\s+pdf|that\s+photo|that\s+video)\b", low_raw):
            info = _file_info(last_files[0]["path"], score=0.98)
            if info:
                return [info]

    cleaned = (file_query or "").strip()
    ext_filter = ""
    m_ext = re.search(r"\.([a-z0-9]{1,6})\b", cleaned.lower())
    if m_ext:
        ext_filter = f".{m_ext.group(1)}"
        cleaned = (cleaned[: m_ext.start()] + cleaned[m_ext.end() :]).strip()

    if not media_kind:
        media_kind = _infer_media_kind(f"{cleaned} {raw_text}", ext_filter)
    if not ext_filter and media_kind == "pdf":
        ext_filter = ".pdf"

    generic_words = {
        "latest", "newest", "last", "recent", "most", "my", "the", "a", "an",
        "photo", "photos", "pic", "pics", "picture", "pictures", "image", "images",
        "video", "videos", "clip", "clips", "pdf", "pdfs", "file", "files",
        "document", "documents", "doc", "screenshot", "screenshots", "attachment",
    }
    raw_tokens = [t for t in re.split(r"[^a-z0-9]+", cleaned.lower()) if t]
    meaningful_tokens = [t for t in raw_tokens if t not in generic_words]

    live_hits = _scan_recent_files(media_kind, meaningful_tokens, ext_filter=ext_filter, limit=limit)
    if (latest_only or not meaningful_tokens) and live_hits:
        return live_hits[:limit]

    idx_hits = _query_index_fast(meaningful_tokens, ext_filter=ext_filter, media_kind=media_kind, limit=limit * 2)

    merged: list[dict] = []
    seen = set()
    for h in live_hits + idx_hits:
        k = h["path"].lower()
        if k not in seen:
            seen.add(k)
            merged.append(h)

    if latest_only or not meaningful_tokens:
        merged.sort(key=lambda x: x["mtime"], reverse=True)
    else:
        merged.sort(key=lambda x: (round(x["score"], 2), x["mtime"]), reverse=True)

    return merged[:limit]


def _format_confirmation_card(pending: dict) -> str:
    label = pending["label"]
    phone = pending["phone"]
    caption = pending.get("caption") or ""
    stage_only = pending.get("stage_only", False)
    cands = pending["candidates"]

    mode_txt = "Stage in WhatsApp (no auto-send)" if stage_only else "Send via WhatsApp Desktop"
    lines = [
        "**Confirm WhatsApp Attachment**",
        f"**To:** {label} (`{phone}`)",
        f"**Mode:** {mode_txt}",
    ]
    if caption:
        lines.append(f"**Caption:** {caption}")

    lines.append("")
    for i, c in enumerate(cands, 1):
        warn = " *(large file > 95 MB ? WhatsApp may reject media)*" if c["size_bytes"] > 95 * 1024 * 1024 else ""
        lines.append(f"{i}. `{c['name']}` ? {c['size_str']} | `{c['parent']}` _({c['mod_str']})_{warn}")

    if len(cands) == 1:
        lines.append("\nReply **`yes`** to send, **`stage`** to attach without pressing Enter, or **`cancel`**.")
    else:
        lines.append(
            f"\nReply **`yes`** (or **`1`**) to send #1, pick **`2`**?**`{len(cands)}`** for another file, "
            "**`stage`** (or **`stage 2`**) to preview in WhatsApp first, or **`cancel`**."
        )
    return "\n".join(lines)


def start_wa_media_flow(
    text: str,
    ask_llm_fn: Callable,
    select_contact_fn: Callable,
    normalize_phone_fn: Callable,
    last_files: list[dict] | None = None,
    last_wa_draft: dict | None = None,
) -> str:
    global PENDING_WA_MEDIA
    t0 = time.perf_counter()

    phone_match = re.search(r"\+?\d[\d\s\-]{8,15}\d", text)
    raw_phone = normalize_phone_fn(phone_match.group(0)) if phone_match else ""
    stage_only = bool(_STAGE_HINT_RE.search(text))
    latest_hint = bool(_LATEST_HINT_RE.search(text))

    parsed = _fast_parse_wa_media(text)
    name = parsed["contact"]
    llm_phone = ""
    file_query = parsed["file_query"]
    media_kind = parsed["media_kind"]
    latest_only = parsed["latest_only"] or latest_hint
    caption = parsed["caption"]

    if (not name and not raw_phone) or (not file_query and not media_kind):
        prompt = (
            "Extract WhatsApp file/media attachment details. Return ONLY valid JSON with keys:\n"
            '- "contact": recipient name or relation, or ""\n'
            '- "phone": digits only if given, else ""\n'
            '- "file_query": filename or keywords, or ""\n'
            '- "media_kind": "photo", "video", "pdf", "doc", "screenshot", or ""\n'
            '- "latest_only": true/false\n'
            '- "caption": optional caption ONLY if explicitly requested, else ""\n\n'
            f"Request: {text}"
        )
        try:
            raw = ask_llm_fn("Return strict JSON only.", prompt, 0.1, max_tokens=150)
        except TypeError:
            raw = ask_llm_fn("Return strict JSON only.", prompt, 0.1)
        try:
            s, e = raw.find("{"), raw.rfind("}") + 1
            data = json.loads(raw[s:e])
        except Exception:
            data = {}
        name = name or (data.get("contact") or "").strip()
        llm_phone = normalize_phone_fn(data.get("phone") or "")
        file_query = file_query or (data.get("file_query") or "").strip()
        media_kind = media_kind or (data.get("media_kind") or "").strip().lower()
        latest_only = latest_only or bool(data.get("latest_only"))
        caption = caption or (data.get("caption") or "").strip()

    print(f"[WA-Media] parsed in {time.perf_counter()-t0:.2f}s | contact={name!r} query={file_query!r} kind={media_kind!r}")

    phone = raw_phone or llm_phone
    label = phone
    chosen = None
    if not phone and name:
        chosen = select_contact_fn(name, text, require_phone=True)
        if not chosen:
            return f"No contact matched '{name}'."
        phone = chosen["phone"]
        label = chosen["name"]

    if not phone and last_wa_draft and last_wa_draft.get("phone") and re.search(r"\b(same|them|him|her|again)\b", text.lower()):
        phone = last_wa_draft["phone"]
        label = last_wa_draft.get("label") or last_wa_draft.get("contact") or phone

    if not phone:
        return "Tell me who to send that file to on WhatsApp (name or phone number)."

    candidates = find_media_candidates(
        file_query=file_query,
        media_kind=media_kind,
        latest_only=latest_only,
        last_files=last_files,
        raw_text=text,
        limit=5,
    )
    print(f"[WA-Media] found {len(candidates)} file(s) in {time.perf_counter()-t0:.2f}s")

    if not candidates:
        what = file_query or media_kind or "that file"
        return (
            f"I couldn't find any file matching **{what}** on your PC. "
            "Try giving a clearer filename, paste the full path, or run **`reindex files`** first."
        )

    PENDING_WA_MEDIA = {
        "phone": phone,
        "label": label,
        "chosen": chosen,
        "candidates": candidates,
        "caption": caption,
        "stage_only": stage_only,
        "ts": time.time(),
    }
    return _format_confirmation_card(PENDING_WA_MEDIA)


def handle_pending_wa_media(
    text: str,
    send_fn: Callable,
    record_usage_fn: Callable,
) -> str | None:
    global PENDING_WA_MEDIA
    if not has_pending_wa_media():
        return None

    low = (text or "").strip().lower()
    if not low:
        return None

    if re.match(r"^(no|n|nope|cancel|stop|abort|never\s*mind|don'?t\s+send|forget\s+it)\b", low):
        PENDING_WA_MEDIA = None
        return "WhatsApp attachment cancelled."

    cands = PENDING_WA_MEDIA["candidates"]
    max_n = len(cands)
    stage_override = bool(re.search(r"\b(stage|preview|attach\s+only|don'?t\s+press\s+enter)\b", low))

    extra_caption = ""
    m_cap = re.search(r"\b(?:with\s+caption|caption|saying)\s+(.+)$", text.strip(), re.IGNORECASE)
    if m_cap:
        extra_caption = m_cap.group(1).strip().strip("\"'")

    chosen_idx = None
    m_pure_num = re.match(r"^#?(\d{1,2})\b", low)
    if m_pure_num:
        chosen_idx = int(m_pure_num.group(1)) - 1
    elif re.match(
        r"^(yes|y|yeah|yep|yup|ok|okay|sure|confirm|send|send\s+it|go\s+ahead|do\s+it|stage|preview)\b",
        low,
    ):
        m_num = re.search(r"\b#?(\d{1,2})\b", low)
        if m_num:
            chosen_idx = int(m_num.group(1)) - 1
        else:
            for w, n in _ORDINAL_TO_NUM.items():
                if re.search(rf"\b{w}\b", low):
                    chosen_idx = n - 1
                    break
            if chosen_idx is None:
                chosen_idx = 0
    else:
        for w, n in _ORDINAL_TO_NUM.items():
            if re.match(rf"^(?:send\s+)?(?:the\s+)?{w}(?:\s+one)?\b", low):
                chosen_idx = n - 1
                break

    if chosen_idx is None:
        return None

    if not (0 <= chosen_idx < max_n):
        return f"Pick a number between 1 and {max_n}, or reply **`cancel`**."

    pending = PENDING_WA_MEDIA
    PENDING_WA_MEDIA = None

    target = cands[chosen_idx]
    phone = pending["phone"]
    label = pending["label"]
    chosen_contact = pending.get("chosen")
    caption = extra_caption or pending.get("caption") or ""
    stage_only = stage_override or pending.get("stage_only", False)

    ok, status = send_fn(phone, caption, file_path=target["path"], stage_only=stage_only)
    if ok:
        if chosen_contact:
            record_usage_fn(chosen_contact["id"])
        if status == "STAGED":
            return f"Staged **`{target['name']}`** in WhatsApp for **{label}** ? review the preview and press Enter in WhatsApp to send."
        cap_note = f" with caption \"{caption}\"" if caption else ""
        return f"Sent **`{target['name']}`** ({target['size_str']}) to **{label}** on WhatsApp{cap_note}."

    if status == "FILE_NOT_FOUND":
        return f"File no longer exists at `{target['path']}`."
    if status == "CLIPBOARD_FAILED":
        return f"Opened WhatsApp for **{label}**, but Windows clipboard blocked copying `{target['name']}`. Try again."
    return f"Opened WhatsApp for **{label}**, but could not complete the attachment ({status}). Check the WhatsApp window."
